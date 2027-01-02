# Strategie i modele predykcyjne

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

**Modele ML nie zgadują kierunku rynku w pojedynkę: filtrują, ważą i wymiarują transakcje proponowane przez strategie z ekonomicznym uzasadnieniem.** Zmienność i reżim rynku dają się przewidywać lepiej niż kierunek ceny, więc tam modele dają najwięcej. Strategie bazowe są jednocześnie poprzeczką, którą każdy model musi przeskoczyć.

**Strategie bazowe.**

| Rodzina | Logika | Kiedy działa | Główne ryzyko |
| --- | --- | --- | --- |
| Podążanie za trendem | Pozycja w kierunku trendu z kilku horyzontów, wielkość skalowana zmiennością | Długie, wyraźne ruchy | Seria małych strat w konsolidacji; wyniki: [spot](strategies/basket-study-2026-12.md#wynik-badania-22122026), [perpetuale](strategies/perpetual-study-2026-12.md#wynik-badania-22122026) |
| Powrót do średniej | Gra przeciw krótkim wychyleniom, tylko w reżimie bocznym | Rynek w zakresie | Duża strata, gdy zakres pęka; wyniki: [spot](strategies/basket-study-2026-12.md#wynik-badania-22122026), [perpetuale](strategies/perpetual-study-2026-12.md#wynik-badania-22122026) |
| Wybicie z konsolidacji | Wejście przy wzroście zmienności po okresie spokoju | Początki trendów | Fałszywe wybicia; [wynik na spocie](strategies/basket-study-2026-12.md#wynik-badania-22122026) |
| Carry na finansowaniu (krypto) | Pozycja neutralna: spot długo, perpetual krótko, zysk z opłat finansowania | Dodatnie finansowanie | Ryzyko giełdy jako kontrahenta, zmiana znaku opłat; [wynik badania](strategies/funding-carry.md#wynik-badania-22122026) |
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
