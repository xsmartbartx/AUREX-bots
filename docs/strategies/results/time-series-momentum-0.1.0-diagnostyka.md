# Diagnostyka: `time_series_momentum` 0.1.0

Wygenerowano 21.12.2026 22:24 UTC. Okres badawczy: 01.01.2017 do północy 21.12.2025 UTC. Karta strategii: `docs/strategies/time-series-momentum.md`.

**To diagnostyka, a nie ocena strategii.** Ryzyko na transakcję zmniejszono tak, żeby limit obsunięcia nie zatrzymał bota w połowie okresu. Widać wtedy wszystkie sygnały, ale o bramce B2 decyduje wyłącznie badanie z właściwym ryzykiem.

Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło na giełdę.

## Wynik wariantu bazowego

|  | BTC/USD | trzymanie BTC/USD | ETH/USD | trzymanie ETH/USD |
| --- | ---: | ---: | ---: | ---: |
| Kapitał na końcu (start 10 000 USD) | 10 094 USD | 896 309 USD | 10 541 USD | 3 606 019 USD |
| Zysk za cały okres | 0,9% | 8 863,1% | 5,4% | 35 960,2% |
| Największe obsunięcie | 0,8% | 83,6% | 3,2% | 94,1% |
| Sharpe roczny | 0,51 | 1,07 | 0,58 | 1,17 |
| Bot zatrzymany na stałe przez `risk` | nie | nie dotyczy | nie | nie dotyczy |
| Dni z pozycją | 52% | 100% | 49% | 100% |
| Orientacyjnie: cały kapitał w każdej transakcji | 2 632% | jak wyżej | 34 624% | jak wyżej |

Bot ryzykuje 0,02% kapitału na transakcję, więc angażuje tylko małą część pieniędzy, a reszta leży w gotówce. Dlatego kwoty zysku nie da się wprost porównać z trzymaniem za cały kapitał; do porównania służą Sharpe i ostatni wiersz. Ostatni wiersz to rachunek poza limitami `risk`, nie zalecenie.

## Kryteria

| Kryterium | Próg | BTC/USD | ETH/USD |
| --- | ---: | ---: | ---: |
| Deflated Sharpe Ratio | ≥ 0,95 | 0,70 ✗ | 0,84 ✗ |
| PBO (przeuczenie) | < 0,25 | 0,22 ✓ | 0,22 ✓ |
| Liczba transakcji | ≥ 200 | 22 ✗ | 25 ✗ |
| Średni wynik w R, dolna granica 95% | > 0 | -0,03 ✗ | 0,05 ✓ |

Przetestowane warianty: 9 na instrument. Deflated Sharpe Ratio to prawdopodobieństwo, że strategia ma prawdziwą przewagę, po odjęciu szczęścia z tylu prób. PBO to szansa, że wariant najlepszy na jednej połowie danych wypada poniżej przeciętnej na drugiej. Przy kilku lub kilkunastu transakcjach obie miary mówią niewiele i mogą wypaść dobrze przypadkiem; dlatego jest osobny próg liczby transakcji.

## Skąd wziął się wynik

|  | BTC/USD | ETH/USD |
| --- | ---: | ---: |
| Zamknięte transakcje | 22 | 25 |
| Zyskowne | 36% | 36% |
| Średni zysk zyskownej (R) | 7,33 | 30,75 |
| Średnia strata stratnej (R) | -0,83 | -0,43 |
| Średni wynik transakcji (R) | 2,14 | 10,79 |
| 95% przedział ufności tej średniej | od -0,03 do 4,87 | od 0,05 do 29,73 |
| Trzy najlepsze transakcje w sumie wyniku | 49,0 R z 47,0 R | 268,0 R z 269,8 R |
| Zamknięte przez stop-loss | 10 | 3 |
| Średni czas trzymania (dni) | 78 | 64 |
| Wynik zamkniętych przed kosztami | 101 USD | 552 USD |
| Wynik zamkniętych po kosztach | 94 USD | 541 USD |
| Koszty: opłaty + spread i poślizg | 6 + 0 USD | 10 + 0 USD |

1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).

## BTC/USD rok po roku

