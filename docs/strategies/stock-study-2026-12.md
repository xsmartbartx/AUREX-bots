# Badanie na akcjach z USA (grudzień 2026)

> **Zapisane 23.12.2026 przed pobraniem danych i przed pierwszym backtestem** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów i kryteriów nie
> zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i kolejne
> próby doliczane do Deflated Sharpe Ratio.

Siedem strategii na Krakenie nie przeszło bramki B2, głównie przez koszty. Akcje z USA mają
koszty kilkanaście razy niższe niż spot na Krakenie, ale też inny problem: na rosnącym rynku
zarabia prawie wszystko, co kupuje akcje. Dlatego strategia musi tu pobić zwykłe trzymanie indeksu, a nie tylko
wyjść na plus. **Zysk nie jest gwarantowany i badanie może odrzucić wszystkie trzy strategie.**

Liczby, które czyta program: [`config/research/stocks-2026-12.yaml`](../../config/research/stocks-2026-12.yaml).

## Hipotezy

| Strategia | Pomysł | Dlaczego może działać | Dlaczego może nie działać |
| --- | --- | --- | --- |
| `stock_momentum` 0.1.0 | raz w tygodniu kupuje spółki, które najmocniej urosły w ostatnim roku | Efekt opisany na akcjach z USA od lat 90. (Jegadeesh i Titman 1993); inwestorzy reagują na dobre wyniki z opóźnieniem | Znany od dawna, więc mógł osłabnąć; po gwałtownych odbiciach rynku traci dużo naraz (Daniel i Moskowitz 2016) |
| `stock_pullback` 0.1.0 | kupuje krótkie spadki spółek w trendzie wzrostowym i sprzedaje odbicie | Krótkoterminowe odwrócenie (Jegadeesh 1990, Lehmann 1990): płynność w spadku ma swoją cenę | Dużo transakcji i mały zysk z każdej, więc koszty mogą zabrać wszystko; najpłynniejsze spółki odwracają się najsłabiej |
| `stock_breakout` 0.1.0 | kupuje szczyt z wielu miesięcy i trzyma do nowego dołka | Spółki blisko rocznego szczytu rosły dalej częściej niż inne (George i Hwang 2004) | Podobna do momentum, więc to nie jest niezależna szansa; w konsolidacji kupuje szczyty |

## Koszyk

- Każdego dnia **200 spółek o najwyższym średnim obrocie z 63 ostatnich sesji**, z ceną co
  najmniej 5 USD i co najmniej 252 sesjami bez przerwy w notowaniach. Liczą się tylko dane do
  tego dnia, a ceny i obroty są surowe, takie jak wtedy na giełdzie.
- **Razem ze spółkami, których dziś już nie ma na giełdzie.** Bez nich wynik byłby zawyżony.
  Lista pochodzi z aktywnych i nieaktywnych akcji w Alpace. Jeśli czyjejś historii Alpaka nie ma,
  tej spółki w badaniu zabraknie; raport poda, ile spółek z koszyka jest dziś nienotowanych.
- **Bez ETF-ów, not i funduszy.** Alpaca nie oznacza ich osobnym polem, więc rozpoznaje je lista
  wzorców nazw z pliku badania. Po pobraniu danych przejrzę nazwy kandydatów, bez cen i zwrotów, i
  dopiszę przeoczone symbole do pliku przed pierwszym backtestem. Przegląd z 24.12.2026: z 662 nazw
  odpada tylko AABA (Altaba, od 2017 fundusz zamknięty). Wzorce odrzuciły też trzy małe spółki
  z „Vanguard” i „WisdomTree” w nazwie (AVD, VGES, WT); nie poprawiam tego, bo na 200
  najpłynniejszych nie mają szans.
- **Kontrola danych, 24.12.2026:** dziesięć znanych splitów (m.in. NVDA 10:1, AMZN 20:1, GE 1:8) i
  sześć znanych dywidend zgadza się z korektami w danych. Ostatni dzień w bazie to 19.12.2025.
- Zmiana symbolu nie przerywa historii (FB i META to jedna spółka). Gdy ta sama historia przyjdzie
  pod dwoma symbolami, zostaje dłuższa.
- Splity i dywidendy odczytuję z porównania cen surowych ze skorygowanymi. Wydzielenie spółki
  liczy się jak dywidenda o tej wartości.

## Reguły wspólne

