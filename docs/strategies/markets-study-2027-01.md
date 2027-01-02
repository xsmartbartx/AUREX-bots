# Badanie trendu na wielu rynkach (styczeń 2027)

> **Zapisane 2.01.2027 przed pobraniem danych i przed pierwszym backtestem** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów, koszyka, kosztów i
> kryteriów nie zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i
> kolejne próby doliczane do Deflated Sharpe Ratio.

Jedenaście zbadanych strategii nie przeszło bramki B2. Ostatnia, [trend na branżach](etf-study-2027-01.md),
od 1990 r. nie była lepsza niż zwykłe trzymanie akcji. Tutaj ta sama reguła dostaje różne rynki zamiast
samych akcji. **Zysk nie jest gwarantowany i badanie może ją odrzucić.**

Liczby, które czyta program: [`config/research/markets-2027-01.yaml`](../../config/research/markets-2027-01.yaml).

## Hipoteza

`multi_market_trend` 0.1.0 kupuje rynek, który wybija się w górę, i trzyma go, dopóki trend trwa.

- **Dlaczego może działać:** trend opisano na wielu rynkach i w wielu dekadach (Moskowitz, Ooi i Pedersen
  2012; Hurst, Ooi i Pedersen 2017). Akcje, obligacje, złoto i surowce spadają w różnych momentach,
  więc razem powinny dać lepszy zysk w stosunku do ryzyka.
- **Dlaczego może nie działać:** po 2009 r. trend był słabszy. W badaniach zarabiał też na spadkach i
  używał dźwigni, a my tylko kupujemy i bez dźwigni. Limit 10% na rynek ogranicza zysk.

**Niczego nie dobieram po poprzednim wyniku.** Reguła i parametry są przeniesione bez zmian. Tam najlepiej
wypadło wejście po 40 sesjach, a tutaj wariantem bazowym zostaje 20/40.

## Reguły