| Rok zamknięcia | Transakcje | Suma R | Wynik netto | Trzymanie BTC/USD |
| --- | ---: | ---: | ---: | ---: |
| 2017 | 2 | -2,0 | -4 USD | 1 332% |
| 2018 | 3 | 15,5 | 31 USD | -74% |
| 2019 | 2 | 1,5 | 3 USD | 94% |
| 2020 | 2 | -2,0 | -4 USD | 304% |
| 2021 | 3 | 17,0 | 34 USD | 59% |
| 2022 | 1 | -0,2 | 0 USD | -64% |
| 2023 | 3 | 0,2 | 0 USD | 156% |
| 2024 | 4 | 11,1 | 22 USD | 121% |
| 2025 | 2 | 5,9 | 12 USD | -6% |

## ETH/USD rok po roku

| Rok zamknięcia | Transakcje | Suma R | Wynik netto | Trzymanie ETH/USD |
| --- | ---: | ---: | ---: | ---: |
| 2017 | 3 | 212,1 | 421 USD | 9 023% |
| 2018 | 2 | 4,4 | 9 USD | -82% |
| 2019 | 1 | 0,3 | 1 USD | -2% |
| 2020 | 3 | -1,3 | -3 USD | 473% |
| 2021 | 2 | 47,4 | 99 USD | 399% |
| 2022 | 1 | -0,1 | 0 USD | -67% |
| 2023 | 7 | 0,3 | 1 USD | 91% |
| 2024 | 4 | 6,8 | 14 USD | 46% |
| 2025 | 2 | -0,1 | 0 USD | -12% |

## BTC/USD: wszystkie warianty

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Cały kapitał | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 15/45/90 dni, 2 ATR | 40 | 0,83 | 2,50 | 2,0% | 0,4% | 5 376% | nie |
| 15/45/90 dni, 3 ATR | 37 | 0,82 | 1,99 | 1,5% | 0,3% | 6 064% | nie |
| 15/45/90 dni, 4 ATR | 37 | 0,81 | 1,52 | 1,1% | 0,2% | 4 887% | nie |
| 30/90/180 dni, 2 ATR | 27 | 0,44 | 2,87 | 1,6% | 1,7% | 2 125% | nie |
| **30/90/180 dni, 3 ATR (bazowy)** | 22 | 0,51 | 2,14 | 0,9% | 0,8% | 2 632% | nie |
| 30/90/180 dni, 4 ATR | 22 | 0,43 | 1,87 | 0,8% | 0,9% | 1 874% | nie |
| 60/180/360 dni, 2 ATR | 15 | 0,34 | 3,98 | 1,2% | 1,2% | 349% | nie |
| 60/180/360 dni, 3 ATR | 12 | 0,34 | 3,70 | 0,9% | 0,9% | 379% | nie |
| 60/180/360 dni, 4 ATR | 12 | 0,33 | 2,89 | 0,7% | 0,7% | 334% | nie |

## ETH/USD: wszystkie warianty

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Cały kapitał | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 15/45/90 dni, 2 ATR | 40 | 0,57 | 5,40 | 4,3% | 3,0% | 43 176% | nie |
| 15/45/90 dni, 3 ATR | 37 | 0,56 | 4,05 | 3,0% | 2,1% | 38 954% | nie |
| 15/45/90 dni, 4 ATR | 37 | 0,56 | 3,11 | 2,3% | 1,7% | 38 100% | nie |
| 30/90/180 dni, 2 ATR | 26 | 0,58 | 15,36 | 8,1% | 4,7% | 38 861% | nie |
| **30/90/180 dni, 3 ATR (bazowy)** | 25 | 0,58 | 10,79 | 5,4% | 3,2% | 34 624% | nie |
| 30/90/180 dni, 4 ATR | 24 | 0,58 | 8,71 | 4,2% | 2,5% | 41 684% | nie |
| 60/180/360 dni, 2 ATR | 1 | 0,22 | 336,93 | 6,7% | 14,8% | 3 551% | 05.02.2018 |
| 60/180/360 dni, 3 ATR | 1 | 0,24 | 292,84 | 5,9% | 11,1% | 4 424% | 18.03.2018 |
| 60/180/360 dni, 4 ATR | 11 | 0,27 | 23,97 | 5,3% | 8,9% | 38 069% | nie |

## Przebieg symulacji

- BTC/USD: decyzji `risk` 34, w tym odrzuconych 0; zdarzeń kill switch 0; zleceń niewykonanych lub odrzuconych 0.
- ETH/USD: decyzji `risk` 48, w tym odrzuconych 0; zdarzeń kill switch 0; zleceń niewykonanych lub odrzuconych 1.
  - niewykonane ax0707cdb90e94c7c4f8bd17556efa10: buy 0.06342930 po 212.92, złożone 2020-02-07T00:00:00+00:00

