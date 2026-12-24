# Przegląd systemu

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

## Podsumowanie

**Boty budujemy jako osobny projekt na onenexora.com (roboczo „AUREX Bots”), który korzysta z terminala AUREX przez jego API.** Terminal pozostaje warstwą analityczną, tak jak przewiduje jego definicja (ADR-0012: bez wykonywania zleceń). Pełne uzasadnienie zawiera decyzja ADR-0013 poniżej.

- **Co robią boty.** Łączą trzy źródła przewagi: analizy AUREX (AI, makro, fundamenty, Market Impact Graph), zweryfikowane sygnały zewnętrzne i własne strategie ilościowe z modelami ML. Każde zlecenie przechodzi przez niezależny silnik ryzyka.
- **Sygnały są sprawdzane, nie zakładane.** Każde źródło najpierw handluje „na sucho” i buduje własną, mierzalną historię wyników. Na prawdziwe zlecenia wpływa dopiero po przejściu progów statystycznych.
- **Trening bez oszukiwania się.** Walidacja walk-forward, zliczanie wszystkich prób i model champion/challenger. Nowa wersja bota trafia na rynek tylko przez bramki: backtest, paper trading, pilot z minimalnym kapitałem, skalowanie.
- **Ochrona kapitału przed zyskiem.** Limity dzienne, limity obsunięcia, stop-lossy po stronie giełdy i trzystopniowy kill switch działają niezależnie od strategii.
- **Start wąsko.** Jeden rynek, jedno miejsce wykonania, 2–3 strategie bazowe, wyłącznie Twój kapitał. Pierwsze realne zlecenia (pilot techniczny) po ok. 8–12 tygodniach pracy jednej osoby z AI; szacunek do weryfikacji po fazie F2.
- **Usługa dla użytkowników onenexora później i warunkowo.** Copy trading, sygnały lub boty na kontach klientów to działalność regulowana. Wymaga analizy prawnej i licencji przed startem.
- **Uczciwie o zyskach.** Żadna architektura nie gwarantuje zarobku. Ten system ma znaleźć i potwierdzić przewagę, ograniczać straty, gdy jej brak, i skalować tylko to, co działa na żywo.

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
| Deflated Sharpe Ratio | Sharpe skorygowany o liczbę przetestowanych wariantów i grube ogony | DSR ≥ 0,95 poza próbą uczącą, czyli prawdopodobieństwo, że prawdziwy Sharpe przekracza próg skorygowany o liczbę prób (jak w bramce B2) |
| Wartość oczekiwana transakcji | Średni wynik w R (wielokrotności ryzyka na transakcję) | Dolna granica 95% przedziału ufności > 0 |
| Maksymalne obsunięcie | Spadek kapitału bota od szczytu | Poniżej limitu z polityki ryzyka |
| Poślizg na żywo | Różnica ceny wykonania i ceny z modelu, w punktach bazowych | Nie gorszy niż założony w backteście |
| Rekonsyliacja | Rozbieżności pozycji między systemem a giełdą | Zero nierozwiązanych dłużej niż 60 s |
| Dostępność silnika | Czas pracy w miesiącu | ≥ 99,5% |

## Przepływ jednego zlecenia

1. `market-data` publikuje nową świecę lub zmianę arkusza. `signal-hub` publikuje zatwierdzony sygnał.
2. `strategy-runtime` łączy dane, sygnały i predykcje z `analysis` w intencję: instrument, docelowa pozycja, uzasadnienie.
3. `risk` liczy wielkość pozycji i sprawdza wszystkie limity. Odrzucenie trafia do `ledger` z powodem.
4. Zaakceptowana intencja staje się zleceniem z ceną graniczną i stop-lossem.
5. W trybie L1 zlecenie czeka na Twoje zatwierdzenie w konsoli. Tuż przed wysłaniem `risk` ocenia intencję ponownie na bieżącym stanie konta i limitach. Jeśli ponowna ocena odrzuci intencję, zatwierdzone wcześniej zlecenie nie jest wysyłane, a odrzucenie trafia do `ledger` z powodem. Jeśli zmieni się ilość lub cena, zmienione zlecenie wymaga ponownego zatwierdzenia.
6. `execution` wysyła zlecenie z unikalnym identyfikatorem klienta i od razu stawia stop-loss po stronie giełdy.
7. Potwierdzenia i transakcje zasilają `ledger`. Rekonsyliacja co 15–30 s porównuje stan z giełdą.
8. `watchdog` niezależnie pilnuje pulsu, wyniku i ekspozycji. Może zatrzymać system i zamknąć pozycje.
