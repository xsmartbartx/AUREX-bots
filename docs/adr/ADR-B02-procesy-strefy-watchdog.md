# ADR-B02: Procesy, strefy sieciowe i watchdog na osobnym serwerze

- **Status:** Proponowana (21.12.2026)

## Kontekst

Awaria serwera przy otwartych pozycjach nie może zostawić konta bez nadzoru. Klucze giełdowe
nie mogą być osiągalne z części systemu wystawionej do internetu.

## Decyzja

| Strefa | Procesy | Zasady |
| --- | --- | --- |
| Internet | konsola, API, widżet w AUREX | OIDC i role; akcje zwiększające ryzyko z ponownym uwierzytelnieniem |
| Aplikacja | `api`, `signal-hub`, `quant-lab`, `analysis` | Brak dostępu do kluczy giełdowych |
| Wykonanie | `strategy-runtime`, `risk`, `execution` | Brak ruchu przychodzącego z internetu; wyjście tylko do giełd z listy |
| Nadzór | `watchdog` na osobnym serwerze u innego dostawcy | Własny klucz (tylko anulowanie i zamykanie), własny kanał alertów |
| Dane | PostgreSQL z TimescaleDB, Valkey, Parquet, sejf | Tylko sieć wewnętrzna; szyfrowanie |

Na start: Docker Compose na dedykowanym serwerze w UE, `watchdog` na drugim serwerze. Czas
synchronizowany przez chrony.

## Uzupełnienie z 22.12.2026: strażnik przed zakupem drugiego serwera

Strażnik powstał jako osobny program z własnym dziennikiem, strumieniem cen i odczytem konta.
Na etapie paper działa na tym samym komputerze i łączy się z botem przez plik. Kod strażnika
zna tylko interfejs kanału (`Channel`) i konta (`AccountGuard`), więc przejście na drugi serwer
oznacza nowe implementacje tych dwóch elementów, a nie zmianę reguł.

## Konsekwencje

- Dwa serwery od fazy F2 (koszt do ujęcia w budżecie miesięcznym).
- Wdrożenia tylko przy zamkniętych pozycjach albo z aktywnymi stop-lossami po stronie giełdy.
