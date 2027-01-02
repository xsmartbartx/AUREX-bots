# Architektura

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

## Decyzja ADR-0013: osobny projekt zamiast rozszerzenia terminala

**Boty powstają jako osobny projekt `aurex-bots` na onenexora.com, z własnym repozytorium, wdrożeniem, bazą danych i sejfem kluczy.** AUREX dostarcza im dane i analizy wyłącznie przez swoje publiczne API. Status: proponowana, do akceptacji właściciela. ADR-0013 uzupełnia ADR-0012 i go nie zmienia: terminal nadal nie wykonuje zleceń.

**Kontekst.** Definicja AUREX wyklucza wykonywanie zleceń (cele negatywne, ADR-0012, punkt 7.5). Zapisuje też wprost, że taka funkcja byłaby osobnym projektem z własnym modelem bezpieczeństwa i analizą prawną. Boty przechowują klucze do kont, działają 24/7 i składają zlecenia bez udziału człowieka.

| Kryterium | Moduł w terminalu AUREX | Osobny projekt (rekomendacja) |
| --- | --- | --- |
| Zgodność z definicją AUREX | Łamie ADR-0012 i cele negatywne | Zgodny: AUREX zostaje analityczny |
| Awaria lub wdrożenie terminala | Zatrzymuje boty przy otwartych pozycjach | Nie dotyka botów |
| Klucze API do giełd | W tej samej aplikacji co publiczny interfejs i agenci AI | W osobnej strefie; używa ich tylko moduł wykonania i awaryjnie watchdog |
| Prompt injection z dokumentów i newsów | Może dosięgnąć ścieżki zleceń | AI nie ma ścieżki do zleceń; decyduje deterministyczny silnik ryzyka |
| Cykl wydań | Wspólny z UI i AI terminala | Własny: wdrożenie tylko przy zamkniętych lub chronionych pozycjach |
| Regulacje, jeśli kiedyś dla klientów | Część regulowana wymieszana z terminalem | Część regulowana wydzielona od początku |
| Wykorzystanie analiz AUREX | Wywołania wewnątrz kodu | Przez API; boty są pierwszym klientem API AUREX |
| Doświadczenie użytkownika | Jedna aplikacja | Jedno logowanie (OIDC onenexora), konsola botów i podgląd w terminalu |
| Koszt startu | Najniższy | Wyższy o osobne repozytorium, CI i wdrożenie |

**Jak to wygląda w praktyce.**

- Konsola botów (np. `bots.onenexora.com`) daje pełną kontrolę: tworzenie botów, limity, przejście na handel na żywo.
- Terminal AUREX pokazuje widżet botów tylko do odczytu: status, wynik, pozycje. Jedyna akcja z terminala to „wstrzymaj wszystko”, bo zmniejsza ryzyko.
- Działania zmniejszające ryzyko są łatwe (jedno kliknięcie, komenda na Telegramie). Działania zwiększające ryzyko wymagają konsoli i ponownego uwierzytelnienia (WebAuthn lub TOTP).
- Wspólne fundamenty: ten sam stack co AUREX (Python, FastAPI, Next.js, PostgreSQL z TimescaleDB), standardy `COPILOT-PROMPTS`, model warstw z ADR-0001, schemat logów i bramki CI.

**Konsekwencje.**

- AUREX potrzebuje stabilnego, wersjonowanego API dla danych i analiz. To i tak jego zasada (API-first).
- Rejestr licencji AUREX (ADR-0010) musi zapisywać prawo do użycia danych w automatycznym handlu. Dane do składania zleceń boty pobierają bezpośrednio z giełdy lub od brokera.
- Gdy AUREX i boty buduje jedna osoba, prace trzeba ułożyć w kolejności, a nie prowadzić równolegle (sekcja „Plan działania”).

**Odrzucone warianty.** Moduł wewnątrz AUREX, z powodów w tabeli. Zewnętrzna platforma botów w modelu SaaS, bo wymaga oddania kluczy firmie trzeciej i nie korzysta z analiz AUREX. Gotowy framework jako cały system, bo ogranicza własny silnik ryzyka; framework zostaje użyty tylko jako silnik wykonawczy (ADR-B03).

## Architektura systemu

**System ma jedną drogę na rynek: strategia, silnik ryzyka, moduł wykonania, giełda. Żaden komponent, także AI, nie składa zleceń poza tą drogą.** Architektura stosuje model warstw z ADR-0001 i role modułów z `docs/modules.md`, tak samo jak AUREX.

