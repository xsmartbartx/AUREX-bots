# Backtest: `time_series_momentum` 0.1.0

Wygenerowano 21.12.2026 22:21 UTC. Okres badawczy: 01.01.2017 do północy 21.12.2025 UTC. Karta strategii: `docs/strategies/time-series-momentum.md`.

**Strategia nie przechodzi bramki B2 na żadnym instrumencie, więc nie idzie do paper tradingu, a okres zamrożony zostaje nieotwarty.**

Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło na giełdę.

## Wynik wariantu bazowego

|  | BTC/USD | trzymanie BTC/USD | ETH/USD | trzymanie ETH/USD |
| --- | ---: | ---: | ---: | ---: |
| Kapitał na końcu (start 10 000 USD) | 11 216 USD | 896 309 USD | 14 344 USD | 3 606 019 USD |
| Zysk za cały okres | 12,2% | 8 863,1% | 43,4% | 35 960,2% |
| Największe obsunięcie | 9,0% | 83,6% | 15,0% | 94,1% |
| Sharpe roczny | 0,54 | 1,07 | 0,75 | 1,17 |
| Bot zatrzymany na stałe przez `risk` | nie | nie dotyczy | 07.05.2017 | nie dotyczy |
| Dni z pozycją | 52% | 100% | 4% | 100% |
| Orientacyjnie: cały kapitał w każdej transakcji | 2 627% | jak wyżej | 2 087% | jak wyżej |

Bot ryzykuje 0,25% kapitału na transakcję, więc angażuje tylko małą część pieniędzy, a reszta leży w gotówce. Dlatego kwoty zysku nie da się wprost porównać z trzymaniem za cały kapitał; do porównania służą Sharpe i ostatni wiersz. Ostatni wiersz to rachunek poza limitami `risk`, nie zalecenie.

## Kryteria

| Kryterium | Próg | BTC/USD | ETH/USD |
| --- | ---: | ---: | ---: |
| Deflated Sharpe Ratio | ≥ 0,95 | 0,63 ✗ | 0,97 ✓ |
| PBO (przeuczenie) | < 0,25 | 0,09 ✓ | 0,50 ✗ |
| Liczba transakcji | ≥ 200 | 22 ✗ | 1 ✗ |
| Średni wynik w R, dolna granica 95% | > 0 | -0,03 ✗ | brak ✗ |

Przetestowane warianty: 9 na instrument. Deflated Sharpe Ratio to prawdopodobieństwo, że strategia ma prawdziwą przewagę, po odjęciu szczęścia z tylu prób. PBO to szansa, że wariant najlepszy na jednej połowie danych wypada poniżej przeciętnej na drugiej. Przy kilku lub kilkunastu transakcjach obie miary mówią niewiele i mogą wypaść dobrze przypadkiem; dlatego jest osobny próg liczby transakcji.

## Skąd wziął się wynik

|  | BTC/USD | ETH/USD |
| --- | ---: | ---: |
| Zamknięte transakcje | 22 | 1 |
| Zyskowne | 36% | 100% |
| Średni zysk zyskownej (R) | 7,33 | 175,05 |
| Średnia strata stratnej (R) | -0,83 | brak |
| Średni wynik transakcji (R) | 2,14 | 175,05 |
| 95% przedział ufności tej średniej | od -0,03 do 4,87 | brak |
| Trzy najlepsze transakcje w sumie wyniku | 49,0 R z 47,0 R | 175,0 R z 175,0 R |
| Zamknięte przez stop-loss | 10 | 0 |
| Średni czas trzymania (dni) | 78 | 141 |
| Wynik zamkniętych przed kosztami | 1 300 USD | 4 384 USD |
| Wynik zamkniętych po kosztach | 1 216 USD | 4 344 USD |
| Koszty: opłaty + spread i poślizg | 81 + 2 USD | 38 + 2 USD |

1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).

## BTC/USD rok po roku

| Rok zamknięcia | Transakcje | Suma R | Wynik netto | Trzymanie BTC/USD |
| --- | ---: | ---: | ---: | ---: |
| 2017 | 2 | -2,0 | -50 USD | 1 332% |
| 2018 | 3 | 15,5 | 383 USD | -74% |
| 2019 | 2 | 1,5 | 39 USD | 94% |
| 2020 | 2 | -2,0 | -52 USD | 304% |
| 2021 | 3 | 17,0 | 436 USD | 59% |
| 2022 | 1 | -0,2 | -5 USD | -64% |
| 2023 | 3 | 0,2 | 5 USD | 156% |
| 2024 | 4 | 11,1 | 296 USD | 121% |
| 2025 | 2 | 5,9 | 164 USD | -6% |

