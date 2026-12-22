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

1. **Pliki OHLCVT Krakena** (podstawa). Kraken udostępnia pełną historię świec na
   [stronie pomocy](https://support.kraken.com/articles/360047124832-downloadable-historical-ohlcvt-open-high-low-close-volume-trades-data)
   (serwer `assets.kraken.com`): archiwum całej historii w pięciu częściach (razem ok. 9,5 GB,
   stan na 30.09.2026) i paczki kwartalne. Pliki mają nazwy `XBTUSD_60.csv` (para,
   interwał w minutach) i kolumny: czas, open, high, low, close, volume, trades. Interwał bez
   transakcji jest w nich pominięty.
2. **Transakcje z REST** dla okresu po ostatniej paczce kwartalnej. Kraken zwraca do 1000
   transakcji na zapytanie, a limit to jedno zapytanie na sekundę. Okres 1.10–21.11.2026 to
   ok. 7600 zapytań dla BTC/USD (ponad 2 godziny) i ok. 2700 dla ETH/USD (ok. 45 minut).
   Przerwane pobieranie rusza od zapisanego kursora, a świece powstają tylko z w pełni
   pobranych interwałów.
3. **REST OHLC**: 720 ostatnich świec, czyli 30 dni dla 1 h, 120 dni dla 4 h i prawie 2 lata
   dla świec dziennych. Świece 4 h i 1 d nie potrzebują więc pobierania transakcji.

Świece z plików i z REST zapisują się w kolejności uruchamiania komend (późniejsza nadpisuje
wcześniejszą), a świece z transakcji tylko uzupełniają brakujące interwały. Oba źródła są
zgodne: na 1736 wspólnych świecach 4 h i 1 d różniły się dwie, i to tylko nieznacznie wolumenem
i liczbą transakcji (BTC/USD, 9–10.09.2026).

## Kolejność komend

```bash
uv sync

# 1. Pary i reguły handlu (zapis do data/kraken/asset_pairs.json)
uv run aurex-bots kraken instruments --pairs XBTUSD,ETHUSD

# 2. Pliki OHLCVT ze strony Krakena (ZIP albo rozpakowany katalog); pełne archiwum najpierw
#    trzeba złączyć z części, a paczki kwartalne (np. Kraken_OHLCVT_2026Q3.zip) działają od razu
cat Kraken_OHLCVT_Full.zip.part0* > Kraken_OHLCVT_Full.zip
uv run aurex-bots history import-ohlcvt Kraken_OHLCVT_Full.zip \
  --interval 60 --interval 240 --interval 1440

#    Wszystkie pary do dolara, także wycofane, do osobnego pliku na potrzeby koszyka. Świece 1 h
#    tylko dla par, które choć raz weszły do koszyka, bo wszystkie zajęłyby wiele gigabajtów
uv run aurex-bots --db data/basket.duckdb history import-ohlcvt katalog/ --quote USD --interval 1440
uv run aurex-bots --db data/basket.duckdb basket members \
  --study config/research/basket-2026-12.yaml --out data/basket-members.txt
uv run aurex-bots --db data/basket.duckdb history import-ohlcvt katalog/ --quote USD \
  --interval 60 --only data/basket-members.txt

# 3. Okres po ostatniej paczce: transakcje, z których od razu powstają świece 1 h
uv run aurex-bots history backfill-trades --instrument BTC/USD --since 2026-10-01 --build 60

#    (przerwane pobieranie wznawia ta sama komenda; wcześniejszy --since wymaga --restart)

# 4. Ostatnie 720 świec prosto z REST (tak samo --interval 240 i 1440)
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

- **Opłaty** są w [`config/fees/kraken-spot.yaml`](../config/fees/kraken-spot.yaml): stawki
  ze strony [kraken.com/pro/fees](https://www.kraken.com/pro/fees) z datą sprawdzenia. Kraken
  od 8.09.2026 zwraca w publicznym API puste `fees` i `fees_maker`
  ([changelog](https://docs.kraken.com/exchange/changelog)), więc cennik trzeba przeglądać
  ręcznie, najlepiej co miesiąc i przed każdą decyzją o awansie strategii. Stawki dla
  konkretnego konta poda prywatny endpoint TradeVolume, gdy dojdzie klucz API (krok 16).
- **Połowa spreadu**: mediana z kwotowań na żywo,
  `uv run aurex-bots kraken calibrate-spread --instrument BTC/USD --seconds 600`. Pomiar z
  21.12.2026 (5 minut): 0,011 bps dla BTC/USD i 0,034 bps dla ETH/USD, czyli bardzo mało wobec
  opłaty 80 bps. To krótka próbka ze spokojnego rynku, dlatego narzut `base_bps` zostaje.
- **Poślizg**: `base_bps + impact_bps * sqrt(nominał / średni dzienny obrót)`. Współczynniki
  w [`config/costs/kraken-spot.example.yaml`](../config/costs/kraken-spot.example.yaml) to
  ostrożne założenia startowe; skalibrujemy je na wykonaniach z paper tradingu.
- **Latencja** (`latency_ms`) przesuwa wykonanie w backteście o czas od decyzji do
  potwierdzenia zlecenia.
- **Finansowanie** na spot musi być zerem (model to sprawdza).

Szybkie sprawdzenie, ile kosztuje zlecenie:

```bash
uv run aurex-bots costs --instrument BTC/USD --notional 1000 --adv 360000000
```

Na najniższym progu opłat (maker 0,40%, taker 0,80%) wejście i wyjście zleceniami taker za
1000 USD kosztuje ok. 1,65% nominału. Strategia musi więc zarabiać na transakcji wyraźnie
więcej, żeby cokolwiek zostało; częsty handel na tym progu jest nieopłacalny.

## Dane perpetuali

Potrzebne do [badania finansowania](strategies/funding-carry.md) i
[badania strategii w obie strony](strategies/perpetual-study-2026-12.md). Tylko dane publiczne, bez
kluczy.

- **Ceny rozliczeniowe** (`mark`), świece 1 h: `futures.kraken.com`, pełna historia od startu kontraktu.
- **Transakcje** (`trade`): te same świece z obrotem w sztukach. API oddaje też historię kontraktów
  wycofanych, a ich listę daje archiwum stawek. Godzina bez transakcji ma tu świecę z obrotem zero i
  powtórzoną ceną, inaczej niż w archiwum spot, gdzie takiej godziny po prostu nie ma.
- **Stawki finansowania**: API oddaje tylko ostatni rok. Starsze są w ZIP-ie na stronie
  [Export historical funding rates](https://support.kraken.com/articles/export-historical-funding-rates)
  (serwer `assets-cms.kraken.com`, ok. 110 MB, wszystkie kontrakty). Archiwum nie jest rozpakowywane na
  dysk.
- Stawka w archiwum jest zawsze godzinowa. Do 29.09.2022 obowiązywała przez cztery godziny i ma
  jeden wiersz na taki okres, więc import rozpisuje ją na godziny.
- Komenda bierze daty z pliku badania i nie zapisuje niczego z okresu zamrożonego.

```bash
uv run aurex-bots --db data/basket.duckdb carry fetch --funding-archive funding.zip
```

**Dane do badania w obie strony** leżą w osobnym pliku, bo świece godzinowe łączą tam cenę
rozliczeniową z obrotem z transakcji, a dzienne są w całości z transakcji i służą do wyboru koszyka:

```bash
uv run aurex-bots perps instruments
uv run aurex-bots --db data/perps.duckdb perps fetch --funding-archive funding.zip
```

Pobieranie trwa ok. godziny, bo pilnujemy jednego zapytania na sekundę. Przerwane można
powtórzyć tą samą komendą.

## Ograniczenia i co dalej

- **Zmiany po stronie Krakena.** Parsery sprawdza test kontraktowy na prawdziwych
  odpowiedziach REST i WebSocket z 21.12.2026 (`tests/fixtures/kraken/recorded`). Testy nie
  łączą się z siecią, więc zmianę API wykryje dopiero ponowne nagranie.
  `uv run aurex-bots kraken record-fixtures` nagrywa odpowiedzi REST; wiadomości WebSocket
  (`ws_v2_messages.jsonl`) trzeba na razie zapisać ręcznie.
- **TimescaleDB.** Na etapie badań wystarcza plik DuckDB. Stały zapis danych na żywo do
  TimescaleDB wejdzie razem z paper tradingiem (krok 15).
- **Perpetual.** Są tylko dane historyczne do badań ([niżej](#dane-perpetuali)). Kwotowania na żywo i
  zlecenia dojdą po decyzji o perpetual.
- **Zysk nie jest gwarantowany.** Te narzędzia dają rzetelne dane i uczciwe koszty, żeby
  backtest nie obiecywał więcej, niż rynek da.
