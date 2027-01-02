# Raport: zarobek na finansowaniu perpetuali

Wygenerowany 22.12.2026 15:31 UTC z karty `docs/strategies/funding-carry.md`. Okres: 01.05.2022 do północy 21.12.2025. Kapitał startowy 10 000 USD. To wynik na historii, a nie obietnica zysku.

**Strategia nie spełnia wszystkich kryteriów, więc nie idzie dalej, a okres zamrożony zostaje nieotwarty.**

## Kryteria

| Kryterium | Próg | Wynik |
| --- | ---: | ---: |
| Deflated Sharpe Ratio nadwyżki | ≥ 0,95 | 0,08 ✗ |
| PBO (przeuczenie) | < 0,25 | 0,57 ✗ |
| Miesięczna nadwyżka, dolna granica 95% (%) | > 0 | -0,04 ✗ |
| Nadwyżka od 01.03.2024 (USD) | > 0 | 282 ✓ |
| Nadwyżka od 21.12.2024 (USD) | > 0 | -91 ✗ |
| Likwidacje i limit obsunięcia | 0 | 0 ✓ |
| Dni z otwartą pozycją | ≥ 365 | 1 079 ✓ |

Deflated Sharpe Ratio na zwrotach dziennych: 0,08, na 28-dniowych: 0,24. Liczy się niższy. Prób: 46.
Średnia miesięczna nadwyżka, przedział 95%: od -0,04% do 0,23%.

## Rok po roku, wariant bazowy

| Rok | Średnia stawka BTC (rocznie) | Średnia stawka ETH (rocznie) | Wynik | Finansowanie | Koszty | Rozjazd cen | Ponad bony |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| 2022 | 0,1% | -15,0% | 1 USD | 92 USD | 93 USD | 3 USD | -27 USD |
| 2023 | 8,9% | 9,4% | 318 USD | 491 USD | 172 USD | 0 USD | 18 USD |
| 2024 | 16,5% | 15,3% | 980 USD | 1 077 USD | 98 USD | 1 USD | 487 USD |
| 2025 | 7,6% | 3,8% | 221 USD | 345 USD | 122 USD | -1 USD | -93 USD |

„Rozjazd cen” to zmiana różnicy między ceną spot a ceną perpetuala.

## Wszystkie warianty

| Wariant | Pozycje | Dni w pozycji | Finansowanie | Koszty | Zwrot rocznie | Nadwyżka nad bony rocznie | Sharpe nadwyżki | Największe obsunięcie |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| okno 7 dni, wejście od 5% | 21 | 84% | 2 046 USD | 1 214 USD | 2,2% | -1,0% | -0,91 | 3,8% |
| okno 7 dni, wejście od 10% | 11 | 76% | 1 962 USD | 669 USD | 3,4% | 0,7% | 0,79 | 1,6% |
| okno 7 dni, wejście od 20% | 8 | 69% | 1 808 USD | 472 USD | 3,5% | 1,1% | 1,42 | 0,9% |
| okno 14 dni, wejście od 5% | 12 | 86% | 2 084 USD | 741 USD | 3,5% | 0,1% | 0,16 | 1,8% |
| okno 14 dni, wejście od 10% | 8 | 81% | 2 005 USD | 486 USD | 4,0% | 1,0% | 1,29 | 1,2% |
| okno 14 dni, wejście od 20% | 5 | 76% | 1 712 USD | 319 USD | 3,6% | 1,2% | 1,76 | 0,5% |
| okno 28 dni, wejście od 5% | 8 | 85% | 2 002 USD | 487 USD | 3,9% | 0,5% | 0,68 | 1,4% |
| okno 28 dni, wejście od 10% | 6 | 82% | 2 005 USD | 375 USD | 4,2% | 1,2% | 1,55 | 0,5% |
| okno 28 dni, wejście od 20% | 4 | 62% | 1 397 USD | 241 USD | 3,0% | 1,0% | 1,71 | 0,8% |
| cały czas, bez sygnału | 2 | 100% | 1 693 USD | 146 USD | 4,0% | -0,3% | -0,40 | 2,1% |

„Nadwyżka nad bony” odejmuje oprocentowanie bonów skarbowych USA od kapitału zajętego pozycją. „Zwrot” zakłada, że kapitał bez pozycji nie zarabia nic.

## Czułość wariantu bazowego na koszty (nie wpływa na ocenę)

| Wariant | Pozycje | Dni w pozycji | Finansowanie | Koszty | Zwrot rocznie | Nadwyżka nad bony rocznie | Sharpe nadwyżki | Największe obsunięcie |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| okno 14 dni, wejście od 10% | 8 | 81% | 2 005 USD | 486 USD | 4,0% | 1,0% | 1,29 | 1,2% |
| spot maker 0,40% | 8 | 81% | 2 035 USD | 265 USD | 4,6% | 1,6% | 2,51 | 0,6% |
| podwójny spread i poślizg | 8 | 81% | 2 001 USD | 527 USD | 3,9% | 0,9% | 1,11 | 1,3% |
| bez żadnych kosztów | 8 | 81% | 2 062 USD | 0 USD | 5,3% | 2,3% | 4,00 | 0,1% |

## Pozycje wariantu bazowego

| Pozycja | Dni | Finansowanie (USD) | Koszty (USD) | Rozjazd cen (USD) | Wynik (USD) | Dosypania depozytu | Powód zamknięcia |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| BTC, 13.05.2022 do 11.08.2022 | 90 | 94 | 50 | -2 | 43 | 0 | stawka poniżej zera |
| ETH, 07.06.2022 do 19.06.2022 | 12 | -2 | 43 | 5 | -41 | 0 | stawka poniżej zera |
| ETH, 02.03.2023 do 12.03.2023 | 10 | -4 | 52 | 4 | -51 | 0 | stawka poniżej zera |
| ETH, 19.04.2023 do 15.09.2023 | 149 | 101 | 48 | 1 | 53 | 0 | stawka poniżej zera |
| BTC, 07.06.2023 do 21.12.2025 | 927 | 1 117 | 97 | -4 | 1 017 | 5 | koniec okresu |
| ETH, 31.10.2023 do 14.08.2024 | 288 | 495 | 69 | -1 | 425 | 2 | stawka poniżej zera |
| ETH, 22.10.2024 do 12.02.2025 | 113 | 147 | 62 | -1 | 84 | 1 | stawka poniżej zera |
| ETH, 24.07.2025 do 20.10.2025 | 88 | 56 | 65 | 0 | -8 | 1 | stawka poniżej zera |

## Limit ekspozycji

Polityka ryzyka pozwala dziś na 25% kapitału w jednej grupie monet. Przy tym limicie na strategię poszłoby ok. 42% konta, a jej nadwyżka nad bony wyniosłaby ok. 0,4% całego konta rocznie.

## Dane

- BTC/USD.KRAKEN i BTC/USD-PERP.KRAKEN: historia od 03.04.2022 00:00 UTC, godzin bez stawki finansowania: 7, bez ceny spot: 21, bez ceny perpetuala: 0.
- ETH/USD.KRAKEN i ETH/USD-PERP.KRAKEN: historia od 03.04.2022 00:00 UTC, godzin bez stawki finansowania: 7, bez ceny spot: 22, bez ceny perpetuala: 0.
- Skrót danych: `f9731fc3b4afd7af`.