## ETH/USD rok po roku

| Rok zamknięcia | Transakcje | Suma R | Wynik netto | Trzymanie ETH/USD |
| --- | ---: | ---: | ---: | ---: |
| 2017 | 1 | 175,0 | 4 344 USD | 9 023% |
| 2018 | 0 | 0,0 | 0 USD | -82% |
| 2019 | 0 | 0,0 | 0 USD | -2% |
| 2020 | 0 | 0,0 | 0 USD | 473% |
| 2021 | 0 | 0,0 | 0 USD | 399% |
| 2022 | 0 | 0,0 | 0 USD | -67% |
| 2023 | 0 | 0,0 | 0 USD | 91% |
| 2024 | 0 | 0,0 | 0 USD | 46% |
| 2025 | 0 | 0,0 | 0 USD | -12% |

## BTC/USD: wszystkie warianty

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Cały kapitał | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 15/45/90 dni, 2 ATR | 40 | 0,87 | 2,50 | 27,0% | 4,5% | 5 381% | nie |
| 15/45/90 dni, 3 ATR | 37 | 0,85 | 1,99 | 19,4% | 3,7% | 6 067% | nie |
| 15/45/90 dni, 4 ATR | 37 | 0,83 | 1,52 | 14,6% | 2,9% | 4 867% | nie |
| 30/90/180 dni, 2 ATR | 4 | 0,28 | 9,41 | 9,3% | 14,9% | 324% | 16.01.2018 |
| **30/90/180 dni, 3 ATR (bazowy)** | 22 | 0,54 | 2,14 | 12,2% | 9,0% | 2 627% | nie |
| 30/90/180 dni, 4 ATR | 9 | 0,19 | 1,69 | 3,7% | 9,9% | 110% | 10.05.2020 |
| 60/180/360 dni, 2 ATR | 9 | 0,27 | 4,38 | 9,7% | 12,2% | 80% | 19.05.2021 |
| 60/180/360 dni, 3 ATR | 6 | 0,27 | 5,04 | 7,5% | 9,5% | 110% | 22.06.2021 |
| 60/180/360 dni, 4 ATR | 12 | 0,36 | 2,89 | 8,8% | 7,8% | 333% | nie |

## ETH/USD: wszystkie warianty

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Cały kapitał | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 15/45/90 dni, 2 ATR | 1 | 0,76 | 201,70 | 49,6% | 15,4% | 2 291% | 07.05.2017 |
| 15/45/90 dni, 3 ATR | 1 | 0,60 | 118,74 | 29,3% | 15,9% | 1 940% | 15.06.2017 |
| 15/45/90 dni, 4 ATR | 1 | 0,49 | 80,33 | 19,9% | 15,1% | 1 712% | 25.06.2017 |
| 30/90/180 dni, 2 ATR | 2 | 0,78 | 138,50 | 69,1% | 16,7% | 2 021% | 07.05.2017 |
| **30/90/180 dni, 3 ATR (bazowy)** | 1 | 0,75 | 175,05 | 43,4% | 15,0% | 2 087% | 07.05.2017 |
| 30/90/180 dni, 4 ATR | 1 | 0,60 | 116,78 | 29,0% | 15,8% | 1 801% | 15.06.2017 |
| 60/180/360 dni, 2 ATR | 1 | 0,76 | 229,91 | 57,5% | 15,1% | 2 423% | 07.05.2017 |
| 60/180/360 dni, 3 ATR | 1 | 0,68 | 141,23 | 35,3% | 15,2% | 2 133% | 15.06.2017 |
| 60/180/360 dni, 4 ATR | 1 | 0,54 | 96,26 | 24,1% | 15,0% | 1 884% | 15.06.2017 |

## Przebieg symulacji

- BTC/USD: decyzji `risk` 34, w tym odrzuconych 0; zdarzeń kill switch 2; zleceń niewykonanych lub odrzuconych 0.
  - 2017-12-22 14:00: PAUSE_BOT, dzienna strata bota
  - 2018-01-16 22:00: PAUSE_BOT, dzienna strata bota
