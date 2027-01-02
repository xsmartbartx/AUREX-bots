# ADR-B01: Granica projektu i kontrakt z API AUREX

- **Status:** Proponowana (21.12.2026)
- **Powiązane:** ADR-0013 (AUREX), ADR-0012 (AUREX: terminal bez wykonywania zleceń), ADR-0010 (rejestr licencji)

## Kontekst

AUREX jest terminalem analitycznym i z definicji nie wykonuje zleceń. Boty przechowują klucze,
działają 24/7 i składają zlecenia bez udziału człowieka, więc mają inny model bezpieczeństwa i
inny cykl wydań.

## Decyzja

1. `aurex-bots` to osobne repozytorium, wdrożenie, baza danych i sejf kluczy.
2. Boty korzystają z AUREX wyłącznie przez jego publiczne, wersjonowane API, kontem serwisowym
   tylko do odczytu. Brak wspólnej bazy danych i brak importów kodu między projektami.
3. Dane do składania zleceń (ceny, arkusz) boty pobierają bezpośrednio z giełdy lub od brokera,
   nie z AUREX. Analizy AUREX są cechami, nie źródłem cen.
4. Terminal AUREX pokazuje widżet botów tylko do odczytu. Jedyna akcja z terminala to
   „wstrzymaj wszystko” (zmniejsza ryzyko). Jedno logowanie przez OIDC onenexora.
5. Klient API AUREX powstanie w module `integration` w fazie F4. Odpowiedzi są walidowane
   schematem i nie są przekazywane dalej w surowej postaci.

## Konsekwencje

- AUREX musi utrzymać stabilne, wersjonowane API analiz (jego zasada API-first).
- Rejestr licencji AUREX musi zapisać prawo do użycia danych w automatycznym handlu.
- Fazy F0–F3 botów nie zależą od AUREX; F4 wymaga etapu 2 AUREX.

## Odrzucone warianty

Moduł wewnątrz terminala AUREX (łamie ADR-0012, wspólna awaria i klucze w aplikacji publicznej).
