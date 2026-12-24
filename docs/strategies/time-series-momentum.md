# Karta strategii: `time_series_momentum` 0.1.0

> **Zapisana 21.12.2026 przed pierwszym uruchomieniem backtestu** (bramka B1 z
> [metodologii walidacji](../validation-methodology.md)). Parametrów i kryteriów poniżej nie
> zmieniamy po obejrzeniu wyniku. Każda późniejsza zmiana to nowa wersja strategii i kolejne
> próby doliczane do Deflated Sharpe Ratio.

## Hipoteza

Kryptowaluty o dużej kapitalizacji mają długie, wielomiesięczne trendy. Strategia, która trzyma
BTC lub ETH tylko wtedy, gdy trend potwierdza kilka horyzontów naraz, powinna złapać część
dużych wzrostów i ominąć część długich spadków, także po obecnych, wysokich opłatach Krakena.

**Dlaczego to może działać.** Dodatnią zależność zwrotu od własnego zwrotu z przeszłości
opisano na kilkudziesięciu kontraktach futures
([Moskowitz, Ooi, Pedersen 2012](https://econpapers.repec.org/RePEc:eee:jfinec:v:104:y:2012:i:2:p:228-250)),
a efekt momentum także na kryptowalutach
([Liu, Tsyvinski 2021](https://econpapers.repec.org/RePEc:oup:rfinst:v:34:y:2021:i:6:p:2689-2727.)).
Możliwe przyczyny to stopniowe docieranie nowych nabywców, zachowania stadne i wymuszone
zamykanie pozycji na dźwigni.

**Dlaczego może nie działać.** Efekt jest powszechnie znany i mógł osłabnąć. Większość zysku
może pochodzić z kilku transakcji z lat 2017 i 2020–2021, które się nie powtórzą. W
konsolidacji strategia traci seriami, a przy koszcie ok. 1,65% za wejście i wyjście każda
fałszywa zmiana trendu boli.

## Reguły

Rynek spot, więc tylko pozycja długa albo gotówka. Decyzja raz na dobę, po zamknięciu świecy
dziennej o 00:00 UTC.

| Element | Wartość bazowa |
| --- | --- |
| Horyzonty | 30, 90 i 180 dni; każdy głosuje „za”, gdy cena zamknięcia jest wyższa niż przed tym okresem |
| Wejście | 3 z 3 głosów „za” i brak pozycji |
| Wyjście | najwyżej 1 głos „za” (przy 2 z 3 pozycja zostaje: mniej transakcji, niższe koszty) |
| Stop-loss | 3 × ATR(20 dni) poniżej ceny zamknięcia z dnia decyzji, stały, po stronie giełdy |
| Po stop-lossie | ponowne wejście dopiero po dniu, w którym głosów „za” było mniej niż 3 |
| Wielkość | liczy ją wyłącznie `risk`: 0,25% kapitału bota na transakcję (konfiguracja `trend-btc-01`) |

Odległość stop-lossa rośnie ze zmiennością, więc wielkość pozycji sama maleje, gdy rynek jest
niespokojny.

## Warianty zgłoszone z góry

Dziewięć prób: horyzonty × {0,5; 1; 2} i stop {2; 3; 4} × ATR. Służą do sprawdzenia, czy wynik
jest płaskowyżem, a nie pojedynczym szczytem. **Ocenie podlega wariant bazowy**, nie najlepszy.
Do Deflated Sharpe Ratio wchodzi pełna liczba prób: 9 na instrument.

## Dane i koszty

- BTC/USD i ETH/USD na Krakenie: świece dzienne do decyzji, świece 1 h do odtworzenia przebiegu
  dnia (kiedy zadziałał stop-loss). Osobny bot i osobne subkonto na instrument, po 10 000 USD
  (założenie; kwota pilota jest pytaniem otwartym).
- **Okres badawczy: 1.01.2017–20.12.2025.** Wcześniej obrót na ETH był znikomy, a najdłuższy
  wariant potrzebuje 360 dni rozbiegu.
- **Okres zamrożony: 21.12.2025–20.12.2026.** Backtest go nie czyta. Otwieramy go raz, tylko
  jeśli wariant bazowy przejdzie kryteria na okresie badawczym. Zastrzeżenie: przy kontroli
  jakości danych widziałem, że BTC w tym okresie wyraźnie spadł, więc strategia z opcją gotówki
  ma tam z góry łatwiej niż „kup i trzymaj”.
- Koszty: [`config/fees/kraken-spot.yaml`](../../config/fees/kraken-spot.yaml) i
  [`config/costs/kraken-spot.example.yaml`](../../config/costs/kraken-spot.example.yaml);
  każde wykonanie liczone jako taker na najniższym progu (0,80%), mimo że dawniej opłaty były
  niższe. Interesuje nas, czy strategia opłaca się dziś.
- Opóźnienie 500 ms: zlecenie z 00:00 wykonuje się po pierwszej cenie nowej doby.

## Kryteria na okresie badawczym

| Kryterium | Próg | Skąd |
| --- | --- | --- |
| Deflated Sharpe Ratio | ≥ 0,95 | B2 |
| Prawdopodobieństwo przeuczenia (PBO, CSCV) | < 0,25 | B2 |
| Liczba transakcji | ≥ 200 | B2 |
| Średni wynik transakcji w R po kosztach | dolna granica 95% przedziału ufności > 0 | mierniki sukcesu |

**Spodziewany problem:** przy kilku transakcjach rocznie na instrument strategia
najpewniej nie zbierze 200 transakcji w dziewięć lat. Wtedy nie przechodzi B2, nawet jeśli
zarabia. Nie obniżamy progu po fakcie; wniosek trafi do raportu.

Punktem odniesienia jest „kup i trzymaj” z tymi samymi kosztami.

## Wynik badania (21.12.2026)

**Strategia nie przechodzi bramki B2 ani na BTC, ani na ETH.** Nie idzie do paper tradingu, a
okres zamrożony pozostaje nieotwarty. Pełny raport z listą transakcji:
[`results/time-series-momentum-0.1.0.md`](results/time-series-momentum-0.1.0.md).

| Wariant bazowy | BTC/USD | ETH/USD | Próg |
| --- | ---: | ---: | ---: |
| Deflated Sharpe Ratio | 0,63 | 0,97 | ≥ 0,95 |
| PBO | 0,09 | 0,50 | < 0,25 |
| Zamknięte transakcje | 22 | 1 | ≥ 200 |
| Średni wynik w R, dolna granica 95% | −0,03 | brak | > 0 |
| Sharpe roczny (trzymanie monety) | 0,54 (1,07) | 0,75 (1,17) | |
| Największe obsunięcie (trzymanie monety) | 9% (84%) | 15% (94%) | |

Wnioski:

1. **Za mało transakcji, żeby odróżnić przewagę od szczęścia.** Na BTC trzy z 22 transakcji dały
   cały zysk (49 R z 47 R). Bez nich strategia traci.
2. **Trzymanie monety miało lepszy stosunek zysku do zmienności**, za cenę obsunięcia 84–94%.
   Strategia ograniczała spadki, ale oddawała za to większość wzrostu.
3. **Koszty nie są głównym problemem.** Na BTC zjadły 83 USD z 1300 USD zysku, bo transakcje są
   rzadkie.
4. **Wygrywająca pozycja rośnie bez kontroli.** Limit ekspozycji działa tylko przy wejściu. Na ETH
   w 2017 r. jedna pozycja urosła tak, że jej wahania przekroczyły limit obsunięcia: bot został
   zatrzymany 7.05.2017, a pozycja zamknięta kill switchem 26.06.2017. Następna wersja musi
   przycinać pozycję w trakcie trzymania.

**Diagnostyka (dodana po pierwszym przebiegu, nie wpływa na ocenę).** Ten sam kod z ryzykiem
0,02% na transakcję, żeby limit obsunięcia nie zatrzymał bota:
[`results/time-series-momentum-0.1.0-diagnostyka.md`](results/time-series-momentum-0.1.0-diagnostyka.md).
Na ETH daje 25 transakcji, DSR 0,84 i PBO 0,22, czyli też nie przechodzi. Trzy transakcje dały
268 R z 270 R.

**Poprawka po pierwszym przebiegu.** Pierwszy przebieg sprawdzał limity strat tylko przy decyzjach
strategii, więc przeoczył obsunięcie ETH w trakcie trzymania pozycji (25% przy limicie 15%). To
był błąd kodu niezgodny z polityką ryzyka, a nie zmiana reguł strategii. Po poprawce limity są
sprawdzane co godzinę. Na BTC transakcje wariantu bazowego się nie zmieniły; na ETH z trzech
została jedna. Werdykt był w obu przebiegach ten sam.

**Sprawdzenie niezależne.** Osobny skrypt w numpy, bez kodu silnika, odtworzył 45 z 47 transakcji
z diagnostyki co do dnia, powodu i ceny. Dwie różnice wynikają ze zlecenia z ceną graniczną: gdy
otwarcie doby jest powyżej niej, silnik kupuje dopiero po powrocie ceny albo wcale.
