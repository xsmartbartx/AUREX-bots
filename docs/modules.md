# Moduły

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

| Moduł | Warstwa | Odpowiada za | Nie może |
| --- | --- | --- | --- |
| `core` | Core | Modele domeny (instrument, sygnał, intencja, zlecenie, transakcja, pozycja), kwoty w arytmetyce dziesiętnej, czas UTC, błędy | Zawierać logiki biznesowej |
| `market-data` | Moduły | Strumienie cen i arkusza zleceń z giełdy, historia, kontrola jakości i świeżości | Podać przeterminowanych danych bez flagi |
| `signal-hub` | Moduły | Pobieranie, normalizacja i deduplikacja sygnałów; wirtualny handel na każdym sygnale; karta wyników źródła | Przekazać sygnału ze źródła bez statusu „zatwierdzone” |
| `quant-lab` | Moduły | Badania, backtest, cechy point-in-time, trening modeli, rejestr modeli | Wdrożyć modelu z pominięciem bramek |
| `strategies` | Moduły | Reguły strategii jako czysta logika: zamknięta świeca na wejściu, propozycja na wyjściu | Znać giełdy, konta ani wielkości pozycji |
| `strategy-runtime` | Moduły | Uruchamianie botów na silniku; wynikiem jest intencja pozycji, nie zlecenie | Wysyłać zleceń bezpośrednio |
| `risk` | Moduły, krytyczny | Wielkość pozycji, limity, wyłączniki, kontrola przed każdym zleceniem | Zostać pominięty; zmieniać logiki strategii |
| `execution` | Moduły, krytyczny | Zlecenia, idempotencja, rekonsyliacja z giełdą, adaptery paper i live ([opis](execution.md)) | Przyjąć zlecenia bez decyzji `risk` |
| `ledger` | Moduły, krytyczny | Niezmienny dziennik zdarzeń, pamięć bota po restarcie, wynik, raporty, eksport do rozliczeń ([opis](ledger.md)) | Nadpisać zdarzenia |
| `paper` | Moduły | Składa bota na niby z gotowych modułów i trzyma jego pliki w jednym katalogu | Znać giełdę; złożyć prawdziwe zlecenie |
| `watchdog` | Moduły, krytyczny, osobny host | Nadzór pracy, kill switch, awaryjne zamykanie pozycji ([opis](watchdog.md)) | Otworzyć pozycji; zdjąć blokady |
| `monitoring` | Moduły | Alerty na Telegram i telefon, wskaźniki dla Grafany ([opis](monitoring.md)) | Sterować botem; zatrzymać handel swoją awarią |
| `integration` | Platforma | Jedyne wyjście do sieci: adaptery giełd, API AUREX, źródła sygnałów, powiadomienia | Przekazywać surowych odpowiedzi dalej |
| `analysis` | Platforma | Inferencja modeli ML; cechy z modeli językowych (np. klasyfikacja newsów) przez `integration` | Mieć jakąkolwiek drogę do zleceń |
| `processing` | Platforma | Deterministyczne obliczenia: wskaźniki, cechy, wynik, miary ryzyka | Czytać i pisać zasobów zewnętrznych |
| `validation`, `logging` | Platforma | Schematy na każdej granicy; logi w schemacie repozytorium; dziennik audytu | Zapisywać kluczy, tokenów i danych osobowych |
| `security` | Security | Tożsamość (OIDC onenexora), role, ponowne uwierzytelnienie, dostęp do sejfu kluczy | Zmieniać logiki biznesowej |
| `stocks` | Moduły | Bot na akcje w Alpace: sesja, wejścia, stop-lossy, strażnik i wyłącznik ([opis](stocks.md)) | Dotknąć konta na prawdziwe pieniądze |
| `control` | Moduły | Skrzynka próśb właściciela, podpis z hasła, stan bota dla panelu ([ADR-B13](adr/ADR-B13-konsola.md)) | Wykonać start albo zdjęcie blokady bez ważnego podpisu |
| `console` | Interfejs | Panel i konsola bota na akcje w przeglądarce ([opis](stocks.md#panel-i-konsola)) | Mieć kluczy giełdy; pisać w dziennikach bota |
| `api` | Interfejs | REST i WebSocket dla widżetu w AUREX | Udostępnić akcji zwiększającej ryzyko bez ponownego uwierzytelnienia |
| `pipeline` | Pipeline | CI/CD; harmonogram: dane historyczne, retrening, raporty nocne | Zawierać logiki biznesowej |

## Model danych

| Encja | Kluczowe pola |
| --- | --- |
| Instrument | Identyfikator wewnętrzny, giełda, symbol, typ (spot, perpetual), waluta, krok ceny i ilości, status |
| Konto i subkonto | Giełda, odnośnik do klucza w sejfie (nigdy sam klucz), przydzielony kapitał, limity |
| Bot | Strategia, wersja kodu, wersja modelu, tryb L0–L3, etap cyklu życia, budżet ryzyka |
| Sygnał | Źródło, czas odbioru, instrument, kierunek, wejście, stop, cele, horyzont, hash treści, status parsowania |
| Karta wyników źródła | Okno, liczba sygnałów, wartość oczekiwana z przedziałem ufności, obsunięcie, status |
| Intencja | Bot, instrument, pozycja docelowa, uzasadnienie, odnośniki do cech i sygnałów |
| Decyzja ryzyka | Intencja, wynik (akceptacja, przycięcie, odrzucenie), sprawdzone limity, powód |
| Zlecenie | Identyfikator klienta, typ, cena, ilość, stop-loss, status, znaczniki czasu |
| Transakcja | Zlecenie, cena, ilość, prowizja, czas giełdy, czas odbioru |
| Pozycja | Konto, instrument, ilość, średnia cena, wynik niezrealizowany |
| Migawka wyniku | Bot, konto, czas, kapitał, wynik zrealizowany i niezrealizowany |
| Zdarzenie kill switch | Poziom, wyzwalacz, inicjator, czas, stan przed i po |
| Wersja modelu i eksperyment | Wersja danych, kod, parametry, metryki, liczba prób, etap |
| Zdarzenie audytu | Aktor, akcja, obiekt, czas, wynik |
