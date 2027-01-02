# Badanie strategii na koszyku kontraktów perpetual

Wygenerowano 22.12.2026 20:25 UTC. Okres badawczy: 01.07.2022 do północy 21.12.2025 UTC. Karta badania: `docs/strategies/perpetual-study-2026-12.md`.

**Żadna strategia nie spełnia wszystkich kryteriów, więc żadna nie idzie do paper tradingu, a okres zamrożony zostaje nieotwarty.**

Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło na giełdę.

## Kryteria

| Kryterium | Próg | `donchian_long_short` | `reversion_long_short` |
| --- | ---: | ---: | ---: |
| Deflated Sharpe Ratio | ≥ 0,95 | 0,32 ✗ | 0,15 ✗ |
| PBO (przeuczenie) | < 0,25 | 0,57 ✗ | 0,85 ✗ |
| Liczba transakcji | ≥ 200 | 327 ✓ | 357 ✓ |
| Średni wynik w R, dolna granica 95% | > 0 | -0,22 ✗ | -0,13 ✗ |
| Zysk netto od 01.04.2024 (USD) | > 0 | -12 ✗ | 33 ✓ |

Deflated Sharpe Ratio liczy 64 prób: 18 z tego badania i 46 z wcześniejszych. Przedział ufności losuje całe miesiące, bo monety rosną i spadają razem. PBO przy wyborze najlepszego wariantu spośród wszystkich strategii naraz: 0,76.

## Wynik wariantów bazowych

|  | Kapitał na końcu (start 10 000) | Średnio rocznie | Największe obsunięcie | Sharpe roczny | W monetach średnio / najwięcej | Zatrzymany przez `risk` |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| `donchian_long_short` | 10 325 USD | 0,9% | 6,3% | 0,21 | 6% / 20% | nie |
| `reversion_long_short` | 9 963 USD | -0,1% | 2,4% | -0,09 | 1% / 8% | nie |
| Trzymanie BTC (bez finansowania) | 43 621 USD | 52,8% | 35,0% | 1,12 | ok. 100% | nie dotyczy |
| Trzymanie koszyka (bez finansowania) | 9 929 USD | -0,2% | 66,9% | 0,37 | ok. 100% | nie dotyczy |

Bot ryzykuje 0,10% kapitału na transakcję, a limit ekspozycji to 25% kapitału, więc większość pieniędzy leży w gotówce. Do porównania z trzymaniem monet służy Sharpe, a nie kwota zysku.

## Skąd wziął się wynik

|  | `donchian_long_short` | `reversion_long_short` |
| --- | ---: | ---: |
| Zamknięte transakcje | 327 | 357 |
| Zyskowne | 33% | 57% |
| Średni zysk zyskownej (R) | 1,63 | 0,48 |
| Średnia strata stratnej (R) | -0,75 | -0,64 |
| Średni wynik transakcji (R) | 0,03 | -0,01 |
| 95% przedział ufności tej średniej | od -0,22 do 0,31 | od -0,13 do 0,11 |
| 5 najlepszych transakcji w sumie wyniku | 53,6 R z 9,2 R | 11,3 R z -3,3 R |
| Zamknięte przez stop-loss | 31% | 21% |
| Średni czas trzymania (dni) | 35,70 | 7,24 |
| Wynik zamkniętych przed kosztami | 426 USD | 23 USD |
| Wynik zamkniętych po kosztach | 84 USD | -38 USD |
| Pozycje wciąż otwarte na końcu (wynik na papierze) | 20 (241 USD) | 2 (1 USD) |
| Koszty: opłaty + spread i poślizg | 19 + 64 USD | 21 + 69 USD |
| Zapłacone finansowanie | 260 USD | -29 USD |
| Przycięcia pozycji | 0 | 0 |
| Wejścia niewykonane, bo cena uciekła | 0 | 0 |

1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).

- `donchian_long_short`: zysk na 18 z 41 monet. Najwięcej R: MOODENG 7,9, DOGE 6,8, SOL 6,2, ETH 5,7, BTC 5,0. Najmniej: NEAR -1,6, WLD -2,0, XRP -3,0, INJ -5,0, LTC -5,7.
- `reversion_long_short`: zysk na 21 z 42 monet. Najwięcej R: BCH 2,2, LINK 1,9, ADA 1,5, AAVE 1,3, BONK 1,2. Najmniej: RNDR -1,0, SUI -1,4, PEPE -2,4, DOGE -3,3, MATIC -3,5.

## Pozycje długie i krótkie

