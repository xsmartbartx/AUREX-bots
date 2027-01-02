# ADR-B07: Klucze i sekrety

- **Status:** Proponowana (21.12.2026)

## Decyzja

1. Klucz API giełdy wyłącznie z prawem handlu: bez wypłat i przelewów, z listą dozwolonych
   adresów IP serwera.
2. Osobne subkonto na bota lub grupę botów, z ograniczonym kapitałem.
3. Klucze wpisuje właściciel w konsoli, prosto do sejfu (HashiCorp Vault lub menedżer
   sekretów chmury). Nigdy do repozytorium, czatu, logów ani zmiennych CI. Modele domeny
   przechowują tylko odnośnik `vault://...` (`Account.vault_key_ref`).
4. Rotacja co 90 dni i natychmiast po incydencie. `watchdog` ma osobny klucz; jego kod umie
   tylko anulować zlecenia i zamykać pozycje.
5. Logi maskują pola o nazwach wskazujących na sekret (`aurex_bots.platform.logging.redact`).
   CI sprawdza repozytorium pod kątem kluczy prywatnych i zawiera audyt zależności.

## Uzupełnienie z 22.12.2026: tokeny kanałów alertów

Tokeny Telegrama i Pushovera nie dają dostępu do pieniędzy, więc nie czekają na sejf. Właściciel
zapisuje je na serwerze jako pliki z prawami `600`, a program odrzuca plik dostępny dla innych
(`aurex_bots.platform.secrets`). Klucze giełdy dalej wymagają sejfu.

## Konsekwencje

- Do fazy F3 (pilot na żywo) system nie potrzebuje żadnych kluczy: backtest i paper trading
  działają na danych publicznych.
