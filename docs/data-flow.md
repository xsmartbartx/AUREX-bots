# Przepływ danych i zleceń

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

## Przepływ jednego zlecenia

1. `market-data` publikuje nową świecę lub zmianę arkusza. `signal-hub` publikuje zatwierdzony sygnał.
2. `strategy-runtime` łączy dane, sygnały i predykcje z `analysis` w intencję: instrument, docelowa pozycja, uzasadnienie.
3. `risk` liczy wielkość pozycji i sprawdza wszystkie limity. Odrzucenie trafia do `ledger` z powodem.
4. Zaakceptowana intencja staje się zleceniem z ceną graniczną i stop-lossem.
5. W trybie L1 zlecenie czeka na Twoje zatwierdzenie w konsoli. Tuż przed wysłaniem `risk` ocenia intencję ponownie na bieżącym stanie konta i limitach. Jeśli ponowna ocena odrzuci intencję, zatwierdzone wcześniej zlecenie nie jest wysyłane, a odrzucenie trafia do `ledger` z powodem. Jeśli zmieni się ilość lub cena, zmienione zlecenie wymaga ponownego zatwierdzenia.
6. `execution` wysyła zlecenie z unikalnym identyfikatorem klienta i od razu stawia stop-loss po stronie giełdy.
7. Potwierdzenia i transakcje zasilają `ledger`. Rekonsyliacja co 15–30 s porównuje stan z giełdą.
8. `watchdog` niezależnie pilnuje pulsu, wyniku i ekspozycji. Może zatrzymać system i zamknąć pozycje.

## Weryfikacja sygnału

**Jak sygnał staje się wiarygodny.**

1. **Walidacja i normalizacja.** Schemat, mapowanie instrumentu na identyfikator wewnętrzny, odrzucenie sygnałów niejednoznacznych.
2. **Czas odbioru z naszego zegara.** Nigdy czas deklarowany przez źródło. To blokuje sygnały dopisywane po fakcie.
3. **Odcisk treści i wykrywanie usunięć.** Hash każdej wiadomości pozwala wykryć edycję treści. Samo usunięcie wymaga osobnego mechanizmu: dla Telegrama i Discorda zdarzenia usunięcia z oficjalnego API oraz okresowe sprawdzanie zapisanych identyfikatorów wiadomości; dla API dostawców okresowe porównanie zapisanych identyfikatorów z historią, o ile dostawca ją udostępnia. **Ograniczenie:** webhook TradingView nie daje dostępu do historii alertów, podobnie jak część API, więc usunięcia po stronie takiego źródła nie wykryjemy. Ocena opiera się wtedy wyłącznie na naszym zapisie odbioru, którego źródło nie może zmienić, a karta wyników pokazuje, że kontroli usunięć brak. Każde wykryte usunięcie lub edycja po fakcie obniża status źródła do „zawieszone” do przeglądu. Reguła nie obejmuje alertów AUREX i kalendarza wydarzeń: odwołanie lub przesunięcie wydarzenia to zwykła aktualizacja, która zmienia okno blokady, a nie ocenę źródła (szczegóły w ADR-B10, faza F4).
4. **Wirtualne wykonanie.** Cena z chwili odbioru plus realne opóźnienie, prowizja, spread, poślizg i finansowanie.
5. **Karta wyników źródła.** Liczba sygnałów, trafność, średni wynik w R, wartość oczekiwana z 95% przedziałem ufności, profit factor, obsunięcie, opóźnienie, korelacja z innymi źródłami, zanik skuteczności w czasie.
6. **Status.** Kwarantanna, obserwowane, zatwierdzone, zawieszone. Awans wymaga co najmniej 100 sygnałów i dodatniej dolnej granicy przedziału ufności po kosztach. Zawieszenie jest automatyczne, gdy wynik z ostatnich 50 sygnałów spada poniżej progu.
7. **Waga, nie rozkaz.** Zatwierdzone źródło wchodzi do strategii jako cecha z wagą zależną od wiarygodności. O wejściu decyduje meta-model i silnik ryzyka.