Wejście, linia wyjścia, stop-loss i kolejność są takie jak w
[poprzedniej karcie](etf-study-2027-01.md#reguły): kanał Donchiana i Keltnera, mnożnik 2,8, decyzja raz na
sesję po zamknięciu, bez filtra rynku, tylko pozycje długie albo gotówka.

Dochodzi jedna zasada, bo rynki mają różne święta. **Okresy liczą się w sesjach danego rynku.** Dzień bez
notowania nie zmienia linii, a zlecenie czeka wtedy na najbliższe notowanie, nie dłużej niż 5 sesji.

**Dziewięć wariantów:** wejście {10; **20**; 40} × wyjście {20; **40**; 80}. Ocenie podlega wariant bazowy
20/40. Najlepszego z dziewięciu nie wybieramy.

## Koszyk

| Rynek | Dane w etapie 1 | Fundusz w etapie 2 | Opłata rocznie | W koszyku od |
| --- | --- | --- | ---: | --- |
| Akcje USA | French, cały rynek | SPY | 0,09% | 1981 |
| Akcje Europy | French, 16 krajów | VGK | 0,06% | 1991 |
| Akcje Japonii | French | EWJ | 0,49% | 1991 |
| Azja i Pacyfik bez Japonii | French: Australia, Hongkong, Singapur, Nowa Zelandia | EPP | 0,47% | 1991 |
| Obligacje skarbowe USA, 4 lata | krzywa Fed | IEI | 0,15% | 1981 |
| Obligacje skarbowe USA, 7 lat | krzywa Fed | IEF | 0,15% | 1981 |
| Obligacje skarbowe USA, 15 lat | krzywa Fed | TLT | 0,15% | 1981 |
| Złoto | Bank Anglii | GLD | 0,40% | 1981 |
| Ropa WTI | EIA, kontrakty terminowe | USO | 0,86% | 1986 |
| Gaz ziemny | EIA, kontrakty terminowe | UNG | 1,17% | 1995 |

Rynek wchodzi do koszyka po 252 sesjach własnej historii, więc daty są przybliżone. Terminy obligacji to
zaokrąglony czas trwania (duration) tych funduszy z 31.12.2026: 4,2, 6,9 i 14,6 roku.

**Luki:** nie ma metali przemysłowych ani płodów rolnych, bo nie znalazłem do nich bezpłatnych, długich
danych dziennych. Surowce to tylko ropa i gaz.

## Ryzyko

Limity bez zmian: [`config/risk-policy-stocks.yaml`](../../config/risk-policy-stocks.yaml), czyli 0,5%
kapitału na transakcję, 10% na instrument, bez dźwigni. Przy 10 rynkach po 10% cały kapitał pracuje tylko
wtedy, gdy trend trwa na wszystkich naraz. Rynki zmienne, jak gaz, dostają mniej niż 10%, bo wielkość
zależy od odległości stop-lossa.

## Etap 1: długa historia

**Okres oceny: 1.01.1981–30.12.2016**, połowy 1981–1998 i 1999–2016. Rozbieg od października 1979 r.

Dane, wszystkie bezpłatne. Żaden plik ani szereg nie trafia do repozytorium.

| Źródło | Plik | Co z niego biorę |
| --- | --- | --- |
| [Kenneth French](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html), Dartmouth | czynniki USA (pobrane 2.01.2027) | sesje, rynek akcji, stopa wolna od ryzyka |
| jak wyżej | `Europe_`, `Japan_` i `Asia_Pacific_ex_Japan_3_Factors_Daily_CSV.zip` | rynek akcji w USD z dywidendami |
| [Rezerwa Federalna](https://www.federalreserve.gov/data/nominal-yield-curve.htm) | `feds200628.csv` | parametry krzywej rentowności |
| [Bank Anglii](https://www.bankofengland.co.uk/statistics/details/further-details-about-gold-prices-against-us$-data) | seria `XUDLGPD` | złoto w USD |
| [EIA](https://www.eia.gov/dnav/pet/pet_pri_fut_s1_d.htm) | `PET_PRI_FUT_S1_D.xls`, `NG_PRI_FUT_S1_D.xls` | kontrakty 1 i 2 na ropę i gaz |

- **Import odcina wszystko po 30.12.2016.** W plikach tekstowych z późniejszych wierszy czyta samą datę.
  Plik Excela otwiera biblioteka i wczytuje cały arkusz, ale program bierze z niego tylko wiersze do tej
  daty. Złoto pobieram od razu tylko do 30.12.2016.
- **Obligacje:** obligacja zerokuponowa o stałym terminie. Zwrot to jej cena dziś, z terminem krótszym o
  dni od poprzedniego notowania, podzielona przez cenę z poprzedniego notowania. Dzień liczy się tylko
  wtedy, gdy plik podaje rentowność dla tego terminu. Import sprawdza, czy rentowność policzona z
  parametrów zgadza się z kolumną w pliku.
- **Ropa i gaz:** trzymam zawsze kontrakt 2 i nie sklejam cen. W zwykły dzień zwrot to `C2(t)/C2(t−1)`, a w
  pierwszym dniu po wygaśnięciu kontraktu 1 `C1(t)/C2(t−1)`, bo wczorajszy drugi kontrakt jest dziś
  pierwszym. Do tego dochodzą bony, w których fundusz trzyma gotówkę.
- **Wygasanie według EIA:** ropa trzeciego dnia roboczego przed 25. dniem miesiąca, gaz trzeciego dnia
  roboczego przed pierwszym dniem miesiąca dostawy. EIA nie pisze wprost, czym jest kontrakt 1 na gaz w
  ostatnich dniach miesiąca, więc import sprawdzi zgodność reguły z plikiem i poda samą liczbę
  zgodnych miesięcy. Pomyłka o dzień nie zmienia wyniku na stałe, bo odwraca się następnego dnia.
- **Dni:** sesje giełdy w USA. Dzień bez notowania danego rynku to dzień bez handlu, a zwroty z dni, gdy
  USA nie handlowały, składają się do następnej sesji.
- **Kontrola danych przed wynikiem:** daty, braki, liczba kolumn i zgodność wygasania, bez zwrotów.

Wykonanie i liczenie wyniku jak w [poprzednim badaniu](etf-study-2027-01.md#etap-1-długa-historia):

- Decyzja po zamknięciu `t` wykonuje się po zamknięciu `t+1`, także stop-loss.
- **Koszty dzisiejsze:** opłata 0,3 bps, połowa spreadu 5 bps, poślizg 5 bps, czyli ok. 10 bps od każdego
  kupna i sprzedaży. Stop-loss kosztuje dodatkowe 20 bps.
- **Od zwrotów odejmuję opłaty funduszy z tabeli wyżej**, od rynku akcji USA jako progu nic.
- Sharpe i wynik w R liczą się ponad stopę wolną od ryzyka.
- Limit 20% od szczytu nie zatrzymuje bota, raport poda daty przekroczeń. Wyłączony jest też limit
  50 000 USD na zlecenie. Obie zmiany dotyczą tylko tej symulacji.

**Koszyk bez reguły:** po 10% w każdym rynku, który jest już w koszyku, wyrównywane na początku miesiąca, z
tymi samymi opłatami funduszy i bez kosztów handlu. Reszta leży w bonach.

### Kryteria etapu 1, wszystkie naraz

| Kryterium | Próg |
| --- | --- |
| Deflated Sharpe Ratio przy 109 próbach | ≥ 0,95 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów | < 0,25 |
| Sharpe wyższy niż rynek akcji USA: cały okres | tak |
| Sharpe wyższy niż rynek akcji USA: lata 1981–1998 | tak |
| Sharpe wyższy niż rynek akcji USA: lata 1999–2016 | tak |
| Sharpe wyższy niż ten sam koszyk bez reguły: cały okres | tak |
| Średni wynik transakcji w R po kosztach i ponad bony, dolna granica 95% (losowanie całych miesięcy) | > 0 |

**Gdy choć jedno nie przejdzie, badanie się kończy i etapu 2 nie liczymy.** Deflated Sharpe Ratio liczy 100
wcześniejszych prób i 9 stąd, z tym samym dolnym rozrzutem `1/(T−1)` co poprzednio. Przy ok. 9080 sesjach
przypadek daje najlepszy Sharpe ok. 0,43, a do progu 0,95 **potrzebny jest Sharpe ok. 0,70**.

Informacyjnie raport poda wynik według grup (akcje, obligacje, złoto, surowce), dekady, zwroty miesięczne,
przekroczenia 20% i wynik koszyka bez reguły.

## Etap 2: prawdziwe fundusze

Okres **1.02.2017–19.12.2025**, 10 funduszy z tabeli, ceny z Alpaki, ta sama droga co u bota i **trwałe
zatrzymanie po 20% od szczytu**. Kupić wolno fundusz z ceną od 5 USD i średnim obrotem od 1 mln USD z 63
sesji. Koszty jak w etapie 2 poprzedniej karty.

Kryteria, wszystkie naraz:

| Kryterium | Próg |
| --- | --- |
| Liczba transakcji | ≥ 200 |
| Średni wynik transakcji w R po kosztach, dolna granica 95% | > 0 |
| Zysk netto od 1.07.2021 | > 0 |
| Sharpe wyższy niż przy trzymaniu SPY, liczony jak w poprzednim badaniu | tak |
| Sharpe wyższy niż ten sam koszyk bez reguły | tak |
| Deflated Sharpe Ratio na połączonym szeregu obu etapów, przy 109 próbach | ≥ 0,95 |

Na losowych cenach ta reguła robi w takim okresie ok. 300 transakcji na 10 rynkach, więc próg 200 jest
osiągalny. Potem, do pełnej bramki B2: dodatni wynik netto na **okresie zamrożonym 22.12.2025–21.12.2026**,
którego nie pobieram i nie oglądam.

## Co wiem przed uruchomieniem

- **Zysk w dolarach będzie raczej niższy niż z samych akcji**, nawet jeśli strategia przejdzie. W 1981 r. w
  koszyku jest pięć rynków, więc pracuje najwyżej połowa kapitału, a komplet dziesięciu jest dopiero od
  1995 r. Kryteria pytają o zysk w stosunku do ryzyka.
- **Okres oceny to prawie cała hossa na obligacjach**, od szczytu rentowności w 1981 r. Taka się nie
  powtórzy z dzisiejszego poziomu. Obligacje to trzy z dziesięciu rynków. Dlatego strategia musi pobić
  także koszyk bez reguły, który zarobił na tej samej hossie.
- Trzy rynki obligacji i cztery rynki akcji często rosną i spadają razem. Limit 10% liczy je osobno.
- Sharpe rynku akcji USA według dekad znam z poprzedniego raportu. Reguł to nie zmieniło, bo są
  przeniesione bez zmian.
- Dane to przybliżenia funduszy. Krzywa Fed jest wygładzona, a obligacji zerokuponowej o stałym terminie
  nikt nie sprzedaje. USO i UNG przechodzą na następny kontrakt wcześniej niż tutaj.
- Zamknięcia są o różnych porach: Azja i Europa przed USA, złoto o 10:30 albo 15:00 czasu
  londyńskiego. Wykonanie sesję później sprawia, że decyzja nigdy nie korzysta z ceny, po której handluje.
- Zwroty zawierają całe dywidendy i odsetki, bez podatku, co trochę zawyża wynik.
- PBO przy bardzo podobnych wariantach rośnie do 0,5 bez winy strategii
  ([zastrzeżenie](basket-study-2026-12.md#kryteria)). Progu to nie zmienia.
- **Przed prawdziwymi pieniędzmi do sprawdzenia:** czy z Polski wolno kupić te fundusze (część brokerów w UE
  nie sprzedaje funduszy z USA klientom detalicznym) i jaki podatek potrąca broker przy sprzedaży USO i
  UNG, które są spółkami osobowymi. Na koncie paper tego nie widać.

Strategia, która nie przejdzie tego badania, nie trafi do bota. Bot na koncie paper działa bez zmian.
