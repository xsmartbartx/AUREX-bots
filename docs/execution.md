# Wykonanie zleceń

Moduł `execution` dostaje zlecenie, na które zgodził się `risk`, i odpowiada za to, żeby na
giełdzie był dokładnie taki stan, jaki z tego wynika: jedno zlecenie z jednej decyzji i
stop-loss na całą pozycję. Na razie działa tylko z giełdą na niby (tryb paper). Adapter do
prawdziwej giełdy powstanie w kroku 16 i będzie wymagał Twojej zgody.

## Jak to działa

`Executor` najpierw zapisuje zlecenie u siebie (SQLite), a dopiero potem je wysyła.
Resztę robi `sync()`, wywoływany przy każdym kwotowaniu i po starcie procesu:

1. pobiera nowe wykonania i losy otwartych zleceń,
2. anuluje to, co ma być anulowane,
3. wysyła to, czego giełda jeszcze nie potwierdziła,
4. pilnuje, żeby stop-loss obejmował całą pozycję,
5. porównuje swój zapis z giełdą.

Po awarii nie ma osobnej procedury. Ten sam przebieg kończy to, co zostało przerwane.

| Co się stało | Skutek |
| --- | --- |
| Nie wiadomo, czy zlecenie dotarło | Wysłanie jeszcze raz z tym samym `client_order_id`; giełda zna go i nie tworzy drugiego |
| Wejście nie dotarło przez 60 s | Przepada, bo sygnał jest nieaktualny. Gdyby dotarło później, zostanie anulowane |
| Proces padł między wejściem a stop-lossem | Stop-loss powstaje w pierwszym przebiegu po starcie |
| Wejście wykonało się w części | Stop-loss na wykonaną część, uzupełniany przy każdym kolejnym kawałku |
| Zadziałał stop-loss, a reszta wejścia czeka | Reszta wejścia jest anulowana, żeby nie odkupić pozycji |
| Wyjście nie wykonało się przez 60 s | Jest anulowane, a stop-loss wraca |
| Ktoś skasował stop-loss w panelu giełdy | Nowy stop-loss w najbliższym przebiegu |
| Giełda nie odpowiada, obce zlecenie, inna pozycja niż u nas | Rozbieżność; po 60 s (`reconciliation_tolerance_seconds`) `risk` wstrzymuje konto |

## Giełda na niby

`PaperVenue` dostaje prawdziwe kwotowania i liczy wykonanie ostrożnie:

- kupno po `ask`, sprzedaż po `bid`, z poślizgiem i opłatą taker z modelu kosztów,
- nigdy gorzej niż limit zlecenia i nigdy więcej naraz, niż stoi na najlepszej cenie,
- dopiero po opóźnieniu `latency_ms`,
- po przerwie w pracy stop-loss wykonuje się po pierwszej cenie, nawet dużo gorszej.

Gotówka, monety i zlecenia są w osobnym pliku, niezależnym od dziennika bota. Dzięki temu
uzgadnianie porównuje dwa zapisy, tak jak będzie z prawdziwą giełdą.

## Jak to sprawdzamy

- Test własności losuje ciągi poleceń, cen, częściowych wykonań, utraconych i spóźnionych
  odpowiedzi oraz padów procesu. Po każdym takim ciągu pozycja musi zgadzać się z giełdą,
  mieć pełną ochronę i dać się zamknąć. CI sprawdza 300 ciągów, a przed scaleniem kroku 10
  przeszło 6000.
- Próba z 22.12.2026 na żywych kwotowaniach BTC/USD (1766 w ok. 2 minuty): wejście,
  stop-loss, restart procesu, ręcznie skasowany stop-loss, wyjście. Stan zgadzał się na
  każdym etapie. Wynik wyniósł −11,15 USD przy pozycji ok. 700 USD, czyli prawie same opłaty.
- Druga próba tego samego dnia, już z dziennikiem (1281 kwotowań w ok. minutę): wejście,
  restart, kill switch poziomu 3, drugi restart. Pozycja zamknęła się jednym zleceniem po
  9 kwotowaniach, a blokada przetrwała restart. Wynik: −12,05 USD, z czego 11,15 USD to opłaty.

## Ograniczenia

- **Chwila bez ochrony przy wyjściu.** Na rynku spot stop-loss blokuje monety, więc na czas
  zlecenia wyjścia trzeba go zdjąć, najwyżej na 60 s.
- **Resztki.** Pozycji mniejszej niż minimum giełdy nie da się objąć stop-lossem ani sprzedać.
- **Odrzucony stop-loss.** Po trzech odrzuceniach moduł przestaje próbować i zgłasza
  rozbieżność. Taką pozycję po 2 minutach zamyka [`watchdog`](watchdog.md).
- **Tempo anulowania zleceń.** Kontrola zapowiedziana w [`compliance.md`](compliance.md)
  jeszcze nie istnieje; dojdzie najpóźniej z adapterem live.
- **Tylko spot i pozycje długie.** Perpetual wymaga innego rozliczania i osobnego adaptera.
