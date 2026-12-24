# Karta strategii: `range_reversion` 0.1.0

> **Zapisana 22.12.2026 przed pierwszym uruchomieniem backtestu.** Koszyk, koszty, ryzyko, okresy
> i kryteria są wspólne: [`basket-study-2026-12.md`](basket-study-2026-12.md).

## Hipoteza

Na rynku bez trendu gwałtowny spadek jest częściej chwilowym brakiem kupujących niż nową
informacją, więc cena wraca w stronę średniej w ciągu kilku dni.

**Dlaczego to może działać.** Kto kupuje w takim spadku, dostarcza płynności i powinien dostać za
to zapłatę. Strategia zarabia w innych warunkach niż trend, więc mogłaby go uzupełniać.

**Dlaczego może nie działać.** To najsłabsza z trzech hipotez. Odwracanie się krótkich ruchów
opisano głównie na monetach małych i mało płynnych, a na dużych przeważa kontynuacja
([Zaremba i in. 2021](https://ideas.repec.org/a/eee/finana/v78y2021ics1057521921002349.html)).
W krótkich interwałach efekt jest mniejszy niż koszty
([Kitron, Wengrowicz 2026](https://arxiv.org/pdf/2608.21888)). Gdy zakres pęka, strategia kupuje
początek dużego spadku. Badam ją, bo jest na liście rodzin z dokumentu projektu i lepiej odrzucić
ją na danych niż na przeczuciu.

## Reguły

| Element | Wartość bazowa |
| --- | --- |
| Reżim boczny | współczynnik efektywności z 60 dni najwyżej 0,10: zmiana ceny za cały okres podzielona przez sumę dziennych zmian bez znaku |
| Wejście | reżim boczny i zamknięcie co najmniej 2 odchylenia standardowe poniżej średniej z 20 dni |
| Wyjście | zamknięcie na poziomie średniej z 20 dni lub wyżej albo 10 dni od wejścia |
| Stop-loss | 3 × ATR(20 dni) poniżej zamknięcia z dnia decyzji, stały, po stronie giełdy |
| Po stop-lossie | wejście dopiero po dniu zamkniętym na poziomie średniej lub wyżej |

## Warianty zgłoszone z góry

Dziewięć prób: próg wejścia {1,5; 2; 2,5} odchylenia i stop {2; 3; 4} × ATR.

## Wynik (22.12.2026)

**Nie przechodzi kryteriów i nie idzie do paper tradingu.** W skrócie: 350 transakcji dało stratę 272 USD, a wszystkie dziewięć wariantów skończyło na minusie.
Przewaga przed kosztami jest mniejsza niż koszty.
Liczby i wnioski: [wspólna karta badania](basket-study-2026-12.md#wynik-badania-22122026).
