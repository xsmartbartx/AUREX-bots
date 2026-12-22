# Badanie na koszyku par Krakena (grudzień 2026)

> **Zapisane 22.12.2026 przed pierwszym uruchomieniem któregokolwiek z tych backtestów**
> (bramka B1 z [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów i
> kryteriów nie zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja
> strategii i kolejne próby doliczane do Deflated Sharpe Ratio.

Pierwsza strategia ([`time_series_momentum`](time-series-momentum.md)) działała na jednej monecie
naraz i zebrała 22 transakcje w dziewięć lat. Z tylu transakcji nie da się odróżnić przewagi od
szczęścia. Tu trzy strategie działają na koszyku najpłynniejszych monet, jako jeden bot z jednym
kapitałem i wspólnymi limitami ryzyka.

| Strategia | Rodzina | Karta |
| --- | --- | --- |
| `donchian_trend` 0.1.0 | podążanie za trendem | [`donchian-trend.md`](donchian-trend.md) |
| `squeeze_breakout` 0.1.0 | wybicie z konsolidacji | [`squeeze-breakout.md`](squeeze-breakout.md) |
| `range_reversion` 0.1.0 | powrót do średniej w reżimie bocznym | [`range-reversion.md`](range-reversion.md) |

Carry na finansowaniu, czwarta rodzina z [dokumentu strategii](../strategies-and-models.md),
wymaga kontraktów perpetual, a te wchodzą dopiero po pilocie na spot
([ADR-B05](../adr/ADR-B05-pierwszy-rynek-i-gielda.md)).

## Koszyk

- Pary do dolara z archiwum OHLCVT Krakena, **także te wycofane z obrotu** przed końcem okresu.
  Bez nich wynik byłby zawyżony, bo widzielibyśmy tylko monety, które przetrwały.
- Skład ustalany pierwszego dnia miesiąca z danych sprzed tego dnia: najwyżej 20 par o najwyższym
  średnim dziennym obrocie z ostatnich 90 dni, nie niższym niż 1 mln USD, z obrotem w co najmniej
  80 z tych 90 dni.
- Bez walut, stablecoinów, złota i monet opakowanych. Lista jest w
  [`config/research/basket-2026-12.yaml`](../../config/research/basket-2026-12.yaml).
- Gdy para wypada z koszyka, bot nie otwiera na niej nowych pozycji, a otwartą prowadzi do
  zwykłego wyjścia.
- Gdy pary przestaje przybywać świec (3 dni bez transakcji), pozycja jest liczona jako sprzedana
  po ostatniej cenie minus 10%.

Skład koszyka ustaliłem na podstawie samych obrotów i obecnych spreadów. Zwrotów tych par przed
zapisaniem kart nie oglądałem.

## Wykonanie i koszty

- Decyzja raz na dobę, po zamknięciu świecy dziennej o 00:00 UTC. Rynek spot, więc tylko pozycja
  długa albo gotówka.
- Kupno po cenie otwarcia następnej godziny, z limitem 0,5% powyżej ceny decyzji. Gdy rynek
  otworzy się wyżej, zlecenie czeka na powrót ceny do limitu, najdłużej do następnej decyzji.
- Sprzedaż na sygnał po cenie otwarcia następnej godziny, bez względu na lukę.
- Stop-loss sprawdzany na świecach 1 h: wykonanie po cenie aktywacji albo po otwarciu świecy, jeśli
  jest niższe, i dodatkowo 0,5% gorzej.
- Opłata taker 0,80% od każdego wykonania (najniższy próg cennika). Do tego spread i poślizg: na
  BTC i ETH jak dotąd, na pozostałych parach 10 + 10 punktów bazowych i wpływ zależny od obrotu.
  Dzisiejsza połowa spreadu dla większości par z koszyka to 1–6 punktów. Wejście i wyjście z
  mniejszej monety kosztuje więc co najmniej 2% wartości pozycji.

## Ryzyko

Obowiązuje [polityka ryzyka v1](../risk-policy.md) bez zmian:

- 0,25% kapitału na transakcję, kapitał 10 000 USD na cały koszyk (założenie).
- Cały koszyk to jedna grupa skorelowana, więc suma pozycji przy wejściu nie przekracza 25%
  kapitału. Gdy jednego dnia sygnałów jest więcej niż miejsca, pierwszeństwo ma większy obrót.
- **Nowe: przycinanie w trakcie trzymania.** Limit ekspozycji działał dotąd tylko przy wejściu i
  rosnąca pozycja mogła go przekroczyć bez kontroli (wniosek 4 z pierwszej karty). Gdy suma
  pozycji przekroczy 30% kapitału (1,2 × limit), przy najbliższej decyzji każda jest zmniejszana
  proporcjonalnie, do łącznych 25%.
- Limity strat i obsunięcia sprawdzane co godzinę. Bota zatrzymanego limitem obsunięcia nikt w
  symulacji nie wznawia.

## Okresy

- **Badawczy: 1.01.2017–20.12.2025**, jak w pierwszym badaniu. Na początku 2017 r. warunku obrotu
  nie spełnia żadna para, a do końca 2020 r. spełnia go najwyżej kilkanaście, więc wczesne lata
  ważą mniej.
- **Zamrożony: 21.12.2025–20.12.2026.** Backtest go nie czyta. Otwieramy go raz i tylko dla
  strategii, która spełni wszystkie kryteria poniżej. Od 1.10.2026 przebieg dnia odtworzą tam świece
  4 h, bo archiwum z 1 h kończy się we wrześniu.

## Kryteria

Ocenie podlega wariant bazowy każdej strategii, liczony na dziennych zwrotach całego koszyka.

| Kryterium | Próg | Skąd |
| --- | --- | --- |
| Deflated Sharpe Ratio | ≥ 0,95 | B2 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów strategii | < 0,25 | B2 |
| Liczba transakcji | ≥ 200 | B2 |
| Średni wynik transakcji w R po kosztach | dolna granica 95% przedziału ufności > 0 | mierniki sukcesu |
| Zysk netto w drugiej połowie okresu (od 1.07.2021) | > 0 | nowe, ostrzejsze |

Potem, do pełnej bramki B2: dodatni wynik netto na okresie zamrożonym.

Dwie zmiany względem pierwszego badania, obie zaostrzają ocenę:

- **Do Deflated Sharpe Ratio wchodzi 36 prób**: 27 wariantów z tego badania i 9 z pierwszego. Trzy
  strategie sprawdzane naraz to trzy szanse na przypadkowy sukces.
- **Przedział ufności dla R losuje całe miesiące, a nie pojedyncze transakcje.** Monety rosną i
  spadają razem, więc dziesięć transakcji z jednego miesiąca to nie dziesięć niezależnych
  obserwacji.

**Zastrzeżenie do PBO, zapisane z góry.** Gdy wszystkie warianty są podobnie dobre, o tym, który
wygra, decyduje przypadek i PBO zbliża się do 0,5, choć taka strategia jest odporna. Progu z tego
powodu nie zmieniamy. Jeśli zdarzy się, że to jedyne niespełnione kryterium, raport to opisze, a
decyzja należy do właściciela.

## Doprecyzowania

Dopisane 22.12.2026 przy budowie symulatora, **przed pierwszym uruchomieniem badania**:

1. Gdy w ostatniej godzinie przed decyzją nie było żadnej transakcji, `risk` uznaje cenę za
   nieświeżą i odrzuca zlecenie, tak samo jak w pierwszym badaniu. Strategia ponawia je następnego
   dnia, jeśli jej warunek nadal zachodzi.
2. 1 R to kwota ryzykowana w chwili decyzji, liczona od ceny granicznej. Gdyby liczyć ją od ceny
   wykonania, kupno po luce poniżej stop-lossa dawałoby fałszywy wynik w R.
3. Po awarii z 11–13.01.2018 pierwsze transakcje na Krakenie zawarto po 0,01 USD na XMR i po
   10 USD na ZEC. To prawdziwe transakcje, więc zostają w danych, a stop-loss trafiony w tej
   godzinie sprzedaje po takiej cenie. Jeśli zaważy to na wyniku, raport to pokaże.

## Co wiem przed uruchomieniem

- Wynik pierwszego badania na BTC i ETH: trend na tych samych latach zarabiał, ale dzięki kilku
  transakcjom.
- Ogólny przebieg rynku: hossy 2017, 2020–2021 i 2023–2024, bessy 2018 i 2022.
- Praca, na której opiera się strategia trendu, obejmuje te same lata. Okres badawczy nie jest więc
  dla niej naprawdę niewidziany, a uczciwym sprawdzianem jest dopiero okres zamrożony.

Punktem odniesienia jest trzymanie BTC oraz trzymanie całego koszyka w równych częściach, z
wymianą składu raz w miesiącu i tymi samymi kosztami.
