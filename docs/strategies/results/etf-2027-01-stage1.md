# Trend na branżach USA, etap 1: długa historia

Wygenerowano 02.01.2027 12:50 UTC. Sesje od 01.07.1963 do 30.12.2016. Karta badania: `docs/strategies/etf-study-2027-01.md`.

**Etap 1 nie spełnia kryteriów (Sharpe wyższy niż rynek, 1990-2016), więc badanie się kończy.** Etapu 2 nie liczymy, a okres zamrożony zostaje nieotwarty.

Wynik z przeszłości nie gwarantuje zysku. To symulacja, żadne zlecenie nie trafiło na giełdę.

## Kryteria

| Kryterium | Próg | `etf_industry_trend` |
| --- | ---: | ---: |
| Deflated Sharpe Ratio | ≥ 0,95 | 0,98 ✓ |
| PBO (przeuczenie) | < 0,25 | 0,21 ✓ |
| Sharpe wyższy niż rynek, cały okres | > 0,40 | 0,64 ✓ |
| Sharpe wyższy niż rynek, 1963-1989 | > 0,33 | 0,90 ✓ |
| Sharpe wyższy niż rynek, 1990-2016 | > 0,45 | 0,43 ✗ |
| Średni wynik w R ponad bony, dolna granica 95% | > 0 | 0,19 ✓ |

Deflated Sharpe Ratio liczy 100 prób, z rozrzutem nie mniejszym niż z samego przypadku. Przedział ufności losuje całe miesiące.

## Wynik wariantu bazowego

| Ponad stopę wolną od ryzyka | Średnio rocznie | Sharpe | Obsunięcie |
| --- | ---: | ---: | ---: |
| `etf_industry_trend` | 6,8% | 0,64 | 36,4% |
| Cały rynek, bez kosztów | 5,1% | 0,40 | 59,2% |

W pozycjach było średnio 86% kapitału, najwięcej 100%.

## Okresy

| Sharpe roczny | `etf_industry_trend` | Rynek |
| --- | ---: | ---: |
| 1963-1989 | 0,90 | 0,33 |
| 1990-2016 | 0,43 | 0,45 |
| 1963-1969 | 1,51 | 0,48 |
| 1970-1979 | 0,62 | 0,05 |
| 1980-1989 | 0,90 | 0,54 |
| 1990-1999 | 0,54 | 0,95 |
| 2000-2009 | 0,36 | -0,03 |
| 2010-2016 | 0,41 | 0,84 |
| zwroty miesięczne | 0,57 | 0,40 |
| 1927-1963 (informacyjnie) | 0,77 | 0,46 |

Dekady, zwroty miesięczne i lata sprzed okresu oceny nie są kryterium.

## Skąd wziął się wynik

|  | `etf_industry_trend` |
| --- | ---: |
| Zamknięte transakcje | 3886 |
| Zyskowne | 43% |
| Średni wynik (R) | 0,52 |
| Średni wynik ponad bony (R) | 0,33 |
| 95% przedział ufności wyniku ponad bony | od 0,19 do 0,48 |
| 5 najlepszych transakcji w sumie wyniku | 124,1 R z 2 006,1 R |
| Zamknięte przez stop-loss | 16% |
| Średni czas trzymania (dni) | 76,68 |
| Koszty | 5 067 250 USD |
| Pozycje otwarte na końcu | 20 (2 130 146 USD) |

1 R to kwota ryzykowana w transakcji (strata przy stop-lossie razem z opłatami).

## Obsunięcia ponad limit

Tyle razy konto spadło od szczytu o co najmniej 20%. Na koncie każde z nich zatrzymałoby bota na stałe.

| Przekroczenie | Najgłębiej | Powrót na szczyt |
| --- | ---: | ---: |
| 27.06.1974 | 29,7% | 09.05.1975 |
| 17.09.2008 | 32,3% | 29.12.2009 |

## Wszystkie warianty

| Wariant | Transakcje | Sharpe | Średnio rocznie ponad bony | Obsunięcie |
| --- | ---: | ---: | ---: | ---: |
| entry_days=10, exit_days=20 | 6670 | 0,50 | 5,3% | 48,0% |
| entry_days=10, exit_days=40 | 4732 | 0,58 | 6,5% | 47,0% |
| entry_days=10, exit_days=80 | 3202 | 0,63 | 7,0% | 42,8% |
| entry_days=20, exit_days=20 | 5821 | 0,63 | 6,4% | 35,6% |
| **entry_days=20, exit_days=40 (bazowy)** | 3886 | 0,64 | 6,8% | 36,4% |
| entry_days=20, exit_days=80 | 2797 | 0,63 | 6,9% | 35,0% |
| entry_days=40, exit_days=20 | 5785 | 0,74 | 7,4% | 28,7% |
| entry_days=40, exit_days=40 | 3576 | 0,72 | 7,4% | 28,7% |
| entry_days=40, exit_days=80 | 2451 | 0,68 | 7,4% | 36,5% |

## Dane

Źródło: https://mba.tuck.dartmouth.edu/pages/faculty/ken.french/data_library.html. Sesji bez danych branży w okresie oceny: 1483. Skrót danych `da96eb8e414ddf97`, polityka ryzyka stocks-1.0.0.

- `etf_industry_trend`: decyzji `risk` 22080, w tym odrzuconych 14920; zdarzeń kill switch 0.

Pliki pobrane 2.01.2027 o 12:49 UTC, wersja z 8.12.2026 (ten akapit dopisany ręcznie). SHA-256:

- `48_Industry_Portfolios_daily_CSV.zip`:
  `625be85b682c399b7fac6ac53c41e9074c3eb9c54ff3d431bba06bf33640b4e2`
- `F-F_Research_Data_Factors_daily_CSV.zip`:
  `22ddbe90cb8a14084074524f6c5c2b7d64f79ae31c7575143cefc0e68e0199fa`
