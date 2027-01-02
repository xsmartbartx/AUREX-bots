# Badanie trendu na funduszach ETF z branż USA (styczeń 2027)

> **Zapisane 2.01.2027 przed pobraniem danych i przed pierwszym backtestem** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów, koszyka, kosztów i
> kryteriów nie zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i
> kolejne próby doliczane do Deflated Sharpe Ratio.

Dziesięć zbadanych strategii nie przeszło bramki B2. Ta różni się od nich dwiema rzeczami: kupuje
całe branże, a nie pojedyncze spółki, i da się ją sprawdzić na ponad 50 latach danych. **Zysk nie
jest gwarantowany i badanie może ją odrzucić.**

Liczby, które czyta program: [`config/research/etf-2027-01.yaml`](../../config/research/etf-2027-01.yaml).

## Hipoteza

`etf_industry_trend` 0.1.0 kupuje branżę, która wybija się w górę, i trzyma ją, dopóki trend trwa.

- **Dlaczego może działać:** branże reagują na nowe informacje stopniowo, więc ruchy trwają dłużej,
  niż wynikałoby z przypadku (Moskowitz i Grinblatt 1999). Wyjście przy załamaniu trendu omija część
  bessy.
- **Dlaczego może nie działać:** pomysł jest znany i łatwy do skopiowania. Dawne zwroty branż są
  wygładzone przez rzadko handlowane spółki, więc trend na papierze wygląda lepiej niż w handlu. W
  konsolidacji strategia kupuje szczyty, a po krachu wraca na rynek za późno.