- ETH/USD: decyzji `risk` 2, w tym odrzuconych 0; zdarzeń kill switch 11; zleceń niewykonanych lub odrzuconych 0.
  - 2017-05-07 23:00: PAUSE_BOT, dzienna strata bota
  - 2017-05-07 23:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-05-07 23:00: PAUSE_BOT, obsunięcie bota
  - 2017-05-27 06:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-14 14:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-15 06:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-18 21:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-21 15:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-25 20:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-26 09:00: PAUSE_ACCOUNT, dzienna strata konta
  - 2017-06-26 09:00: FLATTEN, obsunięcie konta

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
| 2017-01-01 | 2017-01-05 | 967,50 | 882,90 | stop-loss | 3,84 | -25,12 | -1,00 |
| 2017-02-05 | 2017-03-18 | 1 029,40 | 929,70 | stop-loss | 3,50 | -25,05 | -1,00 |
| 2017-03-22 | 2018-02-06 | 1 110,00 | 6 843,80 | sygnał | 4,93 | 427,86 | 17,22 |
| 2018-03-02 | 2018-03-14 | 10 920,00 | 8 205,20 | stop-loss | 1,42 | -25,98 | -1,00 |
| 2018-05-03 | 2018-05-20 | 9 217,10 | 8 229,90 | sygnał | 2,35 | -18,54 | -0,72 |
| 2019-05-12 | 2019-09-22 | 7 207,90 | 9 980,00 | sygnał | 3,50 | 65,32 | 2,53 |
| 2019-10-28 | 2019-11-18 | 9 543,10 | 8 091,10 | stop-loss | 2,36 | -26,05 | -1,00 |
| 2020-02-14 | 2020-02-26 | 10 241,60 | 9 160,90 | stop-loss | 3,35 | -26,02 | -1,00 |
| 2020-05-08 | 2020-05-10 | 10 001,00 | 8 632,60 | stop-loss | 2,61 | -25,94 | -1,00 |
| 2020-05-20 | 2021-05-16 | 9 779,20 | 46 761,00 | sygnał | 6,05 | 476,11 | 18,45 |
| 2021-08-23 | 2021-09-09 | 49 293,40 | 46 064,30 | sygnał | 2,61 | -13,38 | -0,50 |
| 2021-10-16 | 2021-12-03 | 61 656,20 | 53 023,20 | stop-loss | 2,66 | -27,03 | -1,00 |
| 2022-03-30 | 2022-03-31 | 47 440,20 | 47 079,20 | sygnał | 3,59 | -5,26 | -0,20 |
| 2023-01-21 | 2023-03-09 | 22 682,10 | 20 764,10 | stop-loss | 4,23 | -26,98 | -1,00 |
| 2023-03-13 | 2023-06-16 | 22 157,50 | 25 577,00 | sygnał | 3,55 | 27,46 | 1,02 |
| 2023-06-21 | 2023-07-27 | 28 308,80 | 29 336,10 | sygnał | 3,95 | 4,61 | 0,17 |
| 2023-10-23 | 2024-06-17 | 29 987,30 | 66 630,00 | sygnał | 7,92 | 357,39 | 13,29 |
| 2024-07-20 | 2024-08-04 | 66 708,90 | 58 841,10 | stop-loss | 3,23 | -27,87 | -1,00 |
| 2024-08-09 | 2024-08-14 | 61 701,90 | 60 600,10 | sygnał | 2,63 | -5,52 | -0,20 |
| 2024-09-30 | 2024-10-02 | 65 610,00 | 60 024,10 | stop-loss | 4,33 | -27,81 | -1,00 |
| 2024-10-15 | 2025-02-20 | 66 025,50 | 96 625,70 | sygnał | 5,28 | 115,73 | 4,19 |
| 2025-05-07 | 2025-10-11 | 96 816,70 | 113 000,00 | sygnał | 5,76 | 48,32 | 1,73 |

## ETH/USD: transakcje

| Otwarcie | Zamknięcie | Wejście | Wyjście | Powód | Koszty | Netto (USD) | R |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2017-02-05 | 2017-06-26 | 11,34 | 250,20 | kill switch | 40,27 | 4 343,83 | 175,05 |
