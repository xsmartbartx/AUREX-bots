# Bezpieczeństwo, infrastruktura i operacje

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

**Klucze do giełd są najcenniejszym zasobem systemu, więc mają minimalne uprawnienia, osobną strefę i tylko dwóch użytkowników: awaryjny watchdog z własnym kluczem oraz moduł `execution`.** Reszta tej sekcji to model zagrożeń, infrastruktura startowa i procedury awaryjne.

**Klucze i konta.**

- Klucz API tylko do handlu: bez wypłat i przelewów, z listą dozwolonych adresów IP serwera.
- Osobne subkonto na bota lub grupę botów, z ograniczonym kapitałem.
- Klucze wpisujesz Ty, w konsoli, prosto do sejfu (HashiCorp Vault lub menedżer sekretów chmury). Nigdy do repozytorium, czatu, logów ani zmiennych CI.
- Rotacja co 90 dni i natychmiast po incydencie. `watchdog` dostaje osobny klucz, a jego kod umie tylko anulować i zamykać.

**Strefy sieciowe.**

| Strefa | Zawartość | Zasady dostępu |
| --- | --- | --- |
| Internet | Konsola, API, widżet w AUREX | OIDC i role; akcje zwiększające ryzyko z ponownym uwierzytelnieniem |
| Aplikacja | `api`, `signal-hub`, `quant-lab`, `analysis` | Brak dostępu do kluczy giełdowych |
| Wykonanie | `strategy-runtime`, `risk`, `execution` | Brak ruchu przychodzącego z internetu; wyjście tylko do giełd z listy |
| Nadzór | `watchdog` na osobnym serwerze u innego dostawcy | Własny kanał alertów i własny klucz |
| Dane | PostgreSQL z TimescaleDB, Valkey, pliki Parquet, sejf | Tylko sieć wewnętrzna; szyfrowanie |

**Zagrożenia specyficzne dla botów.** Uzupełniają model zagrożeń AUREX (T-01 do T-16).

| ID | Zagrożenie | Kontrola |
| --- | --- | --- |
| TB-01 | Kradzież klucza API | Brak wypłat, lista IP, sejf, rotacja, alert na zlecenia spoza systemu |
| TB-02 | Podrobiony sygnał z webhooka lub Telegrama | Sekret i lista IP, walidacja schematu, kwarantanna źródeł, limity `risk` |
| TB-03 | Prompt injection w newsach | Model językowy bez narzędzi do zleceń; tylko cechy |
| TB-04 | Bot w pętli składający zlecenia | Limit częstotliwości, wyłączniki, `watchdog` |
| TB-05 | Rozjazd stanu z giełdą | Rekonsyliacja, pauza konta |
| TB-06 | Złośliwa zależność w łańcuchu dostaw | Przypięte wersje, audyt zależności, weryfikacja podpisów wydań |
| TB-07 | Przejęcie konta w konsoli | WebAuthn, ponowne uwierzytelnienie, 24-godzinna karencja na wzrost ryzyka, alert o logowaniu |
| TB-08 | Awaria giełdy lub jej API | Stop-lossy po stronie giełdy, automatyczne anulowanie po rozłączeniu, runbook |

**Infrastruktura na start.**

- Docker Compose na dedykowanym serwerze w UE; `watchdog` na drugim serwerze u innego dostawcy.
- Synchronizacja czasu (chrony), bo giełdy odrzucają żądania z przesuniętym znacznikiem czasu.
- Kopia bazy co 24 godziny plus ciągły zapis WAL; test odtworzenia w każdym cyklu wydań.
- Wdrożenie tylko przy zamkniętych pozycjach albo z aktywnymi stop-lossami po stronie giełdy. Po wdrożeniu rekonsyliacja, potem wznowienie botów.

**Monitoring.** Grafana pokazuje wynik, ekspozycję, wykorzystanie limitów, poślizg, opóźnienia i błędy API. Alerty idą na Telegram i telefon; opis: [`monitoring.md`](monitoring.md). Logi mają schemat repozytorium: timestamp, module, event, severity, details; poziomy INFO, WARN, ERROR, SECURITY.

**Runbooki** w `docs/runbooks/`: awaria giełdy, nieświeże dane, bot w pętli, rozbieżność rekonsyliacji, wyciek klucza, przekroczenie obsunięcia, wdrożenie przy otwartych pozycjach. Każdy ma wyzwalacz, pierwsze 5 minut, decyzję, powrót do pracy i wpis do dziennika.

**Testy i CI.** Progi jak w AUREX: pokrycie 80% ogółem i 90% dla modułów krytycznych (`risk`, `execution`, `ledger`, `core`, `validation`, `security`). Do tego testy kontraktowe adapterów na nagranych odpowiedziach, testy własności dla `risk` (żadna sekwencja intencji nie przekracza limitów) i ćwiczenie kill switcha przed każdym wydaniem na żywo.
