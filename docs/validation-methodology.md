# Backtesting, walidacja i trening botów

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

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

**Wyjątek od B2: próba techniczna.** Bot ze strategią, która nie przeszła B2, może ruszyć na koncie
paper tylko po to, żeby sprawdzić program. Wymaga pola `technical_trial` z datą i powodem w pliku
bota, a kod przyjmuje je wyłącznie dla konta `paper`. Wynik takiej próby nie liczy się do B3 i nie
otwiera drogi do prawdziwych pieniędzy. Jedyny wyjątek: `stocks-paper-01`, 24.12.2026.

## Mierniki sukcesu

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