```mermaid
flowchart TB
    AUREX["AUREX (API): analizy AI i makro"]:::ext
    SRC["Źródła sygnałów: TradingView, dostawcy"]:::ext
    VEN["Giełdy i brokerzy: krypto z CASP lub IBKR"]:::ext
    QL["quant-lab: backtest, trening ML"]
    SH["signal-hub: weryfikacja źródeł"]
    MD["market-data: ceny, arkusz, historia"]
    SR["strategy-runtime: intencja pozycji"]
    RISK["risk: jedyna brama na rynek"]:::main
    EX["execution: zlecenia, rekonsyliacja"]
    LED["ledger: transakcje, wynik"]
    CON["konsola i API: limity, zatwierdzenia, widżet w AUREX"]
    WD["watchdog: osobny serwer, zamyka pozycje"]
    AUREX -->|cechy| QL
    SRC -->|webhook, API| SH
    VEN -->|ceny| MD
    QL -->|modele| SR
    SH -->|zatwierdzone sygnały| SR
    MD -->|dane rynkowe| SR
    SR -->|intencja| RISK
    RISK -->|zlecenie po kontroli| EX
    EX -->|"zlecenie + stop-loss"| VEN
    EX --> LED
    LED -->|raporty| CON
    CON -->|limity| RISK
    WD -->|kill switch| VEN
    classDef ext stroke-dasharray: 4 4
    classDef main stroke-width:2px
```

Strzałki pokazują przepływ danych i zleceń. Zlecenie trafia na giełdę tylko przez `risk` i `execution`, a `watchdog` może zamknąć pozycje własnym kluczem.

Moduły i ich granice: [`modules.md`](modules.md). Przepływ danych: [`data-flow.md`](data-flow.md).

**Środowiska.** `dev`, `backtest`, `paper` (prawdziwe dane, symulowane wykonanie) i `live`. Ten sam kod strategii działa we wszystkich czterech; zmienia się tylko adapter wykonania.

**Technologie.** Python, FastAPI, PostgreSQL z TimescaleDB, Valkey, Next.js, Prometheus, Grafana i OpenTelemetry pochodzą ze stacku AUREX. Nowe zależności, każda z własnym ADR: NautilusTrader jako silnik (LGPL-3.0; ten sam kod strategii w backteście i na żywo), MLflow jako rejestr modeli, LightGBM i scikit-learn, Parquet z DuckDB do badań. Linia NautilusTrader 2.0 jest na etapie release candidate (2.0.0rc11 z 14.12.2026), więc wersja jest przypięta, a handel na żywo rusza tylko na wersji, która przeszła nasze testy kontraktowe ([PyPI](https://pypi.org/project/nautilus_trader/), [RELEASES.md](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md)).

**Miejsca wykonania.** NautilusTrader ma gotowe adaptery m.in. do Binance, Bybit, OKX, Coinbase International i Interactive Brokers ([PyPI](https://pypi.org/project/nautilus_trader/)). XTB odpada: nie oferuje API ani automatycznych strategii, a API wyłączył 14 marca 2025 ([XTB](https://www.xtb.com/cy/help-center/our-platforms-6-3/does-xtb-offer-investment-automation-tools-3)). Nieoficjalnych klientów odtworzonych z aplikacji nie używamy, bo nikt nie gwarantuje ich działania przy otwartych pozycjach.

**Aktualizacja z 21.12.2026 (ADR-B05).** Binance nie ma zezwolenia CASP w MiCA i w czerwcu 2026 wycofał wniosek w UE, więc nie jest kandydatem. Z giełd z adapterem NautilusTrader zezwolenie CASP mają m.in. Kraken (Irlandia; derywaty przez podmiot z licencją MiFID na Cyprze, adapter `nautilus_kraken`), OKX (Malta; MiFID dla kontraktów X-Perps) i Bybit EU (Austria; w UE tylko spot). Rekomendacja i wybór: [`adr/ADR-B05-pierwszy-rynek-i-gielda.md`](adr/ADR-B05-pierwszy-rynek-i-gielda.md). Źródła: [coinperps.com](https://www.coinperps.com/learn/mica-licensed-exchanges), [micawatch.com](https://micawatch.com/article/mica-licensed-crypto-exchanges-list-2026), [NautilusTrader: Kraken](https://nautilustrader.io/docs/latest/integrations/kraken/).

**Wersja NautilusTrader.** Na PyPI najnowsze stabilne wydanie to 1.231.0 (stan na 21.12.2026); linia 2.0 jest w fazie release candidate. Wersję przypinamy w ADR-B03 przy integracji silnika (krok 8).
