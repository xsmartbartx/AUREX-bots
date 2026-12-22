# ADR-B04: Magazyny danych i zdarzenia

- **Status:** Proponowana (21.12.2026)

## Decyzja

| Dane | Magazyn | Powód |
| --- | --- | --- |
| Zlecenia, transakcje, pozycje, dziennik zdarzeń, audyt | PostgreSQL | Transakcje ACID; dziennik tylko do dopisywania |
| Szeregi czasowe (świece, migawki wyniku) | TimescaleDB (rozszerzenie PostgreSQL) | Ten sam stack co AUREX |
| Zdarzenia między procesami | Valkey Streams | Proste na start; zamiana na Kafka/NATS dopiero przy potrzebie |
| Historia do badań | Parquet + DuckDB | Szybkie analizy lokalne, wersjonowanie zbiorów |

## Uzupełnienie z 22.12.2026: SQLite do końca paper tradingu

Bot paper trzyma zlecenia, wykonania i dziennik w plikach SQLite, po jednym katalogu na bota.
Powody: jeden proces zapisuje, nie ma serwera do utrzymania, a transakcje ACID i blokada zmian
działają tak samo. PostgreSQL wejdzie, gdy z tych danych zacznie korzystać drugi proces, czyli
najpóźniej z konsolą (krok 14). Dziennik przeniesie się zdarzenie po zdarzeniu razem ze
skrótami, więc po przeniesieniu da się sprawdzić, że nic się nie zmieniło.

## Konsekwencje

- `ledger` nie nadpisuje zdarzeń; korekty to nowe zdarzenia.
- Pliki danych są poza repozytorium (`.gitignore`), z raportem jakości przy każdym zbiorze.
