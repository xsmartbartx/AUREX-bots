# Diagnostyka strategii na koszyku par

Wygenerowano 22.12.2026 10:07 UTC. Okres badawczy: 01.01.2017 do północy 21.12.2025 UTC. Karta badania: `docs/strategies/basket-study-2026-12.md`.

**To diagnostyka, a nie ocena strategii.** Ryzyko na transakcję zmniejszono tak, żeby limity strat nie zatrzymały bota i było widać sam sygnał na całym okresie. O przejściu bramki decyduje raport z badania, a wnioski stąd to kolejne próby, które trzeba doliczyć do Deflated Sharpe Ratio następnej wersji.

Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło na giełdę.

## Kryteria

| Kryterium | Próg | `donchian_trend` | `squeeze_breakout` | `range_reversion` |
| --- | ---: | ---: | ---: | ---: |
| Deflated Sharpe Ratio | ≥ 0,95 | 0,07 ✗ | 0,09 ✗ | 0,00 ✗ |
| PBO (przeuczenie) | < 0,25 | 0,01 ✓ | 0,15 ✓ | 0,13 ✓ |
| Liczba transakcji | ≥ 200 | 292 ✓ | 314 ✓ | 290 ✓ |
| Średni wynik w R, dolna granica 95% | > 0 | 0,10 ✓ | -0,06 ✗ | -0,13 ✗ |
| Zysk netto od 01.07.2021 (USD) | > 0 | 222 ✓ | 119 ✓ | -66 ✗ |

Deflated Sharpe Ratio liczy 36 prób: 27 z tego badania i 9 z wcześniejszych. Przedział ufności losuje całe miesiące, bo monety rosną i spadają razem. PBO przy wyborze najlepszego wariantu spośród wszystkich strategii naraz: 0,02.

## Wynik wariantów bazowych

|  | Kapitał na końcu (start 10 000) | Średnio rocznie | Największe obsunięcie | Sharpe roczny | W monetach średnio / najwięcej | Zatrzymany przez `risk` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `donchian_trend` | 10 872 USD | 0,9% | 4,9% | 0,48 | 1% / 9% | nie |
| `squeeze_breakout` | 10 899 USD | 1,0% | 3,6% | 0,53 | 1% / 9% | nie |
| `range_reversion` | 9 952 USD | -0,1% | 1,2% | -0,19 | 0% / 2% | nie |
| Trzymanie BTC | 894 956 USD | 65,1% | 83,5% | 1,07 | ok. 100% | nie dotyczy |
| Trzymanie koszyka | 101 540 USD | 29,5% | 91,1% | 0,74 | ok. 100% | nie dotyczy |

Bot ryzykuje 0,05% kapitału na transakcję, a limit ekspozycji to 25% kapitału, więc większość pieniędzy leży w gotówce. Do porównania z trzymaniem monet służy Sharpe, a nie kwota zysku.

## Skąd wziął się wynik

|  | `donchian_trend` | `squeeze_breakout` | `range_reversion` |
| --- | ---: | ---: | ---: |
| Zamknięte transakcje | 292 | 314 | 290 |
| Zyskowne | 36% | 29% | 51% |
| Średni zysk zyskownej (R) | 3,11 | 4,00 | 0,37 |
| Średnia strata stratnej (R) | -0,84 | -0,86 | -0,44 |
| Średni wynik transakcji (R) | 0,58 | 0,56 | -0,03 |
| 95% przedział ufności tej średniej | od 0,10 do 1,12 | od -0,06 do 1,45 | od -0,13 do 0,07 |
| 5 najlepszych transakcji w sumie wyniku | 77,3 R z 169,4 R | 138,3 R z 176,3 R | 9,3 R z -9,2 R |
| Zamknięte przez stop-loss | 40% | 52% | 12% |
| Średni czas trzymania (dni) | 33,84 | 20,38 | 8,01 |
| Wynik zamkniętych przed kosztami | 1 051 USD | 1 189 USD | 79 USD |
| Wynik zamkniętych po kosztach | 870 USD | 899 USD | -46 USD |
| Koszty: opłaty + spread i poślizg | 152 + 29 USD | 243 + 46 USD | 105 + 21 USD |
| Przycięcia pozycji | 0 | 0 | 0 |
| Wejścia niewykonane, bo cena uciekła | 0 | 0 | 0 |

1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).

- `donchian_trend`: zysk na 19 z 36 monet. Najwięcej R: BTC 52,4, ETH 31,1, ADA 29,6, BCH 16,1, DOGE 14,7. Najmniej: EOS -2,1, TAO -2,8, ZEC -2,9, AVAX -3,6, XLM -6,8.
- `squeeze_breakout`: zysk na 14 z 37 monet. Najwięcej R: BTC 80,2, ETH 44,1, DOGE 27,9, LTC 20,9, ADA 19,7. Najmniej: SOL -3,5, EOS -3,6, XLM -4,6, XRP -4,6, BCH -5,8.
- `range_reversion`: zysk na 12 z 30 monet. Najwięcej R: XRP 3,0, AAVE 2,7, LINK 2,2, BCH 1,9, ETH 1,3. Najmniej: LTC -1,2, BTC -2,4, MATIC -3,2, DOGE -3,5, ADA -3,7.

## Rok po roku

