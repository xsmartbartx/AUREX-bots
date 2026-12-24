# Polityka ryzyka i kill switch

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Konfiguracja: [`config/risk-policy.yaml`](../config/risk-policy.yaml). Kod: `src/aurex_bots/risk/`.

## Zarządzanie ryzykiem i kill switch

**Silnik ryzyka jest jedyną bramą na rynek i ma prawo weta wobec każdej strategii i każdego modelu.** Wartości poniżej to ostrożne ustawienia startowe do zatwierdzenia przez Ciebie, a nie rekomendacja inwestycyjna.

| Limit | Wartość startowa | Działanie po przekroczeniu |
| --- | --- | --- |
| Ryzyko na transakcję | 0,25–0,5% kapitału bota, maks. 1% | Zlecenie zmniejszone lub odrzucone |
| Dzienna strata bota | 2% kapitału bota | Bot wstrzymany do północy UTC |
| Dzienna strata konta | 3% kapitału konta | Wszystkie boty wstrzymane |
| Obsunięcie bota od szczytu | 10% | Bot wstrzymany; powrót przez bramkę paper |
| Obsunięcie konta od szczytu | 15% | Kill switch poziomu 3 |
| Dźwignia efektywna | maks. 2x | Zlecenie odrzucone |
| Ekspozycja na instrument | maks. 25% kapitału konta (nominał) | Zlecenie przycięte |
| Pozycje skorelowane | Grupa o korelacji powyżej 0,7 liczona jak jedna pozycja | Zlecenie przycięte |
| Kontrola ceny | Limit ceny w paśmie ±1% od środka rynku; maksymalny nominał zlecenia | Zlecenie odrzucone |
| Częstotliwość | maks. 10 zleceń na minutę na bota | Bot wstrzymany |
| Świeżość danych | Dane starsze niż 5 s lub brak pulsu strumienia | Brak nowych zleceń |
| Rekonsyliacja | Rozbieżność trwająca dłużej niż 60 s | Konto wstrzymane |

**Kill switch ma trzy poziomy.**

1. **Pauza bota.** Bot nie otwiera nowych pozycji. Otwarte pozycje chronią stop-lossy.
2. **Pauza konta.** Wszystkie boty wstrzymane, otwarte zlecenia anulowane.
3. **Zamknięcie.** Wszystkie pozycje zamknięte, zlecenia anulowane, handel zablokowany do ręcznego odblokowania.

Uruchamiają go limity z tabeli, `watchdog` (utrata pulsu, seria odrzuceń giełdy) albo Ty: przyciskiem w konsoli, widżetem w AUREX lub komendą z Twojego konta na Telegramie. Odblokowanie po poziomie 2 lub 3 wymaga konsoli i ponownego uwierzytelnienia.

**Ochrona niezależna od naszego systemu.**

- Stop-loss po stronie giełdy przy każdej pozycji, więc pozycja jest chroniona nawet po awarii serwera.
- Mechanizm automatycznego anulowania zleceń po utracie połączenia (dead man’s switch), jeśli giełda go oferuje.
- Osobne subkonto na bota z ograniczonym kapitałem: strata bota nie przekroczy środków subkonta.
- Klucze bez prawa do wypłat i przelewów.

**Zasada asymetrii.** Zmniejszenie ryzyka działa natychmiast i z wielu miejsc. Zwiększenie ryzyka (bot na żywo, wyższy limit, większy kapitał) wymaga konsoli i ponownego uwierzytelnienia, a podniesienie limitu wchodzi w życie po 24 godzinach. Karencja chroni przed decyzjami podjętymi pod wpływem emocji po serii strat lub zysków.

## Polityka ryzyka v1 w kodzie

**Status: wersja 1.0.0, do zatwierdzenia przez właściciela.** Wartości z tabeli limitów są wpisane do `config/risk-policy.yaml` i sprawdzane przy każdej intencji przez `RiskEngine.evaluate`. Silnik jest czystą funkcją migawki stanu (konto, bot, rynek), więc ta sama decyzja zapada w backteście, paper tradingu i na żywo.

