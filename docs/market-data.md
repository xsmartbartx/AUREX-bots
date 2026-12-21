# Dane rynkowe, historia i koszty (kroki 5–7)

> Stan na 21.12.2026. Giełda: Kraken (ADR-B05). Wszystko tutaj korzysta wyłącznie z
> publicznych danych Krakena; żadna komenda nie potrzebuje kluczy API i nie składa zleceń.

## Co jest w kodzie

| Moduł | Co robi |
| --- | --- |
| `integration/kraken/rest.py` | Klient publicznego REST: AssetPairs, OHLC, Trades, Ticker, Time. Limit 1 zapytania na sekundę, ponowienia z wydłużanym odstępem przy `EAPI:Rate limit exceeded`, 429 i 5xx. |
| `integration/kraken/ws.py` | Klient WebSocket v2 (`wss://ws.kraken.com/v2`): kanały ticker, ohlc, trade, heartbeat. Samo łączy się ponownie; cisza dłuższa niż 10 s oznacza zerwane połączenie. |
| `integration/kraken/parsers.py`, `ws_messages.py` | Czyste parsery JSON → modele `core` (liczby jako `Decimal`, czas w UTC). Nazwy Krakena: `XBT` → `BTC`, `XDG` → `DOGE`. |
| `market_data/freshness.py` | Monitor świeżości: z ostatniego kwotowania robi `MarketSnapshot` dla silnika ryzyka. Dane starsze niż 5 s albo zerwany strumień = migawka niezdrowa, risk odrzuca zlecenie. |
| `market_data/candles.py` | Domykanie świec z WebSocket, świece z transakcji, zmiana interwału, wykrywanie luk. |
| `market_data/store.py` | Magazyn DuckDB: świece, transakcje, punkty kontrolne, dziennik importu, eksport do Parquet. |
| `market_data/ohlcvt.py` | Import plików historycznych Kraken OHLCVT (ZIP, katalog albo CSV). |
| `market_data/backfill.py` | Wznawialne pobieranie transakcji z punktem kontrolnym po każdej stronie. |
| `market_data/quality.py` | Raport jakości w Markdown i JSON z bramką: 730 dni i pokrycie co najmniej 99%. |
| `processing/costs.py` | Model kosztów: opłata z progu wolumenu, połowa spreadu, poślizg, finansowanie, latencja. |

Granice modułów pilnuje import-linter (`pyproject.toml`): `market_data` i `processing` nie
znają Krakena, `integration` nie zna risk. Składa je dopiero `cli`.

## Skąd weźmiemy 2 lata historii

REST OHLC Krakena zwraca tylko 720 ostatnich świec (dla 1 h to 30 dni), więc dwa lata
składamy z trzech źródeł. Każda świeca w bazie ma zapisane źródło.

1. **Pliki OHLCVT Krakena** (podstawa). Kraken udostępnia pełną historię świec jako ZIP na
   stronie pomocy „Downloadable historical OHLCVT data” (serwer `assets.kraken.com`):
   archiwum całej historii i paczki kwartalne. Pliki mają nazwy `XBTUSD_60.csv` (para,
   interwał w minutach) i kolumny: czas, open, high, low, close, volume, trades. Interwał bez
   transakcji jest w nich pominięty.
2. **Transakcje z REST** dla okresu po ostatniej paczce kwartalnej. Kraken zwraca do 1000
   transakcji na zapytanie; dla BTC/USD to zwykle od jednej do kilku godzin pobierania na
   kwartał. Przerwane pobieranie rusza od zapisanego kursora.
3. **REST OHLC** dla ostatnich 30 dni świec 1 h (szybkie domknięcie do dziś).

Pliki Krakena nadpisują inne źródła, a świece z transakcji tylko uzupełniają brakujące
interwały.

## Kolejność komend