Źródło: Zarattini i Antonacci, „A Century of Profitable Industry Trends” (2024, SSRN 4857230,
[opis](https://concretumgroup.com/a-century-of-profitable-industry-trends/)). Reguły wziąłem z
[kodu, który autorzy udostępnili](https://concretumgroup.com/backtest-a-profitable-trend-following-strategy-using-python/).

## Reguły

Decyzja zapada raz na sesję, po zamknięciu `t`. Cena to zamknięcie z doliczonymi dywidendami i
splitami. Tylko pozycje długie albo gotówka.

| Element | Reguła |
| --- | --- |
| Kanał Donchiana | najwyższe i najniższe zamknięcie z `n` sesji |
| Kanał Keltnera | średnia wykładnicza z `n` sesji (waga `2/(n+1)`) ± 2,8 × średnia bezwzględna zmiana zamknięcia z `n` sesji |
| Górna linia | niższa z dwóch górnych, `n` = okres wejścia |
| Dolna linia | wyższa z dwóch dolnych, `n` = okres wyjścia |
| Wejście | zamknięcie z sesji `t` co najmniej na górnej linii z sesji `t−1`, a ta linia leży powyżej dolnej z `t−1`; zamknięcie musi też być powyżej dolnej linii z `t` |
| Linia wyjścia | najwyższa dolna linia od sesji sygnału do `t` włącznie, więc tylko rośnie |
| Wyjście | zamknięcie na linii wyjścia lub poniżej |
| Stop-loss | odległość dolnej linii od zamknięcia w dniu sygnału, liczona od ceny wejścia; nie bliżej niż 1% i nie dalej niż 50%; stoi po stronie brokera i się nie przesuwa |
| Gdy brakuje miejsca | najpierw najsilniejsze wybicie: zamknięcie minus górna linia, podzielone przez średnią bezwzględną zmianę z okresu wejścia (obie do `t−1`) |
| Przerwa po stop-lossie | żadna; do powrotu potrzebne jest nowe wybicie |
| Filtr rynku | żaden, bo każda branża ma własny trend |

2,8 to 2 × 1,4. Dwójka jest mnożnikiem z publikacji, a 1,4 zastępuje ceny najwyższe i najniższe,
których w danych o branżach nie ma. Tak samo liczą autorzy.

**Dziewięć wariantów:** wejście {10; **20**; 40} × wyjście {20; **40**; 80}. Ocenie podlega wariant
bazowy 20/40, czyli liczby z publikacji. Najlepszego z dziewięciu nie wybieramy.

Sygnały liczą się tylko dla branż i funduszy, które mają za sobą 252 sesje bez przerwy.

## Ryzyko

Limity bez zmian: [`config/risk-policy-stocks.yaml`](../../config/risk-policy-stocks.yaml), czyli 0,5%
kapitału na transakcję, 10% na instrument, bez dźwigni i najwyżej 20 pozycji. Wielkość liczy `risk`,
tą samą drogą co u bota na koncie paper. Pozycji po otwarciu nie zwiększamy ani nie przycinamy.

To najważniejsza różnica wobec publikacji. Autorzy codziennie dopasowują każdą pozycję do zmienności,
dopuszczają 20% w jednej branży i **dźwignię do 200%**. Bez niej wynik będzie niższy.

Limit 5% straty dziennie obowiązuje, ale w symulacji dziennej nic nie zmienia: blokada wygasa o
północy, przed następnym otwarciem.

## Etap 1: długa historia

Dane: dzienne zwroty 48 branż ważone kapitalizacją i dzienne czynniki rynku z
[biblioteki Kennetha Frencha](https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html)
(Dartmouth). Plików ani szeregów nie ma w repozytorium.

- **Okres oceny: 1.07.1963–30.12.2016.** Połowy: do końca 1989 r. i od 1990 r.
- **Import odcina wszystko po 30.12.2016**, zanim cokolwiek trafi do programu, logu albo na ekran, bo
  pliki zawierają też okres zamrożony.
- Z pliku branż import bierze tylko pierwszą tabelę, ze zwrotami ważonymi kapitalizacją. Tabelę z równymi
  wagami pomija. Znaczniki −99,99 i −999 to brak zwrotu, a nie strata.
- Lata 1927–1963 liczy sam wariant bazowy, tylko informacyjnie.
- **Kontrola danych przed wynikiem:** daty, braki i liczba kolumn, bez oglądania zwrotów.

Jak ze zwrotów powstają ceny i zlecenia:

- Każda branża to jeden szereg cen ze złożonych zwrotów. Brakujący zwrot to sesja bez handlu. Gdy
  cena dochodzi do 100 USD, dzieli się 2:1, żeby dało się kupować całe sztuki.
- Nie ma cen otwarcia ani najwyższych, więc cała świeca to jedno zamknięcie. **Decyzja po zamknięciu
  `t` wykonuje się po zamknięciu `t+1`**, także stop-loss. Kto sprzedaje po tym samym zamknięciu, po
  którym podjął decyzję, zarabia w takich danych na opóźnionych notowaniach małych spółek.
- **Koszty dzisiejsze:** opłata 0,3 bps, połowa spreadu 5 bps, poślizg 10 bps, czyli ok. 15 bps od
  każdego kupna i sprzedaży. Stop-loss kosztuje dodatkowe 20 bps.
- **Od zwrotów branż odejmuję 0,35% rocznie**, mniej więcej tyle kosztuje fundusz na wąską branżę. Od rynku
  nie odejmuję nic.
- **Sharpe obu stron liczy się ponad stopę wolną od ryzyka** z tej samej biblioteki. Od zwrotu konta
  odejmuję ją tylko za część, która była w pozycjach. Gotówka ma więc zerową nadwyżkę, tak jakby
  leżała w bonach skarbowych.
- **Tak samo liczy się średni wynik w R:** od wyniku każdej transakcji odejmuję to, co jej bieżąca wartość
  zarobiłaby przez ten czas w bonach. Bez tego samo trzymanie czegokolwiek dawałoby dodatnie R, bo bony
  płaciły w tych latach średnio kilka procent rocznie.
- **Limit 20% od szczytu nie zatrzymuje bota.** Przez pół wieku przekroczy go prawie każdy portfel
  akcji i dalszy ciąg nic by nie mówił o strategii. Raport poda największe obsunięcie i daty
  przekroczeń. Wyłączony jest też limit 50 000 USD na zlecenie, bo konto rośnie przez 53 lata. Obie
  zmiany dotyczą tylko tej symulacji.

### Kryteria etapu 1, wszystkie naraz

| Kryterium | Próg |
| --- | --- |
| Deflated Sharpe Ratio przy 100 próbach | ≥ 0,95 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów | < 0,25 |
| Sharpe wyższy niż rynek: cały okres | tak |
| Sharpe wyższy niż rynek: lata 1963–1989 | tak |
| Sharpe wyższy niż rynek: lata 1990–2016 | tak |
| Średni wynik transakcji w R po kosztach i ponad bony, dolna granica 95% (losowanie całych miesięcy) | > 0 |

**Gdy choć jedno nie przejdzie, badanie się kończy i etapu 2 nie liczymy.**

## Etap 2: prawdziwe fundusze

Okres **1.02.2017–19.12.2025**, ceny z Alpaki, rozbieg od stycznia 2016 r. Ta sama droga co u bota:
decyzja po zamknięciu, wykonanie po cenie otwarcia następnej sesji, stop-loss w ciągu dnia i **trwałe
zatrzymanie po 20% od szczytu**.

**Koszyk: 30 funduszy State Street**, wybranych po samych nazwach z listy Alpaki z 24.12.2026, aktywnych
i wycofanych. Ich cen nie pobierałem.

- Select Sector (11): XLB, XLC, XLE, XLF, XLI, XLK, XLP, XLRE, XLU, XLV, XLY.
- S&P dla branż (19): KBE, KCE, KIE, KRE, XAR, XBI, XES, XHB, XHE, XHS, XME, XOP, XPH, XRT, XSD, XSW,
  XTH (wycofany), XTL, XTN.
- Poza koszykiem: wersje „Premium Income”, rodziny „S&P 500 … Market Sector” i Kensho, fundusze
  globalne oraz XNTK i XITK, które mają indeksy innych firm.
- **Luka:** wycofane fundusze XWEB (internet) i XLFS (usługi finansowe) według mojej wiedzy istniały, ale
  na liście Alpaki ich nie ma. Wynik może być przez to trochę za dobry albo za słaby.

Kupić wolno tylko fundusz z ceną od 5 USD i średnim obrotem od 1 mln USD z 63 sesji. Próg dotyczy samych
wejść: fundusz, który spadnie poniżej niego w trakcie trzymania, zostaje w portfelu do linii wyjścia
albo stop-lossa. KBE i KRE liczą się razem do limitu 10%, bo banki regionalne z KRE to większa część KBE.

Koszty: opłata 0,3 bps, połowa spreadu 5 bps, poślizg 5 bps plus wpływ zlecenia zależny od obrotu,
dywidendy po 15% podatku, stop-loss z luką cenową i dodatkowymi 20 bps, wycofanie funduszu jak w
[poprzednim badaniu](stock-study-2026-12.md#koszty-i-wykonanie).

### Kryteria etapu 2, wszystkie naraz

| Kryterium | Próg |
| --- | --- |
| Liczba transakcji | ≥ 200 |
| Średni wynik transakcji w R po kosztach, jak w poprzednim badaniu, dolna granica 95% | > 0 |
| Zysk netto od 1.07.2021 | > 0 |
| Sharpe wyższy niż przy trzymaniu SPY, liczony jak w poprzednim badaniu | tak |
| Deflated Sharpe Ratio na połączonym szeregu obu etapów, przy 100 próbach | ≥ 0,95 |

PBO z samego etapu 2 podam tylko informacyjnie. W połączonym szeregu oba etapy są ponad stopę wolną od
ryzyka. Do etapu 2 wczytam z pliku czynników samą kolumnę tej stopy do 19.12.2025, bez zwrotów rynku.

Potem, do pełnej bramki B2: dodatni wynik netto na **okresie zamrożonym 22.12.2025–21.12.2026**, którego
nie pobieram i nie oglądam.

## Dlaczego Deflated Sharpe Ratio i PBO na długiej historii

To 100. próba z kolei (91 wcześniejszych i 9 stąd). Przy tylu próbach sam przypadek daje najlepszy
Sharpe wyraźnie powyżej zera, a im krótszy okres, tym wyższy:

| Okres | Najlepszy Sharpe z samego przypadku | Sharpe potrzebny do DSR 0,95 |
| --- | ---: | ---: |
| 2017–2025, ok. 2230 sesji | 0,85 | 1,40 |
| 1963–2016, ok. 13 470 sesji | 0,35 | 0,57 |

Na dziewięciu latach strategia z prawdziwym, ale umiarkowanym Sharpe 0,8 wygląda tak samo jak szczęśliwy
traf. Na 53 latach da się je odróżnić. PBO dzieli okres na 16 części, a jedna część z dziewięciu lat
to niewiele ponad pół roku.

**Zaostrzam jeden szczegół.** Dotąd rozrzut wyników prób braliśmy tylko z bieżących wariantów.
Dziewięć podobnych wariantów ma mały rozrzut, więc próg wyszedłby sztucznie niski. Dlatego rozrzut
nie może być mniejszy niż ten, który daje czysty przypadek przy tej liczbie sesji, `1/(T−1)`. Tabela
wyżej liczy się właśnie tak. Ta zmiana może próg tylko podnieść.

## Co wiem przed uruchomieniem

- Autorzy podają Sharpe ok. 1,4 wobec 0,63 dla rynku, na 48 branżach w latach 1926–2024, ale z dźwignią
  do 200%, wykonaniem po tym samym zamknięciu, z którego jest sygnał, i w udostępnionym kodzie bez
  kosztów. Całej publikacji nie przeczytałem, znam opis i kod.
- **Cały etap 1 leży w danych, na których pomysł powstał**, a etap 2 w większości też, bo autorzy
  sprawdzali fundusze do marca 2024 r. Żaden z nich nie jest więc prawdziwym sprawdzianem. Jest nim
  dopiero okres zamrożony i konto paper.
- [Krytyka z 2024 r.](https://arxiv.org/html/2412.14361v1) podaje słabsze wyniki na nowszych danych:
  ulepszenia nie działały poza próbą, a w teście kroczącym na danych 2000–2024 strategia przegrywała z
  rynkiem.
  W wyszukiwarce widziałem też tytuł wpisu, według którego strategia od 2005 r. przegrywa z rynkiem.
  Wpisu nie otwierałem.
- Podział na 48 branż powstał w latach 90., więc dla wcześniejszych lat korzysta z późniejszej wiedzy
  o tym, które branże warto wyodrębnić.
- Zwroty branż w etapie 1 zawierają całe dywidendy, bez 15% podatku, bo w danych nie da się ich
  oddzielić. To trochę zawyża wynik.
- Dawne dzienne zwroty są zależne od poprzednich, a to zawyża Sharpe roczny i strategii, i rynku.
  Informacyjnie podam też Sharpe z miesięcznych zwrotów.
- Wiele funduszy rośnie i spada razem, np. pięć z ochrony zdrowia albo cztery z energii. Limit 10%
  liczy je osobno, więc portfel może w połowie zależeć od jednej części gospodarki.
- Deflated Sharpe Ratio z połączonego szeregu zależy głównie od etapu 1, bo ma on sześć razy więcej
  sesji. Nie jest więc osobnym dowodem. Etap 2 sprawdzają przede wszystkim pozostałe kryteria.
- PBO przy bardzo podobnych wariantach rośnie do 0,5 bez winy strategii
  ([zastrzeżenie](basket-study-2026-12.md#kryteria)). Progu to nie zmienia.

Strategia, która nie przejdzie tego badania, nie trafi do bota. Bot na koncie paper działa bez zmian.

## Wynik badania (2.01.2027)

**Etap 1 nie przeszedł: spełnił pięć z sześciu kryteriów, a potrzebne były wszystkie.** Od 1990 r.
strategia miała Sharpe niższy niż rynek. Zgodnie z kartą badanie się kończy: etapu 2 nie liczymy, okres
zamrożony zostaje nieotwarty, a strategia nie trafia do bota. Pełny raport:
[`results/etf-2027-01-stage1.md`](results/etf-2027-01-stage1.md).

| Wariant bazowy | Wynik | Próg | |
| --- | ---: | ---: | --- |
| Deflated Sharpe Ratio przy 100 próbach | 0,98 | ≥ 0,95 | ✓ |
| PBO | 0,21 | < 0,25 | ✓ |
| Sharpe, cały okres | 0,64 | > 0,40 (rynek) | ✓ |
| Sharpe, 1963–1989 | 0,90 | > 0,33 (rynek) | ✓ |
| Sharpe, 1990–2016 | **0,43** | > 0,45 (rynek) | ✗ |
| Średni wynik w R ponad bony, dolna granica 95% | 0,19 | > 0 | ✓ |

Ponad bony strategia dała średnio 6,8% rocznie, a rynek 5,1%. Jej największe obsunięcie to 36%, rynku 59%.

Wnioski:

1. **Przewaga pochodzi sprzed 1990 r.** Później Sharpe spadł z 0,90 do 0,43, a rynku wzrósł z 0,33 do
   0,45. Podobny spadek na nowszych danych opisywała krytyka, którą karta podaje wyżej.
2. **Zabrakło 0,02, czyli mniej, niż wynosi niepewność pomiaru.** Na 27 latach błąd Sharpe to ok. 0,2. Wynik
   nie dowodzi więc, że strategia jest gorsza od rynku. Nie pokazuje jednak, że jest lepsza, a o to
   pytało kryterium.
3. **Od 1990 r. pomagała tylko w złej dekadzie.** W latach 2000–2009, z dwoma krachami, miała Sharpe 0,36,
   a rynek −0,03. W latach 90. i 2010–2016 rynek miał Sharpe około dwa razy wyższy od niej.
4. **Prawdziwego bota zatrzymałby limit 20% od szczytu**, pierwszy raz 27.06.1974. Konto przekroczyło go
   dwa razy, drugi raz 17.09.2008.
5. Warianty z wejściem po 40 sesjach miały wyższy Sharpe (0,68–0,74) niż bazowy. Nie wybieram ich po
   obejrzeniu wyniku, bo właśnie przed tym miała chronić karta.

Limitów, wariantów, kosztów ani progów po tym wyniku nie zmieniam. Każda kolejna próba to nowa karta
i następne próby doliczane do 100.
