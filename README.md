# AUREX Bots

Boty tradingowe dla platformy onenexora, korzystające z analiz terminala AUREX. Każde zlecenie
przechodzi przez niezależny silnik ryzyka, a bot trafia na rynek dopiero po przejściu bramek:
backtest, paper trading, pilot z minimalnym kapitałem, skalowanie.

> **Uczciwie o zyskach.** Żadna architektura nie gwarantuje zarobku. Ten system ma znaleźć i
> potwierdzić przewagę, ograniczać straty, gdy jej brak, i skalować tylko to, co działa na żywo.
> Nic w tym repozytorium nie jest poradą inwestycyjną. Handel na żywo wymaga wyraźnej decyzji
> właściciela zapisanej w dzienniku audytu.

## Stan projektu

| Faza | Zakres | Stan |
| --- | --- | --- |
| F0 | Decyzje, repozytorium, CI, ADR-y, polityka ryzyka | W toku: giełda wybrana (Kraken, ADR-B05) |
| F1 | `core`, dane rynkowe, historia, model kosztów | `core`, dane Krakena, narzędzia historii i model kosztów gotowe; 2 lata świec 1 h, 4 h i dziennych BTC i ETH pobrane i sprawdzone |
| F2 | Silnik (NautilusTrader), `risk`, `execution` (paper), `ledger`, `watchdog`, konsola | `risk`, silnik backtestu, `execution` na niby, `ledger`, strażnik (`watchdog`), alerty oraz [panel i konsola](docs/stocks.md#panel-i-konsola) bota na akcje gotowe; jedenaście zbadanych strategii nie przeszło bramki B2 ([pierwsza](docs/strategies/time-series-momentum.md#wynik-badania-21122026), [trzy na koszyku par](docs/strategies/basket-study-2026-12.md#wynik-badania-22122026), [finansowanie](docs/strategies/funding-carry.md#wynik-badania-22122026), [dwie na perpetualach](docs/strategies/perpetual-study-2026-12.md#wynik-badania-22122026), [trzy na akcjach z USA](docs/strategies/stock-study-2026-12.md#wynik-badania-24122026), [trend na branżach](docs/strategies/etf-study-2027-01.md#wynik-badania-2012027)) |
| F3 | Pilot techniczny na żywo | Nie rozpoczęty, wymaga Twojej zgody |
| F4–F6 | Sygnały, modele ML, skalowanie | Nie rozpoczęte |

Szczegóły kroków: [`docs/roadmap.md`](docs/roadmap.md).

## Cel i zakres wersji 1

Zarabiać tylko tam, gdzie przewaga jest potwierdzona na żywo, i tracić mało tam, gdzie jej nie
ma. Skuteczność mierzymy wynikiem netto po kosztach i w relacji do ryzyka, nie odsetkiem
trafionych transakcji.

- **Kapitał:** wyłącznie właściciela. Brak środków klientów.
- **Rynek na start:** krypto spot na Krakenie (zezwolenie MiCA CASP), BTC/USD i ETH/USD; kontrakty perpetual później.
- **Horyzont:** od godzin do dni. Bez HFT.
- **Automatyzacja:** start od L1 (bot proponuje, właściciel zatwierdza każde zlecenie).

Mierniki sukcesu i progi awansu: [`docs/validation-methodology.md`](docs/validation-methodology.md).

## Architektura w skrócie

Jedna droga na rynek: strategia → silnik ryzyka → moduł wykonania → giełda. Żaden komponent,
także AI, nie składa zleceń poza tą drogą. Opis: [`docs/architecture.md`](docs/architecture.md),
moduły: [`docs/modules.md`](docs/modules.md).

```
src/aurex_bots/
  core/       modele domeny, kwoty Decimal, czas UTC, błędy (bez zależności)
  risk/       polityka ryzyka, silnik ryzyka, kill switch (zależy tylko od core)
  platform/   logi JSON w schemacie repozytorium z maskowaniem sekretów
  integration/kraken/  publiczne REST i WebSocket v2 Krakena (bez kluczy)
  market_data/  świeżość danych, świece, magazyn DuckDB, import historii, raport jakości
  processing/   model kosztów transakcyjnych, wskaźniki
  strategies/   reguły strategii (czysta logika, bez giełdy i wielkości pozycji)
  strategy_runtime/  prowadzi bota: świeca → strategia → risk → zlecenie; adapter NautilusTrader
  execution/    zlecenia bez dubli, stop-loss na całą pozycję, giełda na niby (paper)
  ledger/       dziennik tylko do dopisywania, wynik, raport dzienny, eksport do rozliczeń
  watchdog/     strażnik: puls bota, własne limity, awaryjne zamknięcie pozycji
  monitoring/   alerty na Telegram i telefon, wskaźniki dla Prometheusa
  paper/        cały bot na niby: giełda paper + execution + risk + strategia + dziennik
  quant_lab/    backtest jednej pary i koszyka, miary (Deflated Sharpe, PBO), badanie według karty
  stocks/       bot na akcje w Alpace (paper): sesja, stop-lossy, strażnik, wyłącznik
  control/      prośby właściciela podpisane hasłem i stan bota dla panelu
  console/      panel i konsola w przeglądarce, bez kluczy giełdy
  cli/          komendy aurex-bots (składa moduły w całość)
config/
  risk-policy.yaml          polityka ryzyka v1
  watchdog.yaml             progi strażnika
  bots/*.yaml               konfiguracje botów (przykładowe mają w nazwie example)
  console/*.yaml            wyniki strategii i lista badań w panelu
  costs/*.yaml              założenia kosztowe do kalibracji
  research/*.yaml           zakres badań: daty, warianty i progi zapisane przed testem
docs/                       architektura, polityka ryzyka, ADR-y, runbooki, plan
tests/                      testy jednostkowe i testy własności (Hypothesis)
```

Granice warstw sprawdza `import-linter` w CI (np. `risk` nie może importować niczego poza `core`).

## Uruchomienie lokalne

Wymagania: Python 3.12+ i [uv](https://docs.astral.sh/uv/).

```bash
uv sync                      # instalacja zależności z uv.lock
uv run pytest                # testy
uv run ruff check . && uv run ruff format --check .
uv run mypy                  # typy (strict)
uv run lint-imports          # granice warstw
```

Pełna sekwencja CI: [`.github/workflows/ci.yml`](.github/workflows/ci.yml).

Dane rynkowe i historia (tylko dane publiczne, żadnych zleceń):

```bash
uv run aurex-bots kraken instruments --pairs XBTUSD,ETHUSD
uv run aurex-bots kraken stream --instrument BTC/USD --seconds 30
uv run aurex-bots history report --instrument BTC/USD --interval 60
```

Pełna kolejność pobierania 2 lat historii: [`docs/market-data.md`](docs/market-data.md).

Badanie strategii na pobranej historii (ok. 2 minut, wynik w `reports/`):

```bash
uv run aurex-bots backtest --study config/research/time-series-momentum.yaml \
  --bot config/bots/trend-btc-01.example.yaml --bot config/bots/trend-eth-01.example.yaml
```

Badanie trzech strategii na koszyku par (ok. minuty na 4 rdzeniach; przygotowanie danych opisuje
[`docs/market-data.md`](docs/market-data.md)):

```bash
uv run aurex-bots kraken instruments --out data/kraken/asset_pairs_all.json
uv run aurex-bots --db data/basket.duckdb basket backtest --jobs 4 \
  --study config/research/basket-2026-12.yaml --pairs data/kraken/asset_pairs_all.json
```

Badanie zarobku na finansowaniu perpetuali (kilkanaście sekund; skąd wziąć archiwum stawek, opisuje
[`docs/market-data.md`](docs/market-data.md#dane-perpetuali)):

```bash
uv run aurex-bots --db data/basket.duckdb carry fetch --funding-archive funding.zip
uv run aurex-bots --db data/basket.duckdb carry backtest
```

Badanie trendu i powrotu do średniej na perpetualach, w obie strony (dane jak wyżej):

```bash
uv run aurex-bots --db data/perps.duckdb perps backtest --jobs 4
```

## Bezpieczeństwo

- Klucze giełdowe tylko do handlu (bez wypłat), z listą IP, w sejfie. Nigdy w repozytorium,
  czacie, logach ani zmiennych CI. Szczegóły: [`docs/security.md`](docs/security.md).
- Logi maskują pola wyglądające na sekrety (`aurex_bots.platform.logging.redact`).

## Dokumentacja

| Dokument | Zawartość |
| --- | --- |
| [`docs/system-overview.md`](docs/system-overview.md) | Podsumowanie i przepływ jednego zlecenia |
| [`docs/architecture.md`](docs/architecture.md) | Architektura, decyzja ADR-0013 |
| [`docs/modules.md`](docs/modules.md) | Moduły i ich granice |
| [`docs/risk-policy.md`](docs/risk-policy.md) | Limity, kill switch, zasada asymetrii |
| [`docs/execution.md`](docs/execution.md) | Wykonanie zleceń, awarie, giełda na niby |
| [`docs/monitoring.md`](docs/monitoring.md) | Alerty na Telegram i telefon, panel Grafany |
| [`docs/watchdog.md`](docs/watchdog.md) | Strażnik, kill switch, uruchamianie bota na niby |
| [`docs/ledger.md`](docs/ledger.md) | Dziennik, pamięć bota po restarcie, raport dzienny, eksport |
| [`docs/market-data.md`](docs/market-data.md) | Dane Krakena, 2 lata historii, raport jakości, model kosztów |
| [`docs/validation-methodology.md`](docs/validation-methodology.md) | Backtest, walidacja, bramki B1–B4 |
| [`docs/signal-sources.md`](docs/signal-sources.md) | Weryfikacja źródeł sygnałów |
| [`docs/strategies/`](docs/strategies/) | Karty strategii i wyniki badań |
| [`docs/strategies-and-models.md`](docs/strategies-and-models.md) | Strategie bazowe i modele ML |
| [`docs/security.md`](docs/security.md) | Klucze, strefy sieciowe, zagrożenia TB-01–TB-08 |
| [`docs/compliance.md`](docs/compliance.md) | Regulacje w Polsce i UE |
| [`docs/roadmap.md`](docs/roadmap.md) | Plan działania krok po kroku |
| [`docs/adr/`](docs/adr/) | Decyzje architektoniczne ADR-B01–B07 |
| [`docs/source/`](docs/source/) | Pełny dokument źródłowy planu (v0.1) |
