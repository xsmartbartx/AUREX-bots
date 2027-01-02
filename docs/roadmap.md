# Plan działania

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Ten plik jest aktualizowany po każdym kroku.

## Plan działania krok po kroku

**Pierwsze realne zlecenia (pilot techniczny na minimalnych pozycjach) po ok. 8–12 tygodniach; zewnętrzne sygnały i modele ML dochodzą po pilocie i przechodzą te same bramki.** Pierwszy bot z ML na żywo realnie po 5–7 miesiącach. Szacunki zakładają jedną osobę z AI i są do ponownej oceny po fazie F2, tak jak w planie AUREX.

```mermaid
flowchart TB
    F0["F0 · Decyzje i fundamenty · 1–2 tyg."] -->|"G0: ADR-y zaakceptowane, polityka ryzyka podpisana"| F1["F1 · Dane i laboratorium · 2–3 tyg."]
    F1 -->|"G1: co najmniej 2 lata czystej historii, model kosztów"| F2["F2 · Silnik, ryzyko i paper trading · 5–7 tyg."]
    F2 -->|"G2: testy risk, kill switch, bramka B3 (≥4 tyg. paper, ≥50 transakcji)"| F3["F3 · Pilot techniczny na żywo · co najmniej 4 tyg."]
    F3 -->|"G3: zero rozbieżności"| F6["F6 · Skalowanie · ciągle"]
    F2 -->|"równolegle z pilotem"| F4["F4 · Sygnały · 2–3 tyg."]
    F4 -->|"G4: karty wyników"| F5["F5 · Modele ML v1 · 3–5 tyg."]
    F5 -->|"G5: ML bije bazę (B2)"| ML["Boty z ML przez B3 i B4 · co najmniej 8 tyg."]
    ML --> F6
```

Ścieżka F0–F3 prowadzi do handlu na żywo. Sygnały i modele (F4, F5) startują równolegle z pilotem i dołączają do skalowania dopiero po bramkach B3 i B4.

**Kolejność względem AUREX.** Fazy F0–F3 nie zależą od AUREX, bo dane do handlu przychodzą z giełdy. Faza F4 potrzebuje API analiz AUREX, czyli jego etapu 2. Przy jednej osobie proponowana kolejność: AUREX etap 1, boty F0–F2, AUREX etap 2 w czasie pilotu F3, boty F4–F5, dalsze etapy AUREX równolegle z F6.

**Kroki budowy.** Każdy krok to jedna sesja pracy z jasnym wynikiem, realizowana po kolei.

