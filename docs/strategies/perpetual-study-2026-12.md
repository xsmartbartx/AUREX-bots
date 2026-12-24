# Trend i powrót do średniej na perpetualach (grudzień 2026)

> **Zapisane 22.12.2026 przed pobraniem cen kontraktów i przed pierwszym uruchomieniem
> któregokolwiek z tych backtestów** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Reguł, wariantów i kryteriów nie
> zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i kolejne próby
> doliczane do Deflated Sharpe Ratio.

Na spocie obie rodziny odpadły ([badanie na koszyku](basket-study-2026-12.md)). Powrót do średniej
zarobił 431 USD przed kosztami i stracił po nich, a trend mógł tylko czekać w gotówce, gdy rynek
spadał. Kontrakty perpetual mają opłatę 0,05% zamiast 0,80% i pozwalają zarabiać na spadkach. To
badanie sprawdza na historii, czy to wystarcza.

**Tylko historia, bez handlu.** Handel perpetualami wymaga osobnej decyzji właściciela
([ADR-B05](../adr/ADR-B05-pierwszy-rynek-i-gielda.md)).

## Hipotezy

| Strategia | Hipoteza | Co jest nowe |
| --- | --- | --- |
| `donchian_long_short` 0.1.0 | Moneta, która zamyka dzień najwyżej albo najniżej od kilkudziesięciu dni, częściej idzie dalej w tę samą stronę, niż zawraca | pozycje krótkie na nowych dołkach |
| `reversion_long_short` 0.1.0 | Na rynku bez trendu gwałtowny ruch jest częściej chwilowym brakiem drugiej strony niż nową informacją, więc cena wraca do średniej | pozycje krótkie po gwałtownym wzroście |

**Dlaczego może nie działać.**

- Spadki na kryptowalutach są gwałtowne, ale przerywane ostrymi odbiciami. Stop-loss krótkiej
  pozycji łatwo wtedy trafić.
- Strata na krótkiej pozycji nie ma górnej granicy: cena może urosnąć kilka razy w ciągu dni.
- Długie pozycje przez większość czasu płacą finansowanie, a trend trzyma je tygodniami.
- Opłata jest 16 razy niższa, ale **cały koszt tylko ok. 4 razy**, bo spread i poślizg zostają.
  Wejście i wyjście z mniejszej monety to ok. 0,5% wartości pozycji zamiast ponad 2%.

## Reguły

Decyzja raz na dobę, po zamknięciu świecy dziennej o 00:00 UTC. Reguły krótkiej pozycji są
lustrzanym odbiciem długiej, bez osobnego dostrajania.

| `donchian_long_short` | Wartość bazowa |
| --- | --- |
| Wejście długie / krótkie | zamknięcie wyższe / niższe niż wszystkie z 50 poprzednich dni |
| Wyjście z długiej / krótkiej | zamknięcie niższe / wyższe niż wszystkie z 25 poprzednich dni (zawsze połowa kanału wejścia) |
| Stop-loss | 3 × ATR(20 dni) od zamknięcia z dnia decyzji, stały, po stronie giełdy |
| Odwrócenie pozycji | nigdy tego samego dnia; po wyjściu potrzebny jest nowy sygnał |

| `reversion_long_short` | Wartość bazowa |
| --- | --- |
| Reżim boczny | współczynnik efektywności z 60 dni najwyżej 0,10 |
| Wejście długie / krótkie | reżim boczny i zamknięcie co najmniej 2 odchylenia standardowe poniżej / powyżej średniej z 20 dni |
| Wyjście | zamknięcie po drugiej stronie średniej z 20 dni albo 10 dni od wejścia |
| Stop-loss | 3 × ATR(20 dni) od zamknięcia z dnia decyzji, stały, po stronie giełdy |
| Po stop-lossie | wejście dopiero po powrocie ceny do średniej |

