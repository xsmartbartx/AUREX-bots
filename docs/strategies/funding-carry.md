# `funding_carry` 0.1.0: zarobek na finansowaniu perpetuali

> **Zapisane 22.12.2026 przed pobraniem historii finansowania z Krakena** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów i kryteriów nie
> zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i kolejne
> próby doliczane do Deflated Sharpe Ratio.

To badanie na historii. Handel perpetualami dalej wymaga osobnej decyzji właściciela i wcześniej
pilota na spot ([ADR-B05](../adr/ADR-B05-pierwszy-rynek-i-gielda.md)).

## Hipoteza

Perpetual to kontrakt bez daty wygaśnięcia. Żeby jego cena trzymała się ceny monety, co godzinę
jedna strona płaci drugiej. Gdy chętnych na pozycje długie z dźwignią jest więcej, płacą kupujący.

Kto kupi monetę i sprzeda taki sam perpetual, nie zarabia ani nie traci na ruchu ceny, a dostaje
te opłaty. Zapłatę bierze za kapitał, którego spekulantom brakuje, i za ryzyko giełdy.
Badania potwierdzają, że ta premia istniała, ale maleje:
[BIS Working Paper 1087](https://www.bis.org/publ/work1087.htm),
[He i in., arXiv 2212.06888](https://arxiv.org/abs/2212.06888).

## Rachunek, zanim policzymy cokolwiek na danych

- Otwarcie i zamknięcie obu nóg zleceniami taker kosztuje ok. **1,8% wartości pozycji**: dwa razy
  0,80% na spocie, dwa razy 0,05% na perpetualu, do tego spread i poślizg.
- Na 100 USD kapitału w spocie pracuje 60 USD, bo reszta to depozyt. Te same 100 USD w bonach
  skarbowych USA dawało w latach 2023–2025 ok. 4–5% rocznie bez ryzyka giełdy.
- Żeby pobić bony, finansowanie musi więc przynieść ok. **10% rocznie przy pozycji trzymanej rok i
  ok. 15% przy pozycji trzymanej 90 dni**.

Strategia ma szansę tylko wtedy, gdy wysokie finansowanie utrzymuje się miesiącami.

## Reguły

Monety: BTC i ETH, bo tylko one łączą duży obrót na obu rynkach z notowaniem kontraktu od
pierwszego dnia (22.03.2022). Każda moneta ma połowę kapitału i działa osobno.

1. **Decyzja** raz na dobę o 00:00 UTC, na podstawie zakończonych godzin.
2. **Wejście**, gdy średnia stawka finansowania z ostatnich 14 dni wynosi w skali roku co najmniej
   10%. Kupno monety za 60% kapitału, sprzedaż tej samej liczby kontraktów, reszta kapitału jako
   depozyt w USD. Krótka noga ma więc na starcie dźwignię ok. 1,5x.
3. **Wyjście** z obu nóg, gdy ta średnia spadnie poniżej zera. Nie wychodzimy wcześniej, bo samo
   zamknięcie i ponowne otwarcie kosztuje 1,8%.
4. **Dosypanie depozytu**, gdy po wzroście ceny depozyt spadnie poniżej 30% wartości kontraktów
   (po wzroście o ok. 28%). Zmniejszamy obie nogi o tyle samo i przenosimy pieniądze ze spotu, aż
   depozyt wróci do początkowej proporcji. Po spadku ceny pozycji nie powiększamy.
5. **Limit obsunięcia 10%** z [polityki ryzyka](../risk-policy.md) zamyka wszystko na stałe.

Warianty: okno 7, 14 i 28 dni razy próg wejścia 5, 10 i 20%, razem 9. Progu wyjścia i proporcji
depozytu nie stroimy. Do porównania liczymy też tę samą pozycję trzymaną cały czas, bez sygnału.

## Wykonanie i koszty

- Obie nogi godzinę po decyzji, po cenie otwarcia godziny: spot z historii transakcji Krakena,
  perpetual po cenie rozliczeniowej (`mark`). Zmniejszenie pozycji w następnej godzinie po
  sprawdzeniu depozytu.
- Spot: taker 0,80%, spread i poślizg jak w poprzednich badaniach. Perpetual: taker 0,05%, spread i
  poślizg łącznie 0,05% ([cennik](../../config/fees/kraken-futures.yaml)).
- Finansowanie naliczane co godzinę ze stawki kwotowej. Dodatnia stawka to wpływ, ujemna to koszt.
  Godzina bez stawki w danych nie daje wpływu.
- **Likwidacja:** gdy najwyższa cena godziny sprowadzi depozyt poniżej 5% wartości kontraktów,
  symulacja zabiera cały depozyt, a monetę sprzedaje w następnej godzinie.
- Wycena codziennie o 00:00 UTC po cenach obu nóg, a nie z samych wpłat finansowania. Sharpe z
  samych wpłat jest zawyżony, bo pomija rozjazd cen spot i perpetual.
- Pozycja otwarta na końcu okresu jest zamykana z pełnym kosztem.

Symulacja nie obejmuje podatków, kursu USD do PLN ani opłat za przewalutowanie depozytu.

## Okresy

- **Badawczy: 1.05.2022–20.12.2025.** Kontrakty ruszyły 22.03.2022, a najdłuższe okno potrzebuje
  28 dni. Gdy historia zacznie się później, start przesunie się na pierwszy dzień miesiąca, w
  którym okno jest pełne.
- **Zamrożony: 21.12.2025–20.12.2026.** Otwieramy go raz i tylko wtedy, gdy wariant bazowy spełni
  wszystkie kryteria.

## Kryteria

Ocenie podlega wariant bazowy na całym kapitale. Liczy się **wynik ponad bony skarbowe**: od zwrotu
odejmujemy oprocentowanie bonów od kapitału, który jest zajęty pozycją. Kapitał bez pozycji ma
nadwyżkę zero, bo można go wtedy trzymać w bonach.

| Kryterium | Próg | Skąd |
| --- | --- | --- |
| Deflated Sharpe Ratio nadwyżki, niższy z dwóch: na zwrotach dziennych i 28-dniowych | ≥ 0,95 | B2, zaostrzone |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów | < 0,25 | B2 |
| Średnia miesięczna nadwyżka po kosztach | dolna granica 95% przedziału ufności > 0 | zamiast wyniku w R |
| Nadwyżka w drugiej połowie okresu (od 1.03.2024) | > 0 | jak w badaniu koszyka |
| Nadwyżka w ostatnim roku (od 21.12.2024) | > 0 | nowe, bo premia maleje |
| Likwidacja albo limit obsunięcia | ani razu | nowe |
| Dni z otwartą pozycją | ≥ 365 | zamiast liczby transakcji |

- Do Deflated Sharpe Ratio wchodzi 46 prób: 36 z poprzednich badań, 9 wariantów i pozycja trzymana
  bez sygnału.
- Zwroty 28-dniowe są potrzebne, bo finansowanie z dnia na dzień jest podobne. Same zwroty dzienne
  udawałyby więcej niezależnych obserwacji, niż jest.
- Zastrzeżenie do PBO z [badania koszyka](basket-study-2026-12.md) obowiązuje także tutaj.

**Odstępstwo do zatwierdzenia przez właściciela.** Bramka B2 wymaga co najmniej 200 transakcji. Ta
strategia trzyma pozycję tygodniami i nigdy tylu nie zbierze, a zarabia na godzinach trzymania,
nie na liczbie wejść. Dlatego liczę dni z pozycją i miesiące. Nawet jeśli kryteria z tabeli będą
spełnione, strategia nie idzie dalej, dopóki właściciel nie zgodzi się na tę zamianę.

**Drugi limit do decyzji.** Polityka ryzyka pozwala dziś na 25% kapitału w jednej grupie monet i nie
rozróżnia pozycji zabezpieczonej. Tutaj spot zajmuje 60%. Raport pokaże też wynik przeliczony na
limit 25%.

## Czułość, zapisana z góry

Nie wpływa na ocenę. Wariant bazowy policzę jeszcze raz przy opłacie maker 0,40% na spocie, przy
podwójnym spreadzie i poślizgu oraz bez żadnych kosztów. To pokaże, czy o wyniku decyduje sam
sygnał, czy cennik.

## Doprecyzowania

Dopisane 22.12.2026 przy budowie symulatora, **przed pobraniem historii finansowania**:

1. Gdy w danej godzinie brakuje ceny którejś nogi, obie czekają na następną godzinę. Nigdy nie
   wykonujemy jednej nogi bez drugiej.
2. Kapitał zajęty pozycją liczy się godzinami, a oprocentowanie bonów to średnia z danego roku.
3. Po likwidacji bot może wejść ponownie, jeśli nie zatrzymał go limit obsunięcia. Kryterium „ani
   razu” i tak jest już wtedy niespełnione.
4. Komenda pobierająca dane odrzuca wszystko od 21.12.2025, zanim cokolwiek zapisze, i pokazuje
   tylko liczbę wierszy. Okresu zamrożonego nie ma więc nawet w lokalnej bazie.

Dopisane 22.12.2026 po pobraniu danych i kontroli ich jakości, **przed policzeniem wyniku**:

5. API oddaje stawki tylko z ostatniego roku. Pełna historia pochodzi z
   [archiwum Krakena](https://support.kraken.com/articles/export-historical-funding-rates). W 87
   wspólnych godzinach oba źródła podają to samo.
6. Do 29.09.2022 stawka obowiązywała przez cztery godziny, a archiwum ma dla nich jeden wiersz.
   Jest to stawka za godzinę, więc symulacja nalicza ją w każdej z czterech godzin. Tak
   [opisuje ją Kraken](https://support.mtf.kraken.com/hc/en-us/articles/7009378818333) przy
   starszym typie kontraktów. Potwierdzają to ceny minutowe BTC z pięciu dni czerwca 2022: stawka
   to 1/8 średniej premii kontraktu, jak w tamtym opisie.
7. **W badanym okresie, po 29.09.2022, ta sama premia dawała stawkę trzy razy niższą niż dziś.** Z cen
   minutowych BTC wychodzi 1/24 premii na godzinę we wszystkich sześciu sprawdzonych pięciodniowych
   próbkach, od listopada 2022 do grudnia 2025. Dziś (21–22.12.2026) jest to 1/8, zgodnie z obecną specyfikacją.
   Kiedy zasada się zmieniła, nie sprawdzałem, bo to okres zamrożony. Historia opisuje więc rynek o
   innych zasadach niż dzisiejszy i to ogranicza wnioski w obie strony: stawki mogą być wyższe,
   ale premia szybciej znika.
8. Braki: 7 godzin bez stawki na każdej monecie i 21–22 godziny bez transakcji na spocie z 32 592.

## Co wiem przed uruchomieniem

- Z literatury: premia była wysoka w hossach 2021 i 2024, a niska w bessie 2022.
- Analiza finansowania na Binance
  ([opis](https://bryanvine.github.io/alpha-research/paper2.html)) podaje, że zysk malał z roku na
  rok, a w 2026 był ujemny. **Rok zamrożony nie jest więc dla mnie całkiem niewidziany.** Jeśli to
  samo dotyczy Krakena, strategia nie zarabia w obecnych warunkach.
- Danych finansowania z Krakena nie oglądałem.

## Ryzyka, których backtest nie zmierzy

- **Giełda jako kontrahent.** Cały kapitał leży na jednej giełdzie. Jej upadłość albo wstrzymanie
  wypłat to strata całości, a nie słabszy miesiąc.
- Awaria albo przerwa techniczna, po której działa tylko jedna noga.
- Zmiana zasad: Kraken zastrzega, że może zmienić wymagany depozyt w każdej chwili i bez
  uprzedzenia.

## Wynik badania (22.12.2026)

**Strategia nie spełnia 4 z 7 kryteriów, więc nie idzie dalej, a okres zamrożony zostaje
nieotwarty.** Pełny raport: [`results/funding-carry.md`](results/funding-carry.md).

| Kryterium (wariant bazowy) | Wynik | Próg |
| --- | ---: | ---: |
| Deflated Sharpe Ratio nadwyżki | 0,08 | ≥ 0,95 |
| PBO | 0,57 | < 0,25 |
| Średnia miesięczna nadwyżka, dolna granica 95% | −0,04% | > 0 |
| Nadwyżka od 1.03.2024 | 282 USD | > 0 |
| Nadwyżka od 21.12.2024 | −91 USD | > 0 |
| Likwidacje i limit obsunięcia | 0 | 0 |
| Dni z otwartą pozycją | 1079 | ≥ 365 |

1. **Mechanizm działa, ale płaci tyle co bony.** Z 10 000 USD zrobiło się 11 521 USD, czyli ok.
   4% rocznie po kosztach, przy obsunięciu 1,2%. Ten sam kapitał w bonach skarbowych USA dałby
   ok. 11 660 USD bez ryzyka giełdy.
2. **Cała przewaga pochodzi z hossy 2024 r.** (+487 USD ponad bony). Rok 2023 dał +18 USD, rok 2025
   już −93 USD.
3. **Cena nie szkodziła.** Rozjazd spot i perpetuala zmienił wynik łącznie o kilka dolarów i ani razu
   nie doszło do likwidacji. Po wzrostach ceny pozycję trzeba było zmniejszyć dziewięć razy.
4. **Koszty zabrały jedną czwartą finansowania**: 486 z 2005 USD. Nawet przy opłacie maker 0,40% na
   spocie nadwyżka to 1,6% rocznie, a bez żadnych kosztów 2,3%.
5. W dzisiejszym limicie 25% kapitału na grupę monet nadwyżka to ok. 0,4% konta rocznie.

Osiem z dziewięciu wariantów ma dodatnią nadwyżkę, od 0,1 do 1,2% rocznie. PBO 0,57 mówi, że wyboru
między nimi nie da się obronić danymi, ale nie to przesądziło o wyniku.

**Sprawdzenie niezależne.** Osobny skrypt, bez kodu projektu, policzył z tych samych danych wszystkie
10 wariantów. Zgadza się każde z 50 zleceń wariantu bazowego, nadwyżka i Sharpe każdego wariantu
oraz DSR. PBO i przedziału ufności ten skrypt nie liczył.

**Kiedy do tego wrócić.** Od czasu badanego okresu Kraken potroił stawkę przy tej samej premii
(punkt 7 doprecyzowań), więc przyszłość może wyglądać inaczej niż ta historia. Nowe badanie ma
sens, gdy uzbiera się co najmniej rok danych na nowych zasadach. Doliczy wtedy te 10 prób.