- **Decyzja raz na sesję**, na danych do wczorajszego zamknięcia; kupno i sprzedaż po cenie
  otwarcia. Tylko pozycje długie albo gotówka. Gotówka nie zarabia odsetek.
- **Nowe pozycje tylko wtedy, gdy SPY z dywidendami jest powyżej swojej średniej z 200 sesji.**
  Spółka też musi być powyżej swojej.
- Stop-loss od ceny otwarcia, w wielokrotności średniego dziennego zakresu z 20 sesji (ATR), nie
  bliżej niż 1% i nie dalej niż 50%. Stoi po stronie brokera i się nie przesuwa.
- Najwyżej 20 pozycji naraz. Po stop-lossie ta sama spółka wraca najwcześniej po podanej przerwie.

## Reguły strategii i warianty zgłoszone z góry

| Element | `stock_momentum` | `stock_pullback` | `stock_breakout` |
| --- | --- | --- | --- |
| Wejście | w pierwszej sesji tygodnia: najwyższy dodatni zwrot z 252 sesji, bez ostatnich 21 | RSI z 2 sesji poniżej 10; najpierw największy spadek względem ATR | zamknięcie powyżej wszystkich ze 126 sesji; najpierw najsilniejsze wybicie |
| Wyjście | sprawdzane raz w tygodniu: spółka jest w rankingu dalej niż na 40. miejscu, poniżej swojej średniej albo poza koszykiem | zamknięcie powyżej średniej z 5 sesji albo 10 sesji trzymania | zamknięcie poniżej wszystkich z 50 sesji |
| Stop-loss | 4 × ATR | 3 × ATR | 4 × ATR |
| Przerwa po stop-lossie | 10 sesji | 5 sesji | 10 sesji |
| Dziewięć wariantów | okres {126; 189; 252}, stop {3; 4; 5} | RSI {5; 10; 15}, stop {2; 3; 4} | kanał {63; 126; 252}, stop {3; 4; 5} |

Wartości bazowe to typowe liczby z literatury i praktyki, a nie wynik strojenia. Na danych z
Alpaki nic jeszcze nie liczyłem.

## Koszty i wykonanie

- Opłaty 0,3 punktu bazowego, połowa spreadu 3 bps, poślizg 5 bps i mały wpływ zlecenia na cenę
  zależny od obrotu. Razem ok. 8–9 bps od każdego kupna i sprzedaży.
- Stop-loss wykonuje się po swojej cenie albo po cenie otwarcia, jeśli sesja otworzyła się niżej,
  i dodatkowo 20 bps gorzej.
- Dywidendy po potrąceniu 15% podatku u źródła (stawka z formularzem W-8BEN).
- Spółka, która przez 5 sesji nie ma notowań, schodzi z konta po ostatniej cenie minus 1%. Jeśli
  wcześniej spadła o co najmniej 50% od szczytu z 63 sesji, zakładam upadłość i stratę 95%.

## Ryzyko

[`config/risk-policy-stocks.yaml`](../../config/risk-policy-stocks.yaml): kapitał 100 000 USD,
0,5% na transakcję, bez dźwigni, najwyżej 10% kapitału w jednej spółce (dwie klasy akcji liczą się
razem). Dzienna strata 5% zatrzymuje bota do następnego dnia, a obsunięcie 20% na stałe; w symulacji
nikt go nie wznawia. Właściciel zatwierdził te limity 23.12.2026 o 17:22 UTC, przed pierwszym
wynikiem.

W badaniach na Krakenie limit obsunięcia 10% zatrzymywał bota na początku okresu i raport nie
mówił potem nic o strategii. Portfel w całości z akcji miewa obsunięcia powyżej 10% nawet wtedy,
gdy działa, stąd 20%.

## Okresy

- **Rozbieg: 2016 r. i styczeń 2017 r.** Tylko do policzenia wskaźników, bez transakcji.
- **Badawczy: 1.02.2017–21.12.2025.** Ostatnia sesja to 19.12.2025.
- **Zamrożony: 22.12.2025–21.12.2026.** Program go nie pobiera, a backtest odmówi, gdyby takie dane
  dostał. Otwieramy go raz i tylko dla strategii, która spełni wszystkie kryteria.

Alpaca koryguje ceny wstecz o późniejsze splity i dywidendy, także te z okresu zamrożonego. Badanie
używa tylko zmian tej korekty w okresie badawczym, a nie jej poziomu, więc nic stamtąd nie wycieka.

## Kryteria