| Rok | `donchian_trend` | `squeeze_breakout` | `range_reversion` | Trzymanie BTC | Trzymanie koszyka |
| --- | ---: | ---: | ---: | ---: | ---: |
| 2017 | 3,1% | 3,0% | 0,0% | 1 330,4% | 2 363,6% |
| 2018 | -1,4% | -1,7% | -0,1% | -73,6% | -83,9% |
| 2019 | 0,7% | 0,3% | -0,1% | 93,9% | -3,9% |
| 2020 | 1,8% | 2,5% | 0,2% | 303,5% | 168,3% |
| 2021 | 1,9% | 3,7% | 0,2% | 59,3% | 238,8% |
| 2022 | -1,2% | -1,9% | -0,5% | -64,2% | -74,0% |
| 2023 | 2,3% | 1,5% | -0,1% | 155,5% | 103,9% |
| 2024 | 2,2% | 2,2% | -0,1% | 121,0% | 27,6% |
| 2025 | -0,7% | -0,8% | 0,0% | -5,4% | -56,7% |

## Wszystkie warianty

### `donchian_trend` 0.1.0

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| entry_days = 20, stop_atr = 2 | 694 | 0,74 | 0,43 | 15,7% | 4,3% | nie |
| entry_days = 20, stop_atr = 3 | 638 | 0,78 | 0,35 | 11,6% | 2,8% | nie |
| entry_days = 20, stop_atr = 4 | 603 | 0,82 | 0,29 | 9,1% | 2,3% | nie |
| entry_days = 50, stop_atr = 2 | 343 | 0,50 | 0,67 | 12,0% | 5,5% | nie |
| **entry_days = 50, stop_atr = 3 (bazowy)** | 292 | 0,48 | 0,58 | 8,7% | 4,9% | nie |
| entry_days = 50, stop_atr = 4 | 261 | 0,54 | 0,59 | 7,9% | 4,0% | nie |
| entry_days = 100, stop_atr = 2 | 199 | 0,30 | 0,85 | 8,6% | 8,8% | nie |
| entry_days = 100, stop_atr = 3 | 153 | 0,33 | 0,93 | 7,3% | 7,0% | nie |
| entry_days = 100, stop_atr = 4 | 135 | 0,33 | 0,85 | 5,8% | 5,7% | nie |

### `squeeze_breakout` 0.1.0

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| squeeze_quantile = 0,15, stop_atr = 1,5 | 241 | 0,27 | 0,30 | 3,5% | 3,7% | nie |
| squeeze_quantile = 0,15, stop_atr = 2 | 235 | 0,37 | 0,39 | 4,6% | 3,3% | nie |
| squeeze_quantile = 0,15, stop_atr = 3 | 216 | 0,37 | 0,32 | 3,4% | 2,1% | nie |
| squeeze_quantile = 0,25, stop_atr = 1,5 | 329 | 0,50 | 0,58 | 9,7% | 4,2% | nie |
| **squeeze_quantile = 0,25, stop_atr = 2 (bazowy)** | 314 | 0,53 | 0,56 | 9,0% | 3,6% | nie |
| squeeze_quantile = 0,25, stop_atr = 3 | 286 | 0,52 | 0,45 | 6,5% | 2,4% | nie |
| squeeze_quantile = 0,35, stop_atr = 1,5 | 386 | 0,59 | 0,73 | 14,8% | 5,3% | nie |
| squeeze_quantile = 0,35, stop_atr = 2 | 363 | 0,62 | 0,69 | 13,1% | 4,5% | nie |
| squeeze_quantile = 0,35, stop_atr = 3 | 330 | 0,62 | 0,56 | 9,5% | 3,1% | nie |

### `range_reversion` 0.1.0

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| entry_sigma = 1,5, stop_atr = 2 | 516 | -0,71 | -0,13 | -3,3% | 3,6% | nie |
| entry_sigma = 1,5, stop_atr = 3 | 498 | -0,66 | -0,10 | -2,4% | 2,7% | nie |
| entry_sigma = 1,5, stop_atr = 4 | 469 | -0,48 | -0,06 | -1,3% | 1,6% | nie |
| entry_sigma = 2, stop_atr = 2 | 308 | -0,31 | -0,07 | -1,1% | 1,8% | nie |
| **entry_sigma = 2, stop_atr = 3 (bazowy)** | 290 | -0,19 | -0,03 | -0,5% | 1,2% | nie |
| entry_sigma = 2, stop_atr = 4 | 275 | -0,11 | -0,01 | -0,2% | 0,8% | nie |
| entry_sigma = 2,5, stop_atr = 2 | 134 | -0,40 | -0,12 | -0,8% | 1,2% | nie |
| entry_sigma = 2,5, stop_atr = 3 | 124 | -0,27 | -0,05 | -0,4% | 0,6% | nie |
| entry_sigma = 2,5, stop_atr = 4 | 117 | -0,14 | -0,02 | -0,1% | 0,3% | nie |

## Skład koszyka

| Rok | Par w koszyku, najmniej | najwięcej |
| --- | ---: | ---: |
| 2017 | 0 | 6 |
| 2018 | 5 | 9 |
| 2019 | 4 | 6 |
| 2020 | 4 | 10 |
| 2021 | 11 | 20 |
| 2022 | 13 | 20 |
| 2023 | 10 | 17 |
| 2024 | 20 | 20 |
| 2025 | 20 | 20 |

Razem 66 par, które choć raz weszły do koszyka.

## Zdarzenia

- `donchian_trend`: decyzji `risk` 855, w tym odrzuconych 388; zdarzeń kill switch 0.
- `squeeze_breakout`: decyzji `risk` 556, w tym odrzuconych 90; zdarzeń kill switch 0.
- `range_reversion`: decyzji `risk` 726, w tym odrzuconych 178; zdarzeń kill switch 0.

## Jak to odtworzyć

Opłata taker 0,80%, polityka ryzyka 1.0.0, skrót danych `e8c9e7ed7f0ed5a8`. Założenia wykonania i kosztów opisuje karta badania.