```bash
uv sync

# 1. Pary, reguły handlu i opłaty (zapis do data/kraken/asset_pairs.json)
uv run aurex-bots kraken instruments --pairs XBTUSD,ETHUSD

# 2. Pliki OHLCVT pobrane ręcznie ze strony Krakena (ZIP albo rozpakowany katalog)
uv run aurex-bots history import-ohlcvt ~/Pobrane/Kraken_OHLCVT.zip --interval 60 --interval 1440
uv run aurex-bots history import-ohlcvt ~/Pobrane/Kraken_OHLCVT_Q3_2026.zip --interval 60

# 3. Okres po ostatniej paczce: transakcje, z których od razu powstają świece 1 h
uv run aurex-bots history backfill-trades --instrument BTC/USD --since 2026-10-01 --build 60

# 4. Ostatnie 30 dni prosto z REST
uv run aurex-bots history fetch-ohlc --instrument BTC/USD --interval 60

# 5. Raport jakości (kod wyjścia 2, gdy bramka nie przechodzi)
uv run aurex-bots history report --instrument BTC/USD --interval 60 --out reports/

# 6. Eksport do Parquet dla backtestu
uv run aurex-bots history export-parquet --instrument BTC/USD --interval 60 \
  --out data/parquet/BTC-USD_60m.parquet
```

To samo dla `ETH/USD`. Baza domyślnie leży w `data/market.duckdb` (poza repozytorium).

## Raport jakości

Bramka przechodzi, gdy w oknie 730 dni kończącym się na ostatniej zamkniętej świecy:

- historia w bazie obejmuje co najmniej 730 dni,
- jest co najmniej 99% świec 1 h,
- żadna świeca nie ma niespójnego OHLC (low ponad open/close, high poniżej, cena ≤ 0).

Ostrzeżenia, które warto obejrzeć: świece z ruchem ponad 12 odchyleń (liczonych odporną
metodą MAD), brak najnowszych świec, wiersze odrzucone przy imporcie. Dla BTC/USD i ETH/USD
na Krakenie interwał 1 h bez żadnej transakcji praktycznie się nie zdarza, więc luka zwykle
oznacza brak danych, nie brak handlu.

## Model kosztów

Koszt jednego wykonania = opłata giełdy + połowa spreadu + poślizg (+ finansowanie dla
perpetual). Model nie ma wartości domyślnych: backtest bez jawnych założeń nie wystartuje.

- **Opłaty** biorą się z harmonogramu w AssetPairs (`fees`, `fees_maker`), z progiem
  według 30-dniowego wolumenu. Nie wpisujemy ich ręcznie.
- **Połowa spreadu**: mediana z kwotowań na żywo,
  `uv run aurex-bots kraken calibrate-spread --instrument BTC/USD --seconds 600`.
- **Poślizg**: `base_bps + impact_bps * sqrt(nominał / średni dzienny obrót)`. Współczynniki
  w [`config/costs/kraken-spot.example.yaml`](../config/costs/kraken-spot.example.yaml) to
  ostrożne założenia startowe; skalibrujemy je na wykonaniach z paper tradingu.
- **Latencja** (`latency_ms`) przesuwa wykonanie w backteście o czas od decyzji do
  potwierdzenia zlecenia.
- **Finansowanie** na spot musi być zerem (model to sprawdza).

Szybkie sprawdzenie, ile kosztuje zlecenie:

```bash
uv run aurex-bots costs --instrument BTC/USD --notional 1000 --adv 100000000
```

## Ograniczenia i co dalej

- **Sieć.** Środowisko, w którym powstał ten kod, nie łączy się z serwerami Krakena, więc
  testy używają ręcznie napisanych odpowiedzi zgodnych z dokumentacją API
  (`tests/fixtures/kraken`). Po otwarciu dostępu do `api.kraken.com`, `ws.kraken.com` i
  `assets.kraken.com` trzeba nagrać prawdziwe odpowiedzi
  (`uv run aurex-bots kraken record-fixtures`) i pobrać historię według kolejności wyżej.
- **TimescaleDB.** Na etapie badań wystarcza plik DuckDB. Stały zapis danych na żywo do
  TimescaleDB wejdzie razem z paper tradingiem (krok 15).
- **Perpetual.** Klient obsługuje na razie rynek spot. Kraken Futures ma osobne API
  (`futures.kraken.com`) i dojdzie po decyzji o perpetual.
- **Zysk nie jest gwarantowany.** Te narzędzia dają rzetelne dane i uczciwe koszty, żeby
  backtest nie obiecywał więcej, niż rynek da.