## Założenia i ograniczenia

- Każde wykonanie jako taker, opłata 0,80% z cennika sprawdzonego 21.12.2026, także dla lat, gdy opłaty były niższe.
- Zlecenie z północy wykonuje się po 500 ms po cenie otwarcia doby. Stop-loss wykonuje się po cenie aktywacji, a przy luce po cenie otwarcia.
- Limity strat i obsunięcia są sprawdzane co godzinę. Po trwałej pauzie lub kill switchu poziomu 3 bot nie handluje do końca okresu, bo w symulacji nikt go nie wznawia.
- Spread zmierzono raz, w spokojnym rynku; poślizg to założenie. Oba trzeba skalibrować w paper tradingu.
- Wewnątrz godziny nie wiadomo, czy najpierw był dołek, czy szczyt; silnik zgaduje kolejność z kształtu świecy.
- Zasady handlu (krok ceny, minimum zlecenia) są dzisiejsze, a nie historyczne.
- Gotówka nie zarabia odsetek. Podatków nie uwzględniono.
- Wybór BTC i ETH to wiedza po fakcie: to monety, które przetrwały i urosły.

## Odtworzenie

- NautilusTrader 1.231.0, polityka ryzyka 1.0.0, ziarno losowania 20261221.
- Dane BTC/USD: 4447 świec dziennych i 96120 godzinowych, odcisk `5309a0fe9b90187d`.
- Dane ETH/USD: 3783 świec dziennych i 87428 godzinowych, odcisk `6fd38bfd61e48eac`.

## BTC/USD: transakcje

| Otwarcie | Zamknięcie | Wejście | Wyjście | Powód | Koszty | Netto (USD) | R |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2017-01-01 | 2017-01-05 | 967,50 | 882,90 | stop-loss | 0,31 | -2,01 | -1,01 |
| 2017-02-05 | 2017-03-18 | 1 029,40 | 929,70 | stop-loss | 0,28 | -2,01 | -1,00 |
| 2017-03-22 | 2018-02-06 | 1 110,00 | 6 843,80 | sygnał | 0,40 | 34,38 | 17,22 |
| 2018-03-02 | 2018-03-14 | 10 920,00 | 8 205,20 | stop-loss | 0,11 | -2,01 | -1,00 |
| 2018-05-03 | 2018-05-20 | 9 217,10 | 8 229,90 | sygnał | 0,19 | -1,44 | -0,72 |
| 2019-05-12 | 2019-09-22 | 7 207,90 | 9 980,00 | sygnał | 0,27 | 5,07 | 2,53 |
| 2019-10-28 | 2019-11-18 | 9 543,10 | 8 091,10 | stop-loss | 0,18 | -2,01 | -1,00 |
| 2020-02-14 | 2020-02-26 | 10 241,60 | 9 160,90 | stop-loss | 0,26 | -2,01 | -1,00 |
| 2020-05-08 | 2020-05-10 | 10 001,00 | 8 632,60 | stop-loss | 0,20 | -2,01 | -1,00 |
| 2020-05-20 | 2021-05-16 | 9 779,20 | 46 761,00 | sygnał | 0,47 | 37,00 | 18,45 |
| 2021-08-23 | 2021-09-09 | 49 293,40 | 46 064,30 | sygnał | 0,19 | -0,99 | -0,49 |
| 2021-10-16 | 2021-12-03 | 61 656,20 | 53 023,20 | stop-loss | 0,20 | -2,02 | -1,00 |
| 2022-03-30 | 2022-03-31 | 47 440,20 | 47 079,20 | sygnał | 0,26 | -0,38 | -0,19 |
| 2023-01-21 | 2023-03-09 | 22 682,10 | 20 764,10 | stop-loss | 0,32 | -2,02 | -1,01 |
| 2023-03-13 | 2023-06-16 | 22 157,50 | 25 577,00 | sygnał | 0,26 | 2,07 | 1,03 |
| 2023-06-21 | 2023-07-27 | 28 308,80 | 29 336,10 | sygnał | 0,29 | 0,35 | 0,17 |
| 2023-10-23 | 2024-06-17 | 29 987,30 | 66 630,00 | sygnał | 0,59 | 26,74 | 13,29 |
| 2024-07-20 | 2024-08-04 | 66 708,90 | 58 841,10 | stop-loss | 0,23 | -2,02 | -1,00 |
| 2024-08-09 | 2024-08-14 | 61 701,90 | 60 600,10 | sygnał | 0,19 | -0,40 | -0,20 |
| 2024-09-30 | 2024-10-02 | 65 610,00 | 60 024,10 | stop-loss | 0,31 | -2,02 | -1,00 |
| 2024-10-15 | 2025-02-20 | 66 025,50 | 96 625,70 | sygnał | 0,39 | 8,44 | 4,19 |
| 2025-05-07 | 2025-10-11 | 96 816,70 | 113 000,00 | sygnał | 0,41 | 3,50 | 1,73 |

