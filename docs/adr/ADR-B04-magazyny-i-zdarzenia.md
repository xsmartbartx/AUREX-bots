# ADR-B04: Magazyny danych i zdarzenia

- **Status:** Proponowana (21.12.2026)

## Decyzja

| Dane | Magazyn | Powód |
| --- | --- | --- |
| Zlecenia, transakcje, pozycje, dziennik zdarzeń, audyt | PostgreSQL | Transakcje ACID; dziennik tylko do dopisywania |
| Szeregi czasowe (świece, migawki wyniku) | TimescaleDB (rozszerzenie PostgreSQL) | Ten sam stack co AUREX |
| Zdarzenia między procesami | Valkey Streams | Proste na start; zamiana na Kafka/NATS dopiero przy potrzebie |
| Historia do badań | Parquet + DuckDB | Szybkie analizy lokalne, wersjonowanie zbiorów |

## Konsekwencje

- `ledger` nie nadpisuje zdarzeń; korekty to nowe zdarzenia.
- Pliki danych są poza repozytorium (`.gitignore`), z raportem jakości przy każdym zbiorze.