**Warianty zgłoszone z góry**, po dziewięć, te same co na spocie: kanał wejścia {20; 50; 100} dni ×
stop {2; 3; 4} ATR oraz próg wejścia {1,5; 2; 2,5} odchylenia × stop {2; 3; 4} ATR.

## Koszyk

- Kandydaci to 470 kontraktów `PF_` z oficjalnego archiwum stawek finansowania Krakena, **w tym 313,
  których giełda dziś nie notuje**. API świec oddaje historię także dla nich.
- Bez walut, stablecoinów, złota, akcji, indeksów i kursu ETH do BTC. Lista jest w
  [`config/research/perpetuals-2026-12.yaml`](../../config/research/perpetuals-2026-12.yaml).
- Skład ustalany pierwszego dnia miesiąca z danych sprzed tego dnia: najwyżej 20 kontraktów o
  najwyższym średnim obrocie z 90 dni, nie niższym niż 1 mln USD dziennie, z obrotem w co najmniej
  80 z tych 90 dni.
- Kontrakt, który wypadł z koszyka, jest prowadzony do zwykłego wyjścia. Po trzech dniach bez
  transakcji pozycja jest zamykana po ostatniej cenie z potrąceniem 10%, na niekorzyść bota.

Skład policzyłem z samych obrotów. W pierwszych 18 miesiącach warunki spełnia od 3 do 10
kontraktów, a pełna dwudziestka zaczyna się w kwietniu 2024 r. Przez cały okres przewijają się 44
kontrakty. Ich zwrotów przed zapisaniem karty nie oglądałem.

## Dane, wykonanie i koszty

- **Ceny to świece 1 h ceny rozliczeniowej (`mark`), a obrót to świece transakcji (`trade`).** Cena
  rozliczeniowa trzyma się środka rynku. Ostatnia transakcja na mniej płynnym kontrakcie bywa stara
  albo po jednej stronie spreadu, a strategia powrotu do średniej brałaby taki szum za okazję.
- Godzina bez transakcji nie pozwala ani wejść, ani wyjść, a decyzję tuż po niej odrzuca `risk`.
- Wykonanie po cenie z początku godziny, w której zapada decyzja. Do tego: opłata taker 0,05%, na BTC
  i ETH 2 + 3 punkty bazowe spreadu i poślizgu, na pozostałych 10 + 10, i wpływ zależny od obrotu.
- Stop-loss uruchamia cena rozliczeniowa. Wykonanie po cenie aktywacji albo po gorszej cenie z
  początku godziny, i jeszcze 0,5% gorzej.
- **Finansowanie co godzinę** z oficjalnych stawek: długa pozycja płaci dodatnią stawkę, krótka ją
  dostaje. Brakująca stawka liczy się jako zero, a raport podaje, ile było takich godzin.
- Historyczne stawki mają inny mnożnik niż dzisiejsze. Na BTC finansowanie przy tej samej premii jest
  dziś ok. trzy razy większe niż od września 2022 do końca okresu badawczego
  ([ustalenia o danych](funding-carry.md)).
- Założenie: kontrakty były w tym czasie dostępne. Klient z Polski mógł nimi handlować na Krakenie
  dopiero w ostatniej części okresu, więc to sprawdzian strategii, a nie odtworzenie konta.

## Kontrola danych

Dopisane 22.12.2026 po pobraniu danych, a przed uruchomieniem badania. Reguły i progi się nie zmieniły.

- 44 kontrakty, 1 053 666 świec godzinowych, ostatnia z 20.12.2025 23:00 UTC. Okres zamrożony nie
  został pobrany.
- Luka w cenach jest jedna: FET nie był notowany od 7.06.2024 do 28.11.2024. Obsługuje ją reguła
  „trzy dni bez transakcji”, tak samo jak wycofanie RNDR (26.07.2024), MATIC (30.08.2024) i FTM
  (10.01.2025).
- W 82 635 godzinach (8%) nie było transakcji, głównie zanim kontrakt trafił do koszyka.
- Stawek finansowania brakuje po wycofaniu kontraktu i w siedmiu godzinach 2025 r., wspólnych dla
  wszystkich kontraktów.