## ETH/USD: transakcje

| Otwarcie | Zamknięcie | Wejście | Wyjście | Powód | Koszty | Netto (USD) | R |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2017-02-05 | 2017-09-11 | 11,34 | 301,54 | sygnał | 3,83 | 422,28 | 212,72 |
| 2017-10-12 | 2017-11-08 | 303,00 | 292,06 | sygnał | 0,21 | -0,68 | -0,33 |
| 2017-11-09 | 2017-11-11 | 308,03 | 297,11 | sygnał | 0,22 | -0,70 | -0,34 |
| 2017-11-12 | 2018-03-15 | 313,61 | 610,50 | sygnał | 0,30 | 11,21 | 5,38 |
| 2018-05-07 | 2018-05-23 | 788,34 | 618,94 | stop-loss | 0,14 | -2,09 | -1,00 |
| 2019-05-14 | 2019-08-13 | 195,99 | 211,19 | sygnał | 0,18 | 0,62 | 0,30 |
| 2020-02-08 | 2020-03-09 | 222,86 | 193,53 | stop-loss | 0,22 | -2,09 | -1,00 |
| 2020-04-17 | 2020-04-18 | 172,69 | 170,91 | sygnał | 0,16 | -0,26 | -0,12 |
| 2020-04-19 | 2020-05-12 | 187,65 | 185,81 | sygnał | 0,16 | -0,26 | -0,12 |
| 2020-05-30 | 2021-07-02 | 220,64 | 2 108,65 | sygnał | 1,05 | 100,86 | 48,37 |
| 2021-08-16 | 2021-09-21 | 3 311,04 | 2 692,74 | stop-loss | 0,16 | -2,11 | -1,00 |
| 2021-10-08 | 2022-01-06 | 3 587,98 | 3 538,96 | sygnał | 0,16 | -0,29 | -0,14 |
| 2023-01-10 | 2023-01-25 | 1 320,55 | 1 555,63 | sygnał | 0,48 | 4,24 | 2,01 |
| 2023-01-30 | 2023-01-31 | 1 645,20 | 1 567,19 | sygnał | 0,21 | -0,83 | -0,39 |
| 2023-02-16 | 2023-03-04 | 1 675,76 | 1 569,65 | sygnał | 0,23 | -1,15 | -0,54 |
| 2023-03-13 | 2023-06-15 | 1 591,57 | 1 650,37 | sygnał | 0,25 | 0,29 | 0,14 |
| 2023-06-22 | 2023-07-07 | 1 888,72 | 1 846,68 | sygnał | 0,29 | -0,68 | -0,32 |
| 2023-07-08 | 2023-07-25 | 1 869,53 | 1 849,94 | sygnał | 0,30 | -0,49 | -0,23 |
| 2023-07-30 | 2023-08-01 | 1 881,15 | 1 855,92 | sygnał | 0,39 | -0,70 | -0,33 |
| 2023-11-05 | 2024-06-24 | 1 857,35 | 3 418,35 | sygnał | 0,42 | 14,49 | 6,89 |
| 2024-07-21 | 2024-07-28 | 3 518,01 | 3 249,23 | sygnał | 0,23 | -1,36 | -0,65 |
| 2024-11-09 | 2024-12-22 | 2 962,95 | 3 337,39 | sygnał | 0,26 | 1,63 | 0,77 |
| 2024-12-24 | 2024-12-28 | 3 417,84 | 3 327,94 | sygnał | 0,16 | -0,41 | -0,19 |
| 2025-01-22 | 2025-01-23 | 3 327,15 | 3 239,35 | sygnał | 0,18 | -0,47 | -0,22 |
| 2025-07-18 | 2025-11-04 | 3 479,33 | 3 601,99 | sygnał | 0,27 | 0,29 | 0,14 |