| Limit z tabeli | Kontrola w silniku | Skutek w kodzie |
| --- | --- | --- |
| Ryzyko na transakcję | `risk_budget` | Ilość = budżet / (odległość do stop-lossa + prowizje wejścia i wyjścia), zaokrąglona w dół do kroku ilości |
| Dzienna strata bota | `bot_daily_loss` | Odrzucenie i pauza bota do północy UTC (pauza czasowa w `KillSwitch`, trwa mimo odbicia wyniku), zgłaszana także przy nieświeżych danych |
| Dzienna strata konta | `account_daily_loss` | Odrzucenie i pauza konta (poziom 2) do północy UTC, zgłaszana także przy nieświeżych danych |
| Obsunięcie bota | `bot_drawdown` | Odrzucenie i żądanie kill switcha poziomu 1 (pauza bota), także przy nieświeżych danych |
| Obsunięcie konta | `account_drawdown` | Odrzucenie i żądanie kill switcha poziomu 3, także gdy intencji nie da się ocenić (np. przy nieświeżych danych) |
| Dźwignia efektywna | `effective_leverage` | Przycięcie ilości; brak zapasu oznacza odrzucenie |
| Ekspozycja na instrument | `instrument_exposure` | Przycięcie; liczone z pozycjami i otwartymi zleceniami otwierającymi |
| Pozycje skorelowane | `correlated_exposure` | Grupa z `correlation_groups` liczona jak jeden instrument |
| Kontrola ceny | `price_band`, `max_order_notional` | Cena graniczna w paśmie ±1% od środka rynku; nominał zlecenia przycięty |
| Częstotliwość | `order_rate` | Odrzucenie i żądanie pauzy bota |
| Świeżość danych | `data_freshness` | Odrzucenie każdej intencji, także zamknięcia (stop-loss po stronie giełdy chroni pozycję) |
| Rekonsyliacja | `reconciliation` | Odrzucenie i żądanie pauzy konta (poziom 2); sprawdzana przy każdej nowej cenie, a brak odpowiedzi giełdy też liczy się jako rozbieżność |

**Dodatkowe kontrole wynikające z dokumentu.** `stop_loss_side` (stop po właściwej stronie ceny), `self_trade_prevention` (bez krzyżowania z własnymi zleceniami, wymóg MAR i MiCA), `instrument_status`, `short_allowed` (na rynku spot nie ma pozycji krótkich), `lifecycle` (otwierać pozycje mogą tylko boty na etapach backtest, paper, pilot, live), `mode` (L0 tylko alerty), `bot_within_policy` (limity bota nie mogą być luźniejsze niż polityka) i `minimum_size` (minimum giełdy).

**Decyzje doprecyzowujące dokument (do akceptacji).**

1. **Zamknięcia są zawsze dozwolone.** Intencja `CLOSE` zmniejsza ryzyko, więc nie blokuje jej kill switch, limit strat, etap cyklu życia ani konfiguracja bota luźniejsza niż obecna polityka. Intencja zamknięcia nie ma własnej ceny: cenę zawsze ustala `risk` na krawędzi pasma. Wymaga tylko świeżych danych i ceny w paśmie. Zlecenie jest `reduce_only`, nie może odwrócić pozycji, a cena graniczna leży na krawędzi pasma, czyli zlecenie wykonuje się praktycznie od razu.
2. **Otwarcie przeciw istniejącej pozycji jest odrzucane.** Strategia musi najpierw wysłać `CLOSE`. Upraszcza to rozliczenie i wyklucza przypadkowe odwrócenie pozycji.
3. **Wielkość pozycji liczy wyłącznie `risk`.** Strategia podaje kierunek, stop-loss i pewność (0–1), która proporcjonalnie zmniejsza budżet ryzyka.
4. **Nominał wyceniany zachowawczo.** Nowa ekspozycja liczona jest po wyższej z cen: granicznej i ask, więc wycena pozycji po cenie rynkowej nie przekroczy limitu także przy sprzedaży.
5. **Stop-loss zaokrąglany w stronę ceny wejścia.** Mniejsza odległość oznacza mniejszą stratę przy wykonaniu stopu niż założona w budżecie.
6. **Twarde pułapy w kodzie.** `HARD_CEILINGS` w `risk/policy.py` (np. ryzyko na transakcję maks. 2%, dźwignia maks. 5x, obsunięcie konta maks. 35%) chronią przed literówką w konfiguracji. Podniesienie pułapu wymaga zmiany kodu i przeglądu.
7. **`max_order_notional` = 5000 w walucie konta.** Dokument nie podaje wartości; to założenie startowe do potwierdzenia przy wyborze kapitału pilota.