- Obrót ze świec godzinowych zgadza się z dziennym co do sztuki. Zamknięcie doby według ceny
  rozliczeniowej różni się od ostatniej transakcji o 0,06% (mediana), a w 1% dni o ponad 1,4%.
- Największe różnice, do 16%, są w dni załamań, np. 16.12.2022 i 10.10.2025. W sprawdzonych
  przypadkach (CRV, FIL, DOT) cena rozliczeniowa była wtedy blisko ceny spot, a odstawała ostatnia
  transakcja.

## Ryzyko

Obowiązuje [polityka ryzyka v1](../risk-policy.md):

- **0,10% kapitału na transakcję** zamiast 0,25%. Na spocie przy 0,25% limit obsunięcia zatrzymał
  trend w pierwszej bessie, a przy 0,05% obsunięcie sięgało 4–5%. Wartość ustalam z góry i jej nie
  dostrajam. Zyski w dolarach będą przez to małe; o jakości strategii mówi Sharpe.
- Suma wartości pozycji długich i krótkich przy wejściu nie przekracza 25% kapitału, a przy 30%
  pozycje są przycinane. Długa i krótka się nie znoszą. Dźwigni w sensie pożyczania nie ma, więc
  likwidacja w tej symulacji nie grozi i jej nie liczymy.
- Limity strat i obsunięcia sprawdzane co godzinę. Bota zatrzymanego limitem obsunięcia nikt w
  symulacji nie wznawia.

## Okresy

- **Badawczy: 1.07.2022–20.12.2025.** Kontrakty ruszyły 22.03.2022, a koszyk potrzebuje 90 dni
  obrotów.
- **Zamrożony: 21.12.2025–20.12.2026.** Tych danych nie pobieram. Otwieramy go raz i tylko dla
  strategii, która spełni wszystkie kryteria poniżej.

## Kryteria

Ocenie podlega wariant bazowy każdej strategii, liczony na dziennych zwrotach całego koszyka. Progi
są te same co na spocie.

| Kryterium | Próg |
| --- | --- |
| Deflated Sharpe Ratio, 64 próby (18 z tego badania, 46 z wcześniejszych) | ≥ 0,95 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) wśród 9 wariantów strategii | < 0,25 |
| Liczba transakcji | ≥ 200 |
| Średni wynik transakcji w R po kosztach i finansowaniu, dolna granica 95% (losowanie całych miesięcy) | > 0 |
| Zysk netto w drugiej połowie okresu (od 1.04.2024) | > 0 |

