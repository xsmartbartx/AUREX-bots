# AUREX Bots — architektura, plan działania i dokumentacja

| Pole | Wartość |
|---|---|
| Status | Propozycja do akceptacji właściciela |
| Wersja | 0.1 |
| Data | 2026-12-21 |
| Wejścia | Definicja AUREX (`claude/aurex-project-definition.md`), standardy repozytorium `COPILOT-PROMPTS` |
| Wersja edytowalna | [Claude Doc: AUREX Bots — architektura, plan działania i dokumentacja](https://claude.ai/artifact/4t36AgrsVv2HkeUfN25cKs) |
| Następny krok | Odpowiedzi na „Otwarte pytania”, akceptacja ADR-0013 |

## Podsumowanie

**Boty budujemy jako osobny projekt na onenexora.com (roboczo „AUREX Bots”), który korzysta z terminala AUREX przez jego API.** Terminal pozostaje warstwą analityczną, tak jak przewiduje jego definicja (ADR-0012: bez wykonywania zleceń). Pełne uzasadnienie zawiera decyzja ADR-0013 poniżej.

- **Co robią boty.** Łączą trzy źródła przewagi: analizy AUREX (AI, makro, fundamenty, Market Impact Graph), zweryfikowane sygnały zewnętrzne i własne strategie ilościowe z modelami ML. Każde zlecenie przechodzi przez niezależny silnik ryzyka.
- **Sygnały są sprawdzane, nie zakładane.** Każde źródło najpierw handluje „na sucho” i buduje własną, mierzalną historię wyników. Na prawdziwe zlecenia wpływa dopiero po przejściu progów statystycznych.
- **Trening bez oszukiwania się.** Walidacja walk-forward, zliczanie wszystkich prób i model champion/challenger. Nowa wersja bota trafia na rynek tylko przez bramki: backtest, paper trading, pilot z minimalnym kapitałem, skalowanie.
- **Ochrona kapitału przed zyskiem.** Limity dzienne, limity obsunięcia, stop-lossy po stronie giełdy i trzystopniowy kill switch działają niezależnie od strategii.
- **Start wąsko.** Jeden rynek, jedno miejsce wykonania, 2–3 strategie bazowe, wyłącznie Twój kapitał. Pierwsze realne zlecenia (pilot techniczny) po ok. 8–12 tygodniach pracy jednej osoby z AI; szacunek do weryfikacji po fazie F2.
- **Usługa dla użytkowników onenexora później i warunkowo.** Copy trading, sygnały lub boty na kontach klientów to działalność regulowana. Wymaga analizy prawnej i licencji przed startem.
- **Uczciwie o zyskach.** Żadna architektura nie gwarantuje zarobku. Ten system ma znaleźć i potwierdzić przewagę, ograniczać straty, gdy jej brak, i skalować tylko to, co działa na żywo.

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

## Cele, zakres i mierniki sukcesu

**Cel: zarabiać tylko tam, gdzie przewaga jest potwierdzona na żywo, i tracić mało tam, gdzie jej nie ma.** Skuteczność mierzymy wynikiem netto po kosztach i w relacji do ryzyka, nie odsetkiem trafionych transakcji.

**Punkt odniesienia.** Według ESMA 74–89% rachunków detalicznych traci pieniądze na CFD, przy średniej stracie od 1 600 do 29 000 EUR na klienta ([ESMA, 27.03.2018](https://www.esma.europa.eu/node/84933)). Automatyzacja sama nie zmienia tego wyniku. Zmienia go dyscyplina: weryfikacja, pełne koszty w modelu i twarde limity.

**Zakres wersji 1 (założenia do potwierdzenia w sekcji „Otwarte pytania”).**

- **Kapitał:** wyłącznie Twój lub Twojej firmy. Brak środków klientów.
- **Rynek na start:** krypto spot i kontrakty perpetual na giełdzie z zezwoleniem CASP. Powody: handel 24/7, dobre API, dane rynkowe bez osobnej licencji do własnego handlu. Drugi kandydat: akcje, ETF i futures przez Interactive Brokers.
- **Horyzont:** od minut do dni (intraday i swing). Bez HFT, bo tej rywalizacji nie wygrywa się infrastrukturą detaliczną.
- **Poziomy automatyzacji:** L0 alerty w konsoli; L1 bot proponuje, Ty zatwierdzasz; L2 automat w limitach; L3 portfel botów z alokatorem kapitału. Start od L1, przejście na L2 po pilocie.
- **Poza zakresem v1:** HFT i market making, opcje, środki innych osób, odsprzedaż sygnałów.

**Mierniki sukcesu.** Progi są propozycją do zatwierdzenia w polityce ryzyka.

| Miernik | Definicja | Wstępny próg awansu bota |
| --- | --- | --- |
| Wynik netto | Zysk po prowizjach, spreadzie, poślizgu i opłatach finansowania | Dodatni w paper tradingu i w pilocie |
| Deflated Sharpe Ratio | Sharpe skorygowany o liczbę przetestowanych wariantów i grube ogony | Prawdopodobieństwo dodatniego Sharpe ≥ 95% poza próbą uczącą |
| Wartość oczekiwana transakcji | Średni wynik w R (wielokrotności ryzyka na transakcję) | Dolna granica 95% przedziału ufności > 0 |
| Maksymalne obsunięcie | Spadek kapitału bota od szczytu | Poniżej limitu z polityki ryzyka |
| Poślizg na żywo | Różnica ceny wykonania i ceny z modelu, w punktach bazowych | Nie gorszy niż założony w backteście |
| Rekonsyliacja | Rozbieżności pozycji między systemem a giełdą | Zero nierozwiązanych dłużej niż 60 s |
| Dostępność silnika | Czas pracy w miesiącu | ≥ 99,5% |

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

**Moduły.**

| Moduł | Warstwa | Odpowiada za | Nie może |
| --- | --- | --- | --- |
| `core` | Core | Modele domeny (instrument, sygnał, intencja, zlecenie, transakcja, pozycja), kwoty w arytmetyce dziesiętnej, czas UTC, błędy | Zawierać logiki biznesowej |
| `market-data` | Moduły | Strumienie cen i arkusza zleceń z giełdy, historia, kontrola jakości i świeżości | Podać przeterminowanych danych bez flagi |
| `signal-hub` | Moduły | Pobieranie, normalizacja i deduplikacja sygnałów; wirtualny handel na każdym sygnale; karta wyników źródła | Przekazać sygnału ze źródła bez statusu „zatwierdzone” |
| `quant-lab` | Moduły | Badania, backtest, cechy point-in-time, trening modeli, rejestr modeli | Wdrożyć modelu z pominięciem bramek |
| `strategy-runtime` | Moduły | Uruchamianie botów na silniku; wynikiem jest intencja pozycji, nie zlecenie | Wysyłać zleceń bezpośrednio |
| `risk` | Moduły, krytyczny | Wielkość pozycji, limity, wyłączniki, kontrola przed każdym zleceniem | Zostać pominięty; zmieniać logiki strategii |
| `execution` | Moduły, krytyczny | Zlecenia, idempotencja, rekonsyliacja z giełdą, adaptery paper i live | Przyjąć zlecenia bez decyzji `risk` |
| `ledger` | Moduły | Niezmienny dziennik zdarzeń, wynik, raporty, eksport do rozliczeń | Nadpisać zdarzenia |
| `watchdog` | Moduły, osobny host | Nadzór pracy, kill switch, awaryjne zamykanie pozycji | Otworzyć pozycji |
| `integration` | Platforma | Jedyne wyjście do sieci: adaptery giełd, API AUREX, źródła sygnałów, powiadomienia | Przekazywać surowych odpowiedzi dalej |
| `analysis` | Platforma | Inferencja modeli ML; cechy z modeli językowych (np. klasyfikacja newsów) przez `integration` | Mieć jakąkolwiek drogę do zleceń |
| `processing` | Platforma | Deterministyczne obliczenia: wskaźniki, cechy, wynik, miary ryzyka | Czytać i pisać zasobów zewnętrznych |
| `validation`, `logging` | Platforma | Schematy na każdej granicy; logi w schemacie repozytorium; dziennik audytu | Zapisywać kluczy, tokenów i danych osobowych |
| `security` | Security | Tożsamość (OIDC onenexora), role, ponowne uwierzytelnienie, dostęp do sejfu kluczy | Zmieniać logiki biznesowej |
| `api`, `console-web` | Interfejs | REST i WebSocket dla konsoli i widżetu w AUREX | Udostępnić akcji zwiększającej ryzyko bez ponownego uwierzytelnienia |
| `pipeline` | Pipeline | CI/CD; harmonogram: dane historyczne, retrening, raporty nocne | Zawierać logiki biznesowej |

**Przepływ jednego zlecenia.**

1. `market-data` publikuje nową świecę lub zmianę arkusza. `signal-hub` publikuje zatwierdzony sygnał.
2. `strategy-runtime` łączy dane, sygnały i predykcje z `analysis` w intencję: instrument, docelowa pozycja, uzasadnienie.
3. `risk` liczy wielkość pozycji i sprawdza wszystkie limity. Odrzucenie trafia do `ledger` z powodem.
4. Zaakceptowana intencja staje się zleceniem z ceną graniczną i stop-lossem.
5. W trybie L1 zlecenie czeka na Twoje zatwierdzenie w konsoli.
6. `execution` wysyła zlecenie z unikalnym identyfikatorem klienta i od razu stawia stop-loss po stronie giełdy.
7. Potwierdzenia i transakcje zasilają `ledger`. Rekonsyliacja co 15–30 s porównuje stan z giełdą.
8. `watchdog` niezależnie pilnuje pulsu, wyniku i ekspozycji. Może zatrzymać system i zamknąć pozycje.

**Środowiska.** `dev`, `backtest`, `paper` (prawdziwe dane, symulowane wykonanie) i `live`. Ten sam kod strategii działa we wszystkich czterech; zmienia się tylko adapter wykonania.

**Technologie.** Python, FastAPI, PostgreSQL z TimescaleDB, Valkey, Next.js, Prometheus, Grafana i OpenTelemetry pochodzą ze stacku AUREX. Nowe zależności, każda z własnym ADR: NautilusTrader jako silnik (LGPL-3.0; ten sam kod strategii w backteście i na żywo), MLflow jako rejestr modeli, LightGBM i scikit-learn, Parquet z DuckDB do badań. Linia NautilusTrader 2.0 jest na etapie release candidate (2.0.0rc11 z 14.12.2026), więc wersja jest przypięta, a handel na żywo rusza tylko na wersji, która przeszła nasze testy kontraktowe ([PyPI](https://pypi.org/project/nautilus_trader/), [RELEASES.md](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md)).

**Miejsca wykonania.** NautilusTrader ma gotowe adaptery m.in. do Binance, Bybit, OKX, Coinbase International i Interactive Brokers ([PyPI](https://pypi.org/project/nautilus_trader/)). XTB odpada: nie oferuje API ani automatycznych strategii, a API wyłączył 14 marca 2025 ([XTB](https://www.xtb.com/cy/help-center/our-platforms-6-3/does-xtb-offer-investment-automation-tools-3)). Nieoficjalnych klientów odtworzonych z aplikacji nie używamy, bo nikt nie gwarantuje ich działania przy otwartych pozycjach.

## Sygnały: pobieranie, weryfikacja i ocena źródeł

**Żadne źródło sygnałów nie jest „sprawdzone”, dopóki nasz system sam go nie sprawdzi.** Każdy sygnał przechodzi wirtualny handel z pełnymi kosztami. Na prawdziwe zlecenia wpływają tylko źródła z dodatnią i istotną statystycznie wartością oczekiwaną.

| Źródło | Co daje | Jak pobieramy | Główne ryzyko |
| --- | --- | --- | --- |
| Analizy AUREX | Sentyment i streszczenia newsów z dowodami, scenariusze Macro Agent, Market Impact Graph, fundamenty, alerty Thesis Monitor | API AUREX, konto serwisowe tylko do odczytu | Opóźnienie; licencja danych źródłowych |
| Twoje alerty TradingView | Sygnały z Twoich skryptów Pine | Webhook z sekretem w treści i listą dozwolonych adresów IP nadawcy | Podrobiony webhook |
| Płatni dostawcy sygnałów | Sygnały z historią potwierdzoną przez stronę trzecią | API dostawcy, gdy licencja pozwala na użycie automatyczne | Wyniki pokazywane wybiórczo; warunki licencji |
| Kanały Telegram i Discord | Sygnały społeczności | Oficjalne API, tylko kanały, do których masz prawo | Wysokie: pump & dump, kasowanie przegranych wpisów |
| Dane derywatów krypto | Stopy finansowania, otwarte pozycje, likwidacje, bazis | Publiczne API giełd | Niskie |
| Kalendarz wydarzeń | Okna blokady przed publikacjami makro i decyzjami banków centralnych | AUREX i kalendarz ekonomiczny | Niskie |

**Jak sygnał staje się wiarygodny.**

1. **Walidacja i normalizacja.** Schemat, mapowanie instrumentu na identyfikator wewnętrzny, odrzucenie sygnałów niejednoznacznych.
2. **Czas odbioru z naszego zegara.** Nigdy czas deklarowany przez źródło. To blokuje sygnały dopisywane po fakcie.
3. **Odcisk treści.** Hash każdej wiadomości wykrywa edycje i usunięcia. Źródło, które kasuje przegrane wpisy, traci status.
4. **Wirtualne wykonanie.** Cena z chwili odbioru plus realne opóźnienie, prowizja, spread, poślizg i finansowanie.
5. **Karta wyników źródła.** Liczba sygnałów, trafność, średni wynik w R, wartość oczekiwana z 95% przedziałem ufności, profit factor, obsunięcie, opóźnienie, korelacja z innymi źródłami, zanik skuteczności w czasie.
6. **Status.** Kwarantanna, obserwowane, zatwierdzone, zawieszone. Awans wymaga co najmniej 100 sygnałów i dodatniej dolnej granicy przedziału ufności po kosztach. Zawieszenie jest automatyczne, gdy wynik z ostatnich 50 sygnałów spada poniżej progu.
7. **Waga, nie rozkaz.** Zatwierdzone źródło wchodzi do strategii jako cecha z wagą zależną od wiarygodności. O wejściu decyduje meta-model i silnik ryzyka.

**Bezpieczeństwo sygnałów.** Treść z Telegrama, newsów i webhooków jest niezaufana. Model językowy może ją klasyfikować, ale nie ma narzędzia, które składa zlecenie (tak jak w ADR-0007 AUREX). Webhook bez poprawnego sekretu jest odrzucany i logowany jako zdarzenie SECURITY.

## Strategie i modele predykcyjne

**Modele ML nie zgadują kierunku rynku w pojedynkę: filtrują, ważą i wymiarują transakcje proponowane przez strategie z ekonomicznym uzasadnieniem.** Zmienność i reżim rynku dają się przewidywać lepiej niż kierunek ceny, więc tam modele dają najwięcej. Strategie bazowe są jednocześnie poprzeczką, którą każdy model musi przeskoczyć.

**Strategie bazowe.**

| Rodzina | Logika | Kiedy działa | Główne ryzyko |
| --- | --- | --- | --- |
| Podążanie za trendem | Pozycja w kierunku trendu z kilku horyzontów, wielkość skalowana zmiennością | Długie, wyraźne ruchy | Seria małych strat w konsolidacji |
| Powrót do średniej | Gra przeciw krótkim wychyleniom, tylko w reżimie bocznym | Rynek w zakresie | Duża strata, gdy zakres pęka |
| Wybicie z konsolidacji | Wejście przy wzroście zmienności po okresie spokoju | Początki trendów | Fałszywe wybicia |
| Carry na finansowaniu (krypto) | Pozycja neutralna: spot długo, perpetual krótko, zysk z opłat finansowania | Dodatnie finansowanie | Ryzyko giełdy jako kontrahenta, zmiana znaku opłat |
| Zatwierdzone sygnały | Wejścia ze źródeł o statusie „zatwierdzone”, filtrowane meta-modelem | Gdy źródło ma przewagę | Zanik przewagi źródła |

**Modele w wersji 1.**

1. **Klasyfikator reżimu** (trend, zakres, stres) włącza i wyłącza strategie. LightGBM lub model ukrytych stanów Markowa na cechach zmienności i trendu.
2. **Prognoza zmienności** (HAR-RV, GARCH lub LightGBM) ustala wielkość pozycji i odległość stop-lossa.
3. **Meta-labeling** szacuje prawdopodobieństwo sukcesu każdej proponowanej transakcji. Decyduje: wejść czy pominąć, i jak dużą pozycją. Etykiety powstają metodą potrójnej bariery: cel zysku, stop-loss, limit czasu.
4. **Fuzja sygnałów** łączy dane rynkowe, analizy AUREX i karty wyników źródeł w jeden skalibrowany wynik na instrument.
5. **Modele językowe** zamieniają newsy i komunikaty w cechy: typ zdarzenia, kierunek, pewność, dowód. Nigdy nie podejmują decyzji handlowej.

**Cechy.** Ceny i wolumen (zwroty, zmienność, momentum na wielu horyzontach); mikrostruktura (spread, nierównowaga arkusza) tylko dla krótkich horyzontów; dane międzyrynkowe (dolar, stopy, indeksy); dane derywatów krypto; analizy AUREX (sentyment z dowodami, reżim makro, ekspozycje z Market Impact Graph, fundamenty); kalendarz publikacji; karty wyników źródeł. Każda cecha jest point-in-time, czyli zna jedynie wartości dostępne w chwili decyzji (zasada z punktu 4.5 definicji AUREX).

**Reguła decyzji.** Transakcja zachodzi, gdy p × średni zysk − (1 − p) × średnia strata − koszty > próg, gdzie p to skalibrowane prawdopodobieństwo z meta-modelu. Wielkość pozycji wynika z celu zmienności i pewności modelu, a potem przycina ją `risk`.

**Poza wersją 1.** Uczenie ze wzmocnieniem, bo wymaga ogromnej liczby prób i łatwo się przeucza. Głębokie sieci na surowych cenach, bo danych jest za mało na rzetelną walidację. Automatyczne strojenie po każdej stracie, bo to dopasowanie do szumu.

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

## Backtesting, walidacja i trening botów

**Bot awansuje tylko przez bramki, a każda bramka ocenia wynik na danych, których model wcześniej nie widział.** Najczęstszą przyczyną porażek botów jest przeuczenie: im więcej strojenia na historii, tym lepszy backtest i gorszy wynik na żywo.

```mermaid
stateDiagram-v2
    state "Szkic" as Draft
    state "Backtest" as Backtest
    state "Paper" as Paper
    state "Pilot" as Pilot
    state "Live" as Live
    state "Wstrzymany" as Paused
    state "Wycofany" as Retired
    [*] --> Draft
    Draft --> Backtest: B1
    Backtest --> Paper: B2
    Paper --> Pilot: B3
    Pilot --> Live: B4
    Live --> Live: skalowanie co 4 tygodnie
    Pilot --> Paused: limit lub dryf
    Live --> Paused: limit lub dryf
    Paused --> Paper: powrót, znów B3
    Paused --> Retired: druga degradacja w 90 dni
    Retired --> [*]
```

Przejścia B1–B4 to awanse. Przejście do stanu „Wstrzymany” to degradacja, po której bot wraca do paper tradingu.

**Zasady backtestu.**

- Ten sam kod strategii co na żywo, w silniku zdarzeniowym.
- Dane point-in-time, z instrumentami wycofanymi z obrotu.
- Pełne koszty: prowizje maker i taker z cennika giełdy, spread, poślizg zależny od wielkości zlecenia i płynności, finansowanie kontraktów perpetual, opóźnienie.
- Backtest bez założeń o kosztach i opóźnieniu się nie uruchomi, a raport zawsze podaje liczbę przetestowanych wariantów (zasady AUREX Quant).

**Walidacja modeli.**

- Podział danych: trening, walidacja i zamrożony okres testowy z ostatnich 6–12 miesięcy, otwierany jeden raz.
- Walk-forward: trening na oknie, test na następnym, przesunięcie, powtórzenie.
- Purged k-fold z embargo: usunięcie obserwacji, których etykiety nachodzą w czasie na zbiór testowy.
- Korekta na wielokrotne testowanie: Deflated Sharpe Ratio i prawdopodobieństwo przeuczenia backtestu (PBO, metoda CSCV).
- Odporność: płaskowyż parametrów zamiast pojedynczego szczytu, Monte Carlo kolejności transakcji, różne reżimy rynku i instrumenty.

**Trening i retrening.**

- Retrening co miesiąc w trybie walk-forward oraz po wykryciu dryfu, np. gdy PSI cechy przekracza 0,2 albo wynik wychodzi poza pasmo ufności.
- Champion/challenger: nowy model działa w cieniu obok obecnego i zastępuje go dopiero po wygranej poza próbą i w paper tradingu.
- Automatyczny awans tylko do paper. Awans na żywo zawsze zatwierdzasz Ty.
- Rejestr modeli (MLflow) zapisuje wersję danych, kod, parametry, metryki i liczbę prób, więc każdy wynik da się odtworzyć.
- Pojedyncza strata nie uruchamia retreningu, bo straty są normalną częścią rozkładu wyników.

**Bramki cyklu życia bota.** Progi są propozycją do polityki walidacji.

| Bramka | Przejście | Kryteria |
| --- | --- | --- |
| B1 | Szkic → Backtest | Hipoteza i uzasadnienie ekonomiczne spisane przed testem; koszty i opóźnienie skonfigurowane |
| B2 | Backtest → Paper | Deflated Sharpe z prawdopodobieństwem ≥ 95%; PBO < 0,25; ≥ 200 transakcji; wynik dodatni na zamrożonym okresie |
| B3 | Paper → Pilot | ≥ 4 tygodnie i ≥ 50 transakcji; wynik w paśmie oczekiwań z backtestu; zero nierozwiązanych rozbieżności |
| B4 | Pilot → Live | ≥ 4 tygodnie na minimalnym kapitale; wynik netto dodatni; poślizg nie gorszy niż w modelu; Twoja decyzja w konsoli |
| Skalowanie | Live → więcej kapitału | Najwyżej dwukrotnie co 4 tygodnie, gdy wynik mieści się w paśmie |
| Degradacja | Dowolny etap → Wstrzymany | Limit obsunięcia, dryf lub wynik poza pasmem; powrót przez B3; druga degradacja w ciągu 90 dni oznacza wycofanie |

## Bezpieczeństwo, infrastruktura i operacje

**Klucze do giełd są najcenniejszym zasobem systemu, więc mają minimalne uprawnienia, osobną strefę i tylko dwóch użytkowników: awaryjny watchdog z własnym kluczem oraz moduł `execution`.** Reszta tej sekcji to model zagrożeń, infrastruktura startowa i procedury awaryjne.

**Klucze i konta.**

- Klucz API tylko do handlu: bez wypłat i przelewów, z listą dozwolonych adresów IP serwera.
- Osobne subkonto na bota lub grupę botów, z ograniczonym kapitałem.
- Klucze wpisujesz Ty, w konsoli, prosto do sejfu (HashiCorp Vault lub menedżer sekretów chmury). Nigdy do repozytorium, czatu, logów ani zmiennych CI.
- Rotacja co 90 dni i natychmiast po incydencie. `watchdog` dostaje osobny klucz, a jego kod umie tylko anulować i zamykać.

**Strefy sieciowe.**

| Strefa | Zawartość | Zasady dostępu |
| --- | --- | --- |
| Internet | Konsola, API, widżet w AUREX | OIDC i role; akcje zwiększające ryzyko z ponownym uwierzytelnieniem |
| Aplikacja | `api`, `signal-hub`, `quant-lab`, `analysis` | Brak dostępu do kluczy giełdowych |
| Wykonanie | `strategy-runtime`, `risk`, `execution` | Brak ruchu przychodzącego z internetu; wyjście tylko do giełd z listy |
| Nadzór | `watchdog` na osobnym serwerze u innego dostawcy | Własny kanał alertów i własny klucz |
| Dane | PostgreSQL z TimescaleDB, Valkey, pliki Parquet, sejf | Tylko sieć wewnętrzna; szyfrowanie |

**Zagrożenia specyficzne dla botów.** Uzupełniają model zagrożeń AUREX (T-01 do T-16).

| ID | Zagrożenie | Kontrola |
| --- | --- | --- |
| TB-01 | Kradzież klucza API | Brak wypłat, lista IP, sejf, rotacja, alert na zlecenia spoza systemu |
| TB-02 | Podrobiony sygnał z webhooka lub Telegrama | Sekret i lista IP, walidacja schematu, kwarantanna źródeł, limity `risk` |
| TB-03 | Prompt injection w newsach | Model językowy bez narzędzi do zleceń; tylko cechy |
| TB-04 | Bot w pętli składający zlecenia | Limit częstotliwości, wyłączniki, `watchdog` |
| TB-05 | Rozjazd stanu z giełdą | Rekonsyliacja, pauza konta |
| TB-06 | Złośliwa zależność w łańcuchu dostaw | Przypięte wersje, audyt zależności, weryfikacja podpisów wydań |
| TB-07 | Przejęcie konta w konsoli | WebAuthn, ponowne uwierzytelnienie, 24-godzinna karencja na wzrost ryzyka, alert o logowaniu |
| TB-08 | Awaria giełdy lub jej API | Stop-lossy po stronie giełdy, automatyczne anulowanie po rozłączeniu, runbook |

**Infrastruktura na start.**

- Docker Compose na dedykowanym serwerze w UE; `watchdog` na drugim serwerze u innego dostawcy.
- Synchronizacja czasu (chrony), bo giełdy odrzucają żądania z przesuniętym znacznikiem czasu.
- Kopia bazy co 24 godziny plus ciągły zapis WAL; test odtworzenia w każdym cyklu wydań.
- Wdrożenie tylko przy zamkniętych pozycjach albo z aktywnymi stop-lossami po stronie giełdy. Po wdrożeniu rekonsyliacja, potem wznowienie botów.

**Monitoring.** Grafana pokazuje wynik, ekspozycję, wykorzystanie limitów, poślizg, opóźnienia i błędy API. Alerty idą na Telegram i telefon. Logi mają schemat repozytorium: timestamp, module, event, severity, details; poziomy INFO, WARN, ERROR, SECURITY.

**Runbooki** w `docs/runbooks/`: awaria giełdy, nieświeże dane, bot w pętli, rozbieżność rekonsyliacji, wyciek klucza, przekroczenie obsunięcia, wdrożenie przy otwartych pozycjach. Każdy ma wyzwalacz, pierwsze 5 minut, decyzję, powrót do pracy i wpis do dziennika.

**Testy i CI.** Progi jak w AUREX: pokrycie 80% ogółem i 90% dla modułów krytycznych (`risk`, `execution`, `ledger`, `core`, `validation`, `security`). Do tego testy kontraktowe adapterów na nagranych odpowiedziach, testy własności dla `risk` (żadna sekwencja intencji nie przekracza limitów) i ćwiczenie kill switcha przed każdym wydaniem na żywo.

## Regulacje i compliance w Polsce i UE

**Boty handlujące wyłącznie Twoim kapitałem co do zasady nie wymagają licencji; boty, sygnały lub copy trading dla innych osób zwykle jej wymagają.** To wstępna ocena do potwierdzenia przez prawnika i doradcę podatkowego. Ten dokument nie jest poradą prawną ani inwestycyjną.

| Scenariusz | Ocena wstępna | Co zrobić |
| --- | --- | --- |
| Boty na Twoim kapitale, jako osoba lub firma | Zwykle bez licencji, jeśli nie ma bezpośredniego dostępu do giełdy, HFT ani usług dla innych | Potwierdzić z prawnikiem, zwłaszcza przy handlu przez spółkę |
| Copy trading, sygnały lub boty na kontach użytkowników onenexora | Działalność regulowana. ESMA wskazuje, że copy trading kwalifikuje się jako doradztwo albo zarządzanie portfelem, a dla kryptoaktywów stosuje te same wytyczne w MiCA ([ESMA Q&A, 7.04.2025](https://www.esma.europa.eu/node/217075)) | Licencja albo partner z licencją, przed startem |
| Oprogramowanie, które użytkownik sam konfiguruje na własnym koncie | Strefa szara: zależy, czy narzędzie daje spersonalizowane rekomendacje | Opinia prawna przed sprzedażą |

**Kryptoaktywa w Polsce.** Od 1 lipca 2026 świadczenie usług w zakresie kryptoaktywów w UE wymaga zezwolenia CASP, niezależnie od tego, czy państwo wdrożyło MiCA. Polska nie ma ustawy wdrażającej: prezydent zawetował trzy kolejne ustawy, ostatnią 11 czerwca 2026, a Sejm nie odrzucił weta 4 września 2026. Według KNF postępowanie licencyjne w Polsce ruszy dopiero po ustawowym wyznaczeniu organu, więc zezwolenie trzeba by uzyskać w innym państwie UE ([comparic.pl, 29.09.2026](https://comparic.pl/kryptoaktywa-bez-ustawy-luka-regulacyjna-nie-oznacza-bezkarnosci/)). Stan trzeba sprawdzić ponownie przed startem jakiejkolwiek usługi. Dla Twojego własnego handlu wynika z tego jedno: wybieraj giełdy z zezwoleniem CASP.

**Nadużycia na rynku.** Rozporządzenie MAR, a dla kryptoaktywów MiCA, zakazują manipulacji. Silnik ryzyka blokuje handel botów między sobą (self-trade prevention), anulowanie zleceń w nienaturalnym tempie i udział w wolumenie instrumentów o bardzo niskiej płynności powyżej progu. Sygnały promujące małe tokeny dostają flagę pump & dump.

**Licencje danych.** Dane z AUREX używane w automatycznym handlu wymagają wpisu w rejestrze licencji AUREX (ADR-0010), bo dostawcy odróżniają wyświetlanie danych od ich użycia przez algorytmy. Dla akcji i futures trzeba sprawdzić warunki subskrypcji danych u brokera w zakresie użycia algorytmicznego (non-display).

**Podatki.** `ledger` prowadzi pełny dziennik transakcji z eksportem do rozliczenia, np. PIT-38 dla osoby fizycznej. Zasady opodatkowania potwierdza doradca podatkowy.

**Regulaminy.** Giełdy (limity API, zakazane praktyki), Telegram, dostawcy sygnałów (zgoda na użycie automatyczne) i TradingView. Przy usłudze dla użytkowników dochodzą RODO i obowiązki przejrzystości z AI Act, opisane już w punkcie 7.5 definicji AUREX.

## Plan działania krok po kroku

**Pierwsze realne zlecenia (pilot techniczny na minimalnych pozycjach) po ok. 8–12 tygodniach; zewnętrzne sygnały i modele ML dochodzą po pilocie i przechodzą te same bramki.** Pierwszy bot z ML na żywo realnie po 5–7 miesiącach. Szacunki zakładają jedną osobę z AI i są do ponownej oceny po fazie F2, tak jak w planie AUREX.

```mermaid
flowchart TB
    F0["F0 · Decyzje i fundamenty · 1–2 tyg."] -->|"G0: ADR-y zaakceptowane, polityka ryzyka podpisana"| F1["F1 · Dane i laboratorium · 2–3 tyg."]
    F1 -->|"G1: co najmniej 2 lata czystej historii, model kosztów"| F2["F2 · Silnik, ryzyko i paper trading · 5–7 tyg."]
    F2 -->|"G2: testy risk, kill switch, 2 tygodnie paper"| F3["F3 · Pilot techniczny na żywo · co najmniej 4 tyg."]
    F3 -->|"G3: zero rozbieżności"| F6["F6 · Skalowanie · ciągle"]
    F2 -->|"równolegle z pilotem"| F4["F4 · Sygnały · 2–3 tyg."]
    F4 -->|"G4: karty wyników"| F5["F5 · Modele ML v1 · 3–5 tyg."]
    F5 -->|"G5: ML bije bazę (B2)"| ML["Boty z ML przez B3 i B4 · co najmniej 8 tyg."]
    ML --> F6
```

Ścieżka F0–F3 prowadzi do handlu na żywo. Sygnały i modele (F4, F5) startują równolegle z pilotem i dołączają do skalowania dopiero po bramkach B3 i B4.

**Kolejność względem AUREX.** Fazy F0–F3 nie zależą od AUREX, bo dane do handlu przychodzą z giełdy. Faza F4 potrzebuje API analiz AUREX, czyli jego etapu 2. Przy jednej osobie proponowana kolejność: AUREX etap 1, boty F0–F2, AUREX etap 2 w czasie pilotu F3, boty F4–F5, dalsze etapy AUREX równolegle z F6.

**Kroki budowy.** Każdy krok to jedna sesja pracy z jasnym wynikiem, realizowana po kolei.

1. **F0.** Odpowiedzi na otwarte pytania, wybór rynku i giełdy, akceptacja ADR-0013.
2. **F0.** Repozytorium `aurex-bots` w układzie standardów `COPILOT-PROMPTS` (z poprawkami z punktu 6.2 definicji AUREX) i CI z pełną sekwencją etapów.
3. **F0.** ADR-B01 do ADR-B07 oraz polityka ryzyka v1 w `docs/risk-policy.md`.
4. **F1.** `core`: modele domeny, kwoty dziesiętne, czas UTC, błędy, schematy Pydantic.
5. **F1.** `market-data`: strumień WebSocket i REST wybranej giełdy przez `integration`, zapis do TimescaleDB, kontrola świeżości i luk.
6. **F1.** Historia: co najmniej 2 lata danych w Parquet z DuckDB i raport jakości.
7. **F1.** Model kosztów: prowizje, spread, poślizg i finansowanie, skalibrowane do cennika giełdy.
8. **F2.** Integracja NautilusTrader i pierwszy backtest strategii bazowej na naszych danych.
9. **F2.** `risk`: kontrole przed zleceniem, wielkość pozycji, limity, wyłączniki i testy własności.
10. **F2.** `execution`: adapter paper, idempotencja, rekonsyliacja.
11. **F2.** `ledger`: dziennik zdarzeń, wynik, raport dzienny.
12. **F2.** `watchdog` i kill switch na osobnym serwerze oraz pierwsze ćwiczenie trzech poziomów.
13. **F2.** Monitoring i alerty: Grafana, Telegram, telefon.
14. **F2.** `api` i `console-web` w wersji MVP: boty, pozycje, wynik, limity, kill switch, kolejka zatwierdzeń L1.
15. **F2.** Paper trading 2–3 strategii bazowych przez co najmniej 2 tygodnie.
16. **F3.** Adapter live, sejf kluczy, subkonto i pilot techniczny na minimalnych pozycjach.
17. **F3.** Przegląd tygodniowy: live kontra paper kontra backtest; kalibracja kosztów.
18. **F4.** `signal-hub`: format sygnału, webhook TradingView, konektor API AUREX i wybrane źródła.
19. **F4.** Wirtualny handel na sygnałach i karty wyników źródeł.
20. **F5.** Cechy point-in-time i etykiety potrójnej bariery w `quant-lab`.
21. **F5.** Modele v1 (reżim, zmienność, meta-labeling) z walidacją walk-forward, purged k-fold i rejestrem MLflow.
22. **F5.** Champion/challenger i bramki awansu w konsoli.
23. **F6.** Alokator kapitału między botami (L3) i reguły skalowania.
24. **F6.** Automatyczny retrening według harmonogramu i dryfu, z awansem tylko do paper.
25. **F6.** Bramka prawna przed jakąkolwiek usługą dla użytkowników onenexora.

## Otwarte pytania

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

## Załączniki

### A. Mapa dokumentów repozytorium

Każda sekcja tego dokumentu staje się plikiem w repozytorium `aurex-bots`, zgodnie z wymaganiami `copilot-instructions.md` (punkt 6.1).

| Plik | Źródło w tym dokumencie |
| --- | --- |
| `README.md` | Podsumowanie; Cele, zakres i mierniki sukcesu |
| `docs/architecture.md` | Architektura systemu |
| `docs/system-overview.md` | Podsumowanie; przepływ jednego zlecenia |
| `docs/modules.md` | Tabela modułów |
| `docs/data-flow.md` | Przepływ zlecenia; weryfikacja sygnałów |
| `docs/signal-sources.md` | Sygnały |
| `docs/strategies-and-models.md` | Strategie i modele predykcyjne |
| `docs/risk-policy.md` | Zarządzanie ryzykiem i kill switch |
| `docs/validation-methodology.md` | Backtesting, walidacja i trening |
| `docs/security.md` | Bezpieczeństwo: strefy i zagrożenia TB-01 do TB-08 |
| `docs/runbooks/*.md` | Runbooki z sekcji o operacjach |
| `docs/compliance.md` | Regulacje i compliance |
| `docs/roadmap.md` | Plan działania |
| `docs/adr/ADR-B01` do `ADR-B11` | Załącznik B |
| `docs/adr/ADR-0013` w repozytorium AUREX | Decyzja ADR-0013 |

### B. ADR-y projektu

| ADR | Decyzja | Faza |
| --- | --- | --- |
| ADR-0013 (AUREX) | Boty jako osobny projekt; AUREX bez wykonywania zleceń | F0 |
| ADR-B01 | Granica projektu i kontrakt z API AUREX | F0 |
| ADR-B02 | Procesy, strefy sieciowe, `watchdog` na osobnym serwerze | F0 |
| ADR-B03 | Silnik NautilusTrader, wersja przypięta, testy kontraktowe adapterów | F0 |
| ADR-B04 | Magazyny i zdarzenia: PostgreSQL z TimescaleDB, Valkey Streams na start, Parquet z DuckDB | F0 |
| ADR-B05 | Pierwszy rynek i giełda | F0 |
| ADR-B06 | `risk` jako jedyna droga do zleceń | F0 |
| ADR-B07 | Klucze i sekrety: tylko handel, lista IP, subkonta, sejf | F0 |
| ADR-B08 | Metodyka walidacji i bramki cyklu życia | F2 |
| ADR-B09 | Rola AI: cechy i wyjaśnienia, nigdy zlecenia | F4 |
| ADR-B10 | Weryfikacja źródeł sygnałów i progi statusów | F4 |
| ADR-B11 | Usługa dla użytkowników onenexora: odłożona do opinii prawnej | F6 |

### C. Model danych

| Encja | Kluczowe pola |
| --- | --- |
| Instrument | Identyfikator wewnętrzny, giełda, symbol, typ (spot, perpetual), waluta, krok ceny i ilości, status |
| Konto i subkonto | Giełda, odnośnik do klucza w sejfie (nigdy sam klucz), przydzielony kapitał, limity |
| Bot | Strategia, wersja kodu, wersja modelu, tryb L0–L3, etap cyklu życia, budżet ryzyka |
| Sygnał | Źródło, czas odbioru, instrument, kierunek, wejście, stop, cele, horyzont, hash treści, status parsowania |
| Karta wyników źródła | Okno, liczba sygnałów, wartość oczekiwana z przedziałem ufności, obsunięcie, status |
| Intencja | Bot, instrument, pozycja docelowa, uzasadnienie, odnośniki do cech i sygnałów |
| Decyzja ryzyka | Intencja, wynik (akceptacja, przycięcie, odrzucenie), sprawdzone limity, powód |
| Zlecenie | Identyfikator klienta, typ, cena, ilość, stop-loss, status, znaczniki czasu |
| Transakcja | Zlecenie, cena, ilość, prowizja, czas giełdy, czas odbioru |
| Pozycja | Konto, instrument, ilość, średnia cena, wynik niezrealizowany |
| Migawka wyniku | Bot, konto, czas, kapitał, wynik zrealizowany i niezrealizowany |
| Zdarzenie kill switch | Poziom, wyzwalacz, inicjator, czas, stan przed i po |
| Wersja modelu i eksperyment | Wersja danych, kod, parametry, metryki, liczba prób, etap |
| Zdarzenie audytu | Aktor, akcja, obiekt, czas, wynik |

### D. Sygnał we wspólnym formacie

Wartości są przykładowe. Pole `source_claimed_at` jest zapisywane, ale do oceny źródła liczy się tylko `received_at`.

```json
{
  "signal_id": "sig-2026-12-21-000123",
  "source_id": "tradingview-trend-btc",
  "received_at": "2026-12-21T09:15:02.481Z",
  "source_claimed_at": "2026-12-21T09:15:00Z",
  "instrument_id": "BTCUSDT-PERP.BINANCE",
  "direction": "long",
  "entry": {"type": "limit", "price": "100000.0"},
  "stop_loss": "98000.0",
  "targets": ["104000.0"],
  "horizon": "PT48H",
  "confidence": null,
  "content_hash": "sha256:9f2c...",
  "parse_status": "valid"
}
```

### E. Konfiguracja bota

```yaml
bot_id: trend-btc-01
strategy: time_series_momentum
strategy_version: 0.3.1
mode: L1            # L0 alert, L1 zatwierdzanie, L2 automat
lifecycle: paper    # draft, backtest, paper, pilot, live, paused, retired
venue: BINANCE
account: sub-trend-01
instruments: [BTCUSDT-PERP]
risk:
  risk_per_trade_pct: 0.25
  daily_loss_limit_pct: 2.0
  max_drawdown_pct: 10.0
  max_effective_leverage: 2.0
  max_orders_per_minute: 10
signals:
  sources: [aurex-macro-regime, tradingview-trend-btc]
  min_source_status: approved
models:
  regime: regime-v1@champion
  meta_label: meta-trend-btc-v1@champion
```

### F. Checklista przed pierwszym zleceniem na żywo

- [ ] Klucz API bez wypłat i przelewów, z listą IP, zapisany w sejfie
- [ ] Subkonto z kapitałem pilota
- [ ] Limity z polityki ryzyka wczytane i przetestowane
- [ ] Ćwiczenie kill switcha na trzech poziomach zaliczone w paper
- [ ] Stop-loss po stronie giełdy stawiany przy każdym wejściu
- [ ] Rekonsyliacja bez rozbieżności przez cały okres paper
- [ ] Alerty dochodzą na telefon (test)
- [ ] `watchdog` na osobnym serwerze; test utraty pulsu zaliczony
- [ ] Kopia zapasowa i test odtworzenia zaliczone
- [ ] Runbooki przeczytane; kontakt do wsparcia giełdy pod ręką
- [ ] Twoja decyzja o starcie zapisana w dzienniku audytu

## Źródła

- [ESMA: ESMA agrees to prohibit binary options and restrict CFDs to protect retail investors](https://www.esma.europa.eu/node/84933), 27.03.2018
- [ESMA: Q&A o usługach copy trading w MiCA](https://www.esma.europa.eu/node/217075), 7.04.2025
- [comparic.pl: Kryptoaktywa bez ustawy. Luka regulacyjna nie oznacza bezkarności](https://comparic.pl/kryptoaktywa-bez-ustawy-luka-regulacyjna-nie-oznacza-bezkarnosci/), 29.09.2026
- [XTB Help Center: Does XTB offer investment automation tools?](https://www.xtb.com/cy/help-center/our-platforms-6-3/does-xtb-offer-investment-automation-tools-3), aktualizacja 17.04.2026
- [NautilusTrader na PyPI](https://pypi.org/project/nautilus_trader/)
- [NautilusTrader RELEASES.md](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md)
- Definicja AUREX: projekt „IT Projects”, plik `claude/aurex-project-definition.md`, wersja 0.1 z 10.11.2026
- Standardy repozytorium: [xsmartbartx/COPILOT-PROMPTS](https://github.com/xsmartbartx/COPILOT-PROMPTS)
- Literatura metodyczna: M. López de Prado, „Advances in Financial Machine Learning” (2018); D. Bailey, M. López de Prado, „The Deflated Sharpe Ratio” (2014); D. Bailey, J. Borwein, M. López de Prado, Q. Zhu, „The Probability of Backtest Overfitting” (2017)