| Pozycje | Transakcje | Zyskowne | Średnie R | Przed kosztami (USD) | Koszty | Finansowanie | Po kosztach |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| `donchian_long_short`, długie | 157 | 33% | 0,26 | 688 | 45 | 254 | 389 |
| `donchian_long_short`, krótkie | 170 | 32% | -0,18 | -262 | 36 | 7 | -306 |
| `reversion_long_short`, długie | 177 | 60% | 0,08 | 172 | 38 | 2 | 132 |
| `reversion_long_short`, krótkie | 180 | 53% | -0,09 | -150 | 51 | -31 | -170 |

Finansowanie: liczba dodatnia to zapłacone, ujemna to otrzymane. Godzin z otwartą pozycją i bez stawki w archiwum było najwyżej 210 na strategię; liczą się jako zero.

## Rok po roku

| Rok | `donchian_long_short` | `reversion_long_short` | Trzymanie BTC (bez finansowania) | Trzymanie koszyka (bez finansowania) |
| --- | ---: | ---: | ---: | ---: |
| 2022 | -1,0% | 0,2% | -16,8% | -28,4% |
| 2023 | 2,0% | -0,3% | 152,4% | 104,0% |
| 2024 | 0,6% | 0,3% | 119,8% | 29,3% |
| 2025 | 1,7% | -0,6% | -5,4% | -47,3% |

## Wszystkie warianty

### `donchian_long_short` 0.1.0

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| entry_days = 20, stop_atr = 2 | 829 | 0,10 | 0,02 | 1,6% | 8,4% | nie |
| entry_days = 20, stop_atr = 3 | 806 | 0,10 | 0,01 | 1,1% | 6,3% | nie |
| entry_days = 20, stop_atr = 4 | 801 | 0,08 | 0,01 | 0,8% | 4,9% | nie |
| entry_days = 50, stop_atr = 2 | 383 | 0,01 | -0,09 | -0,5% | 8,8% | nie |
| **entry_days = 50, stop_atr = 3 (bazowy)** | 327 | 0,21 | 0,03 | 3,2% | 6,3% | nie |
| entry_days = 50, stop_atr = 4 | 312 | 0,28 | 0,06 | 3,6% | 4,7% | nie |
| entry_days = 100, stop_atr = 2 | 198 | -0,12 | -0,15 | -3,1% | 10,5% | 01.08.2025 |
| entry_days = 100, stop_atr = 3 | 175 | 0,02 | -0,12 | 0,0% | 8,2% | nie |
| entry_days = 100, stop_atr = 4 | 159 | 0,04 | -0,08 | 0,3% | 6,2% | nie |

### `reversion_long_short` 0.1.0

| Wariant | Transakcje | Sharpe | Średnie R | Zysk | Obsunięcie | Zatrzymany |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| entry_sigma = 1,5, stop_atr = 2 | 533 | -0,30 | -0,04 | -2,1% | 5,6% | nie |
| entry_sigma = 1,5, stop_atr = 3 | 551 | -0,34 | -0,03 | -1,8% | 4,1% | nie |
| entry_sigma = 1,5, stop_atr = 4 | 561 | -0,11 | -0,01 | -0,5% | 2,8% | nie |
| entry_sigma = 2, stop_atr = 2 | 352 | -0,27 | -0,04 | -1,5% | 3,4% | nie |
| **entry_sigma = 2, stop_atr = 3 (bazowy)** | 357 | -0,09 | -0,01 | -0,4% | 2,4% | nie |
| entry_sigma = 2, stop_atr = 4 | 356 | -0,04 | 0,00 | -0,2% | 2,0% | nie |
| entry_sigma = 2,5, stop_atr = 2 | 160 | -0,48 | -0,09 | -1,4% | 1,9% | nie |
| entry_sigma = 2,5, stop_atr = 3 | 162 | -0,11 | -0,02 | -0,3% | 1,1% | nie |
| entry_sigma = 2,5, stop_atr = 4 | 162 | -0,18 | -0,02 | -0,4% | 1,1% | nie |

## Skład koszyka

| Rok | Par w koszyku, najmniej | najwięcej |
| --- | ---: | ---: |
| 2022 | 3 | 5 |
| 2023 | 6 | 10 |
| 2024 | 12 | 20 |
| 2025 | 20 | 20 |

Razem 44 par, które choć raz weszły do koszyka.

## Zdarzenia

- `donchian_long_short`: decyzji `risk` 573, w tym odrzuconych 3; zdarzeń kill switch 2.
  - 2024-03-05 20:00: PAUSE_BOT, dzienna strata bota
  - 2024-12-09 21:00: PAUSE_BOT, dzienna strata bota
- `reversion_long_short`: decyzji `risk` 641, w tym odrzuconych 1; zdarzeń kill switch 0.

## Jak to odtworzyć

Opłata taker 0,05%, polityka ryzyka 1.0.0, skrót danych `b45559f5fc527c61`. Założenia wykonania i kosztów opisuje karta badania.