Potem, do pełnej bramki B2: dodatni wynik netto na okresie zamrożonym. Zastrzeżenie do PBO z
[poprzedniej karty](basket-study-2026-12.md#kryteria) obowiązuje bez zmian.

**To badanie trudno zaliczyć i wiem o tym z góry.** Ma 3,5 roku danych i 64 próby. Zależnie od
rozrzutu wyników między wariantami próg Deflated Sharpe Ratio wymaga rocznego Sharpe od ok. 1,4 do
ok. 2,1. Trend na spocie miał 0,3–0,8. Najbardziej prawdopodobny wynik to więc „nie przechodzi”,
także wtedy, gdy sygnał istnieje, ale jest słaby. Progu z tego powodu nie obniżam. Raport pokaże
osobno wynik przed kosztami, koszty, finansowanie i każdy kierunek pozycji, żeby było wiadomo, skąd
wziął się wynik.

## Co wiem przed uruchomieniem

- Wyniki obu strategii na spocie za lata 2017–2025, tylko dla pozycji długich. **Strona długa jest
  więc w dużej części już obejrzana.** Nowe są pozycje krótkie, koszty i finansowanie.
- Ogólny przebieg rynku: koniec bessy w 2022 r., hossa 2023–2024, zmienny rok 2025.
- Średnie finansowanie BTC i ETH z [poprzedniego badania](funding-carry.md): dodatnie, kilka procent
  rocznie. Stawek pozostałych kontraktów nie oglądałem.

## Wynik badania (22.12.2026)

**Żadna z dwóch strategii nie spełnia kryteriów.** Żadna nie idzie do paper tradingu, a okres
zamrożony zostaje nieotwarty. Pełny raport:
[`results/perpetuals-2026-12.md`](results/perpetuals-2026-12.md).

| Wariant bazowy | `donchian_long_short` | `reversion_long_short` | Próg |
| --- | ---: | ---: | ---: |
| Deflated Sharpe Ratio | 0,32 | 0,15 | ≥ 0,95 |
| PBO | 0,57 | 0,85 | < 0,25 |
| Transakcje | 327 | 357 | ≥ 200 |
| Średni wynik w R, dolna granica 95% | −0,22 | −0,13 | > 0 |
| Zysk netto od 1.04.2024 | −12 USD | 33 USD | > 0 |

Kapitał 10 000 USD po 3,5 roku: trend 10 325 USD (0,9% rocznie, Sharpe 0,21), powrót do średniej
9 963 USD.

Wnioski:

1. **Powrotu do średniej nie zatrzymały koszty, tylko brak przewagi.** Na 357 transakcjach zarobił
   23 USD przed kosztami. Nawet darmowy handel nic by tu nie zmienił. Razem z wynikiem na spocie to
   wystarczy, żeby tę rodzinę zamknąć.
2. **Trend zarobił tylko na długich pozycjach, a finansowanie zjadło większość zysku.** Zamknięte
   transakcje dały 426 USD przed kosztami. Opłaty, spread i poślizg zabrały 83 USD, a finansowanie
   260 USD.
3. **Pozycje krótkie nie pomogły.** W trendzie straciły 306 USD na zamkniętych transakcjach. Na
   koniec okresu 20 krótkich pozycji z jesieni 2025 r. było 241 USD na plusie na papierze, czyli
   razem strona krótka jest nadal pod kreską.
4. **Wynik trendu wisi na kilku transakcjach.** Pięć najlepszych dało 53,6 R, a wszystkie razem 9,2 R.
5. **Koszty spadły zgodnie z założeniem**: wejście i wyjście kosztowało średnio 0,47% wartości
   pozycji zamiast ok. 2% na spocie. To nie wystarczyło.
6. Trzymanie BTC miało w tym okresie Sharpe 1,12 (bez finansowania), za cenę obsunięcia 35%.

Statystyki w R obejmują tylko transakcje zamknięte, więc nie ma w nich 20 otwartych pozycji. Kapitał,
Sharpe, DSR, PBO i zysk od 1.04.2024 je uwzględniają, a na tych miarach trend też nie przechodzi.

**Sprawdzenie niezależne.** Osobny skrypt, bez kodu projektu, odtworzył ze świec i stawek sygnał,
cenę, stop-loss, koszt i finansowanie każdej z 684 transakcji oraz skład koszyka. Wszystkie się
zgadzają. Trzy sygnały nie skończyły się wejściem (MATIC dwa razy, RUNE raz): odrzucił je `risk`, bo
w ostatniej godzinie nie było transakcji.

**Przebieg.** Pierwsze uruchomienie przerwał błąd w punkcie odniesienia „Trzymanie koszyka”: nie
umiał sprzedać kontraktu wycofanego ponad miesiąc wcześniej. Nie pokazało żadnego wyniku. Poprawka
stosuje tam to samo potrącenie 10% co u bota i nie dotyka strategii.

**Skutek dla następnych badań.** Wszystkie rodziny strategii z planu, czyli trend, powrót do
średniej, wybicie i finansowanie, są sprawdzone i żadna nie przeszła. Kolejne badanie na tej samej
historii dolicza już 64 próby. Do sprawdzenia zostały zewnętrzne sygnały (F4), które przejdą te same
bramki.
