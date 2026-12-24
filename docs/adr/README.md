# Decyzje architektoniczne (ADR)

Format: kontekst, decyzja, konsekwencje, odrzucone warianty. Status „Proponowana” oznacza, że
decyzja czeka na akceptację właściciela; kod może już ją realizować, jeśli da się ją łatwo zmienić.

| ADR | Decyzja | Faza | Status |
| --- | --- | --- | --- |
| ADR-0013 (repozytorium AUREX) | Boty jako osobny projekt; AUREX bez wykonywania zleceń | F0 | Proponowana; treść w [`../architecture.md`](../architecture.md) |
| [ADR-B01](ADR-B01-granica-projektu-i-api-aurex.md) | Granica projektu i kontrakt z API AUREX | F0 | Proponowana |
| [ADR-B02](ADR-B02-procesy-strefy-watchdog.md) | Procesy, strefy sieciowe, `watchdog` na osobnym serwerze | F0 | Proponowana |
| [ADR-B03](ADR-B03-silnik-nautilustrader.md) | Silnik NautilusTrader, wersja przypięta, testy kontraktowe adapterów | F0 | Proponowana |
| [ADR-B04](ADR-B04-magazyny-i-zdarzenia.md) | PostgreSQL z TimescaleDB, Valkey Streams, Parquet z DuckDB | F0 | Proponowana |
| [ADR-B05](ADR-B05-pierwszy-rynek-i-gielda.md) | Pierwszy rynek i giełda | F0 | Zaakceptowany (Kraken) |
| [ADR-B06](ADR-B06-risk-jedyna-droga-do-zlecen.md) | `risk` jako jedyna droga do zleceń | F0 | Proponowana; wdrożona w kodzie |
| [ADR-B07](ADR-B07-klucze-i-sekrety.md) | Klucze i sekrety: tylko handel, lista IP, subkonta, sejf | F0 | Proponowana |
| ADR-B08 | Metodyka walidacji i bramki cyklu życia | F2 | Planowana |
| ADR-B09 | Rola AI: cechy i wyjaśnienia, nigdy zlecenia | F4 | Planowana |
| ADR-B10 | Weryfikacja źródeł sygnałów i progi statusów | F4 | Planowana |
| ADR-B11 | Usługa dla użytkowników onenexora: odłożona do opinii prawnej | F6 | Planowana |
| [ADR-B12](ADR-B12-alpaca-paper.md) | Alpaca paper dla akcji z USA; adres konta na prawdziwe pieniądze poza kodem | F2 | Zaakceptowany |
| [ADR-B13](ADR-B13-konsola.md) | Konsola bota na akcje: bez kluczy, prośby podpisane hasłem, wejście przez tunel | F2 | Proponowana; wdrożona w kodzie |
