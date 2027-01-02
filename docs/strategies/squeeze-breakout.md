# Karta strategii: `squeeze_breakout` 0.1.0

> **Zapisana 22.12.2026 przed pierwszym uruchomieniem backtestu.** Koszyk, koszty, ryzyko, okresy
> i kryteria są wspólne: [`basket-study-2026-12.md`](basket-study-2026-12.md).

## Hipoteza

Zmienność chodzi falami: po okresie spokoju zwykle przychodzi większy ruch. Wybicie w górę z
wąskiego zakresu jest więc częściej początkiem trendu niż wybicie z szerokiego, a stop-loss może
stać bliżej.

**Dlaczego to może działać.** Skupianie się zmienności jest jednym z najlepiej udokumentowanych
zjawisk na rynkach. Wąski zakres oznacza też mało zleceń po drodze i skupione stop-lossy tuż za
nim. Wybicia z kanału należą do najlepszych prostych reguł na kryptowalutach
([Hudson, Urquhart 2021](https://link.springer.com/article/10.1007/s10479-019-03357-1)).

**Dlaczego może nie działać.** Spokój zapowiada ruch, ale nie jego kierunek. Fałszywe wybicia są
częste, a przy bliskim stop-lossie koszty zjadają dużą część ryzyka. Dla samego filtra spokoju na
kryptowalutach nie znalazłem rzetelnej pracy poza próbą, więc ta hipoteza ma słabsze oparcie niż
trend.

## Reguły

| Element | Wartość bazowa |
| --- | --- |
| Szerokość zakresu | (najwyższy high − najniższy low z 20 dni) / średnie zamknięcie z tych 20 dni |
| Konsolidacja | szerokość z poprzedniego dnia należy do 25% najniższych z ostatnich 180 dni |
| Wejście | konsolidacja i zamknięcie wyższe niż najwyższy high z 20 poprzednich dni |
| Wyjście | zamknięcie niższe niż najniższy low z 10 poprzednich dni |
| Stop-loss | 2 × ATR(20 dni) poniżej zamknięcia z dnia decyzji, stały, po stronie giełdy |

## Warianty zgłoszone z góry

Dziewięć prób: próg konsolidacji {15%; 25%; 35%} i stop {1,5; 2; 3} × ATR.

**Spodziewany problem:** filtr przepuszcza mało sygnałów, więc strategia może nie zebrać 200
transakcji.

## Wynik (22.12.2026)

**Nie przechodzi kryteriów i nie idzie do paper tradingu.** W skrócie: limit obsunięcia zatrzymał bota 11.05.2018 po 23 transakcjach. Diagnostyka z mniejszym ryzykiem
pokazuje słaby, ale dodatni sygnał (Sharpe 0,53 w wariancie bazowym), zależny od kilku transakcji.
Liczby i wnioski: [wspólna karta badania](basket-study-2026-12.md#wynik-badania-22122026).
