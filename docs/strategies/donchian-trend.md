# Karta strategii: `donchian_trend` 0.1.0

> **Zapisana 22.12.2026 przed pierwszym uruchomieniem backtestu.** Koszyk, koszty, ryzyko, okresy
> i kryteria są wspólne: [`basket-study-2026-12.md`](basket-study-2026-12.md).

## Hipoteza

Moneta, która zamyka dzień najwyżej od kilkudziesięciu dni, częściej rośnie dalej, niż spada, a
zyski z nielicznych długich ruchów pokrywają wiele małych strat. Koszyk daje więcej szans na taki
ruch niż dwie monety.

**Dlaczego to może działać.** Nabywcy wchodzą stopniowo, a uwaga skupia się na monetach, które
biją rekordy. [Zarattini, Pagani i Barbon (2025)](https://ideas.repec.org/p/chf/rpseri/rp2580.html)
opisują kanały Donchiana na 20 najpłynniejszych monetach, z danymi obejmującymi też monety
wycofane, i podają Sharpe powyżej 1,5 po kosztach. Wybicia z kanału należą do najlepszych prostych
reguł na kryptowalutach także u
[Hudsona i Urquharta (2021)](https://link.springer.com/article/10.1007/s10479-019-03357-1).

**Dlaczego może nie działać.** Nasze koszty (ok. 2% za wejście i wyjście) są wyższe niż w
większości prac. Efekt jest już opisany, więc mógł osłabnąć. W konsolidacji strategia kupuje
szczyty.

## Reguły

| Element | Wartość bazowa |
| --- | --- |
| Wejście | zamknięcie dnia wyższe niż wszystkie zamknięcia z 50 poprzednich dni |
| Wyjście | zamknięcie niższe niż wszystkie zamknięcia z 25 poprzednich dni |
| Stop-loss | 3 × ATR(20 dni) poniżej zamknięcia z dnia decyzji, stały, po stronie giełdy |
| Po stop-lossie | wejście dopiero na nowym rekordzie, bez dodatkowych warunków |

Długość kanału wyjścia to zawsze połowa kanału wejścia.

## Warianty zgłoszone z góry

Dziewięć prób: kanał wejścia {20; 50; 100} dni i stop {2; 3; 4} × ATR.

## Wynik (22.12.2026)

**Nie przechodzi kryteriów i nie idzie do paper tradingu.** W skrócie: limit obsunięcia zatrzymał bota 17.01.2018 po 20 transakcjach. Diagnostyka z mniejszym ryzykiem
pokazuje słaby, ale dodatni sygnał (Sharpe 0,48 w wariancie bazowym).
Liczby i wnioski: [wspólna karta badania](basket-study-2026-12.md#wynik-badania-22122026).