**Zasada asymetrii w kodzie.** `plan_limit_changes` porównuje obecne i proponowane limity: zmniejszenie ryzyka obowiązuje od razu, zwiększenie po `limit_increase_delay_hours` (min. 24 h) liczonych z obecnej polityki, więc karencji nie da się skrócić tą samą zmianą. `apply_due_changes` wprowadza zmiany, których czas minął: obniżenie działa także wtedy, gdy na karencję czeka nowsze podwyższenie, a podwyższenie zastąpione nowszą zmianą nie wchodzi w życie i nie ukrywa wcześniejszego obniżenia. **Ograniczenie na dziś:** plik `config/risk-policy.yaml` jest ładowany bezpośrednio, a aktywna wersja polityki i kolejka zmian nie są jeszcze nigdzie zapisywane. `ledger` zapisuje na razie tylko numer wersji polityki przy starcie bota. Dopóki nie przechowa jej treści i kolejki zmian, podwyższenie limitu w pliku nie przejdzie karencji automatycznie. Dlatego do tego czasu system działa wyłącznie w trybie paper/backtest, a włączenie trybu live będzie wymagać tej kontroli (pozycja na liście go-live).

8. **Spójność wejścia.** Intencja, bot, migawka bota, konto bota (`bot.account`), instrument i rynek muszą do siebie pasować; inaczej odrzucenie.
9. **Ponowna kontrola w trybie L1.** Decyzja jest ważna dla migawki stanu z chwili oceny. Zlecenie zatwierdzone przez właściciela przechodzi przez `risk` ponownie tuż przed wysłaniem.

10. **Limity strat działają także między decyzjami.** `RiskEngine.monitor` sprawdza stratę dzienną i obsunięcie bez intencji, a `strategy_runtime` wywołuje go przy każdej nowej cenie (w backteście co godzinę). Bot, który trzyma pozycję tygodniami, zostanie więc zatrzymany albo zamknięty od razu, a nie dopiero przy następnym sygnale.

11. **Limit ekspozycji działa także w trakcie trzymania, ale tylko w koszyku.** Gdy suma pozycji bota koszykowego (`BasketHost`) przekroczy przy dziennej decyzji 1,2 × limit ekspozycji, każda pozycja jest zmniejszana proporcjonalnie, do łącznej wartości limitu. Zmniejszenie to zwykła intencja `CLOSE` z ilością i przechodzi przez `risk`. Bot jednego instrumentu (`BotHost`) jeszcze tego nie robi. Pozycje długie i krótkie sumują się bez znaku, więc nie znoszą się nawzajem i dzielą ten sam limit.

**Kill switch w kodzie.** `KillSwitch` przyjmuje podniesienie poziomu z każdego kanału (konsola, widżet AUREX, Telegram, silnik ryzyka, watchdog). Zdjęcie blokady, także wznowienie pojedynczego bota, przyjmuje tylko z konsoli z ponownym uwierzytelnieniem. Silnik ryzyka sam nie zmienia stanu: zgłasza `kill_switch_triggers` w decyzji, a `KillSwitch.apply_triggers` je wykonuje. Pauzy czasowe (po dziennej stracie) wygasają same o północy UTC; `expire_timed_pauses` dopisuje ich wygaśnięcie do dziennika, a jeśli wcześniej nastąpi inna zmiana, wygaśnięcie jest zapisywane przed nią. Poziom 3 (`FLATTEN`) nie wygasa nigdy: podany czas wygaśnięcia jest pomijany. Każda zmiana tworzy `KillSwitchEvent`, budowany i walidowany przed zmianą stanu. Zdarzenia trafiają do `ledger`, a po restarcie przełącznik odtwarza się z nich. Gdy zapis się nie uda, wygrywa ostrożniejszy stan: blokada działa mimo to, a zdjęcie blokady nie dochodzi do skutku.

**Pauza a zlecenia w toku.** Pauza bota i pauza konta anulują też wejścia, które nie zdążyły się wykonać. Zlecenia zamykające i stop-lossy pracują dalej. Awaryjne zamknięcie przez `watchdog` jest jedyną sprzedażą bez decyzji `risk`; bot poznaje ją po przedrostku identyfikatora. Opis: [`watchdog.md`](watchdog.md).

**Testy.** Testy jednostkowe każdej kontroli oraz testy własności (Hypothesis): dla losowych stanów konta, rynku i limitów zaakceptowane zlecenie nigdy nie przekracza budżetu ryzyka, pasma ceny, ekspozycji, dźwigni ani nominału; żadna losowa sekwencja intencji nie wyprowadza konta poza limity; nieświeże dane i kill switch konta zawsze blokują otwarcia.