1. **F0.** Odpowiedzi na otwarte pytania, wybór rynku i giełdy, akceptacja ADR-0013. — _◐ w toku: giełda wybrana (Kraken, ADR-B05); pozostałe pytania otwarte_
2. **F0.** Repozytorium `aurex-bots` w układzie standardów `COPILOT-PROMPTS` (z poprawkami z punktu 6.2 definicji AUREX) i CI z pełną sekwencją etapów. — _✓ zrobione; zgodność ze szczegółami `COPILOT-PROMPTS` do potwierdzenia, bo repozytorium standardów nie było dostępne w tej sesji_
3. **F0.** ADR-B01 do ADR-B07 oraz polityka ryzyka v1 w `docs/risk-policy.md`. — _◐ w toku: ADR-B01–B07 jako propozycje, polityka ryzyka v1 do zatwierdzenia_
4. **F1.** `core`: modele domeny, kwoty dziesiętne, czas UTC, błędy, schematy Pydantic. — _✓ zrobione_
5. **F1.** `market-data`: strumień WebSocket i REST wybranej giełdy przez `integration`, zapis do TimescaleDB, kontrola świeżości i luk. — _✓ zrobione dla Krakena (REST, WebSocket v2, świeżość, luki); zapis do DuckDB zamiast TimescaleDB, bo na etapie badań wystarcza plik lokalny. TimescaleDB wróci przy paper tradingu (krok 15), gdy dane na żywo będą zapisywane bez przerwy. Sprawdzone na żywym REST i WebSocket Krakena 21.12.2026._
6. **F1.** Historia: co najmniej 2 lata danych w Parquet z DuckDB i raport jakości. — _● gotowe: BTC/USD i ETH/USD, świece 1 h, 4 h i dzienne za pełne 2 lata; każdy zestaw ma co najmniej 99,9% świec i przechodzi bramkę jakości (22.12.2026), opis: [`market-data.md`](market-data.md)_
7. **F1.** Model kosztów: prowizje, spread, poślizg i finansowanie, skalibrowane do cennika giełdy. — _◐ model gotowy, opłaty z cennika Krakena z 21.12.2026 (`config/fees/kraken-spot.yaml`); poślizg to założenie startowe do kalibracji w paper_
8. **F2.** Integracja NautilusTrader i pierwszy backtest strategii bazowej na naszych danych. — _✓ zrobione: silnik, badanie według karty i raport. Strategia bazowa `time_series_momentum` 0.1.0 nie przeszła bramki B2, wynik: [`strategies/time-series-momentum.md`](strategies/time-series-momentum.md#wynik-badania-21122026). Trzy następne strategie na koszyku 66 par też nie przeszły, wynik: [`strategies/basket-study-2026-12.md`](strategies/basket-study-2026-12.md#wynik-badania-22122026). Zarobek na finansowaniu perpetuali dał ok. 4% rocznie, czyli tyle co bony skarbowe, i też nie przeszedł: [`strategies/funding-carry.md`](strategies/funding-carry.md#wynik-badania-22122026). Trend i powrót do średniej na perpetualach, z pozycjami krótkimi i opłatą 0,05%, też nie przeszły: [`strategies/perpetual-study-2026-12.md`](strategies/perpetual-study-2026-12.md#wynik-badania-22122026)_
9. **F2.** `risk`: kontrole przed zleceniem, wielkość pozycji, limity, wyłączniki i testy własności. — _✓ zrobione wcześniej (nie zależy od giełdy): silnik ryzyka, kill switch, testy własności_
10. **F2.** `execution`: adapter paper, idempotencja, rekonsyliacja. — _✓ zrobione: giełda na niby na prawdziwych kwotowaniach, zapis przed wysłaniem, stop-loss zawsze na całą pozycję (wraca też po niewykonanym wyjściu), testy z losowymi awariami; opis: [`execution.md`](execution.md)_
11. **F2.** `ledger`: dziennik zdarzeń, wynik, raport dzienny. — _✓ zrobione: dziennik tylko do dopisywania z łańcuchem skrótów, pamięć bota po restarcie (blokady, limity strat, stop-lossy), raport dzienny i eksport CSV; opis: [`ledger.md`](ledger.md)_
12. **F2.** `watchdog` i kill switch na osobnym serwerze oraz pierwsze ćwiczenie trzech poziomów. — _◐ strażnik działa jako osobny program, a ćwiczenie trzech poziomów na żywych cenach zaliczone 22.12.2026; opis: [`watchdog.md`](watchdog.md). Osobny serwer czeka na decyzję o budżecie_
13. **F2.** Monitoring i alerty: Grafana, Telegram, telefon. — _◐ alerty, wskaźniki i panel gotowe, sprawdzone w próbie 22.12.2026; do odhaczenia brakuje testu na Twoim telefonie; opis: [`monitoring.md`](monitoring.md)_
14. **F2.** `api` i `console-web` w wersji MVP: boty, pozycje, wynik, limity, kill switch, kolejka zatwierdzeń L1. — _◐ panel i konsola bota na akcje działają na serwerze; opis: [`stocks.md`](stocks.md#panel-i-konsola). Brakuje kolejki zatwierdzeń L1 i API dla widżetu w AUREX_
15. **F2.** Paper trading 2–3 strategii bazowych przez co najmniej 2 tygodnie. — _◐ bot na akcje działa na serwerze na koncie paper od 31.12.2026 jako próba programu, a wyłącznik sprawdzono tam na pustym koncie; zamykania otwartych pozycji jeszcze nie. Brakuje strategii, która przeszła B2; opis: [`stocks.md`](stocks.md#co-dalej)_
16. **F3.** Adapter live, sejf kluczy, subkonto i pilot techniczny na minimalnych pozycjach. — _○ do zrobienia_
17. **F3.** Przegląd tygodniowy: live kontra paper kontra backtest; kalibracja kosztów. — _○ do zrobienia_
18. **F4.** `signal-hub`: format sygnału, webhook TradingView, konektor API AUREX i wybrane źródła. — _○ do zrobienia_
19. **F4.** Wirtualny handel na sygnałach i karty wyników źródeł. — _○ do zrobienia_
20. **F5.** Cechy point-in-time i etykiety potrójnej bariery w `quant-lab`. — _○ do zrobienia_
21. **F5.** Modele v1 (reżim, zmienność, meta-labeling) z walidacją walk-forward, purged k-fold i rejestrem MLflow. — _○ do zrobienia_
22. **F5.** Champion/challenger i bramki awansu w konsoli. — _○ do zrobienia_
23. **F6.** Alokator kapitału między botami (L3) i reguły skalowania. — _○ do zrobienia_
24. **F6.** Automatyczny retrening według harmonogramu i dryfu, z awansem tylko do paper. — _○ do zrobienia_
25. **F6.** Bramka prawna przed jakąkolwiek usługą dla użytkowników onenexora. — _○ do zrobienia_

**Korekta bramki G2 (21.12.2026).** Dokument źródłowy dopuszczał pilot po 2 tygodniach paper tradingu, a bramka B3 wymaga co najmniej 4 tygodni i 50 transakcji. Obowiązuje ostrzejszy warunek: pilot na żywo (F3) dopiero po spełnieniu B3.

## Stan odpowiedzi na otwarte pytania (21.12.2026)

Dopóki właściciel nie odpowie inaczej, praca idzie według założeń domyślnych z dokumentu.

| Pytanie | Założenie robocze | Status |
| --- | --- | --- |
| Rynek i miejsce wykonania | Akcje z USA na koncie paper w Alpace; Kraken zostaje dla kryptowalut | Wybór właściciela 23.12.2026 (ADR-B12, plan w [`stocks.md`](stocks.md)) |
| Kapitał | Wyłącznie właściciela | Założenie domyślne |
| Horyzont | Od godzin do dni (świece 1h–4h) | Założenie domyślne |
| Tryb startowy | L1: każde zlecenie zatwierdza właściciel | Założenie domyślne |
| „Sprawdzone sygnały” | Do ustalenia przed fazą F4 | Pytanie otwarte |
| Kolejność względem AUREX | Boty F0–F2 teraz, na prośbę właściciela | Założenie domyślne |
| Budżet miesięczny | Do ustalenia przed krokiem 5 (serwer, dane) | Pytanie otwarte |
| Nazwa i adres | „AUREX Bots”, `bots.onenexora.com` | Założenie domyślne |
| Język dokumentacji | Dokumentacja po polsku, kod i identyfikatory po angielsku | Założenie domyślne |

**Handel na żywo (F3) nie ruszy bez wyraźnej decyzji właściciela** zapisanej w dzienniku audytu i bez przejścia checklisty [`runbooks/go-live-checklist.md`](runbooks/go-live-checklist.md).

## Otwarte pytania (z dokumentu źródłowego)

**Odpowiedzi na te pytania zamykają fazę F0 i ustalają założenia z sekcji „Cele, zakres i mierniki sukcesu”.**

- [ ] Rynek i miejsce wykonania na start: krypto (która giełda), akcje, ETF i futures przez Interactive Brokers, czy forex?
- [ ] Kapitał: tylko Twój lub firmy, czy w przyszłości także użytkowników onenexora?
- [ ] Horyzont: intraday (minuty do godzin) czy swing (dni do tygodni)?
- [ ] Tryb startowy: L1 z Twoim zatwierdzaniem każdego zlecenia czy od razu L2 w limitach?
- [ ] Jakie konkretnie „sprawdzone sygnały” masz na myśli: kanały, dostawcy, własne alerty TradingView?
- [ ] Kto buduje i w jakiej kolejności względem AUREX: boty najpierw czy według propozycji z planu?
- [ ] Miesięczny budżet na serwery, dane i ewentualne płatne sygnały.
- [ ] Nazwa produktu i adres: „AUREX Bots” i `bots.onenexora.com`, czy inaczej?
- [ ] Język dokumentacji w repozytorium: polski czy angielski, jak definicja AUREX?