Ocenie podlega wariant bazowy każdej strategii, liczony na dziennych zwrotach całego konta.

| Kryterium | Próg |
| --- | --- |
| Deflated Sharpe Ratio | ≥ 0,95 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów strategii | < 0,25 |
| Liczba transakcji | ≥ 200 |
| Średni wynik transakcji w R po kosztach, dolna granica 95% (losowanie całych miesięcy) | > 0 |
| Zysk netto w drugiej połowie okresu, od 1.07.2021 | > 0 |
| Sharpe wyższy niż przy trzymaniu SPY w tym samym okresie | tak |

- **Do Deflated Sharpe Ratio wchodzi 91 prób:** 27 z tego badania i 64 z wcześniejszych.
- **SPY liczymy najkorzystniej, jak się da:** z całymi dywidendami i bez kosztów. Próg jest przez to
  trochę ostrzejszy.
- Sharpe obu stron bez odejmowania stopy wolnej od ryzyka, w roku 252 sesje.
- Zastrzeżenie do PBO z [badania koszyka](basket-study-2026-12.md#kryteria) obowiązuje i tutaj: przy
  bardzo podobnych wariantach PBO rośnie do 0,5 bez winy strategii. Progu to nie zmienia.

Potem, do pełnej bramki B2: dodatni wynik netto na okresie zamrożonym.

## Co wiem przed uruchomieniem

- Ogólny przebieg rynku: hossa z silną przewagą dużych spółek technologicznych, krach z marca 2020 r.,
  bessa 2022 r. i wzrosty do końca 2025 r. Trzymanie SPY miało w tym czasie wysoki Sharpe, więc
  ostatnie kryterium jest wymagające.
- Wszystkie trzy pomysły opisano na danych sprzed 2017 r. lub z nim zachodzących. Prawdziwym
  sprawdzianem jest dopiero okres zamrożony i konto paper.
- 91 prób podnosi próg Deflated Sharpe Ratio tak, że przeciętnie dobra strategia go nie przejdzie.
  To celowe.

## Wynik badania (24.12.2026)

**Żadna z trzech strategii nie spełnia wszystkich kryteriów.** Żadna nie idzie na konto paper jako
sprawdzona, a okres zamrożony zostaje nieotwarty. Pełny raport:
[`results/stocks-2026-12.md`](results/stocks-2026-12.md).

| Wariant bazowy | `stock_momentum` | `stock_pullback` | `stock_breakout` | Próg |
| --- | ---: | ---: | ---: | ---: |
| Deflated Sharpe Ratio | 0,05 | 0,00 | 0,10 | ≥ 0,95 |
| PBO | 0,43 | 0,60 | 0,33 | < 0,25 |
| Transakcje | 152 | 2071 | 360 | ≥ 200 |
| Średni wynik w R, dolna granica 95% | −0,17 | −0,06 | −0,03 | > 0 |
| Zysk netto od 1.07.2021 | 0 USD | 0 USD | −21 449 USD | > 0 |
| Sharpe roczny | 0,11 | −0,35 | 0,24 | > 0,85 (SPY) |
| Kapitał na końcu ze 100 000 USD | 105 584 | 82 618 | 120 153 | |
| Bot zatrzymany limitem obsunięcia | 10.12.2018 | 12.11.2018 | 19.01.2023 | |

Wnioski:

1. **Trzymanie SPY wygrało z każdym z 27 wariantów.** Dało średnio 14,9% rocznie i Sharpe 0,85, za
   cenę obsunięcia 34%. Najlepszy wariant miał Sharpe 0,42.
2. **Prawie wszystkie warianty zatrzymał limit obsunięcia 20%.** `stock_momentum` i
   `stock_pullback` nie handlowały przez ok. 80% okresu, więc o latach po 2018 r. (a w trzech
   wariantach po marcu 2020 r.) raport nic nie mówi.
3. **Kupowanie krótkich spadków nie ma przewagi.** Przed kosztami wyszło −715 USD na 2071
   transakcjach, a koszty dołożyły prawie 20 000 USD. Wszystkie dziewięć wariantów straciło.
4. **`stock_breakout` zarabiał najwięcej, ale nie dość pewnie.** Przedział ufności średniego
   wyniku obejmuje zero, a po połowie 2021 r. bot stracił 21 449 USD.

Limitów, wariantów ani progów po tym wyniku nie zmieniam. Każda kolejna próba to nowa karta i
następne próby doliczane do 91.
