# ADR-B12: Alpaca paper dla akcji z USA

- **Status:** Zaakceptowany 23.12.2026. Właściciel poprosił o algorytm o niskiej i średniej
  częstotliwości z pozycjami trzymanymi przez dni, podłączony do Alpaki w trybie paper, z
  wyłącznikiem zamykającym wszystkie pozycje i z backtesterem.

## Kontekst

Siedem strategii na Krakenie nie przeszło bramki B2, głównie przez koszty. W Alpace handel
akcjami z USA jest bez prowizji, a konto paper może założyć każdy, podając tylko e-mail.

## Decyzja

1. **Akcje z USA na koncie paper w Alpace.** ADR-B05 (Kraken) zostaje w mocy dla
   kryptowalut; Alpaca jest drugim miejscem wykonania, a nie zamianą.
2. **Tylko paper.** Klient HTTP przyjmuje dwa adresy: `paper-api.alpaca.markets` i
   `data.alpaca.markets`. Adresu konta na prawdziwe pieniądze nie da się podać w konfiguracji.
   Zmiana wymaga nowego kodu, przeglądu i wyraźnej zgody właściciela.
3. **Własny cienki klient** zamiast `alpaca-py`: używamy kilkunastu zapytań, a błędy, ponowienia
   i identyfikatory zleceń muszą działać według naszych zasad.
4. **Handel akcjami, nie funduszami ETF.** Klient detaliczny z UE zwykle nie kupi
   amerykańskiego ETF-u, bo brakuje dokumentu KID. Bot ma więc od początku używać tego, co
   dałoby się kupić także na prawdziwym koncie. ETF na indeks służy najwyżej do pomiaru rynku.
5. **Całe konto należy do bota.** Wyłącznik zamyka wszystkie pozycje, także otwarte ręcznie.
6. **Klucze paper** nie dają dostępu do pieniędzy, więc nie czekają na sejf. Właściciel wpisuje
   je w terminalu komendą `aurex-bots stocks keys`, która sprawdza je w Alpace i zapisuje poza
   repozytorium, w `~/.config/aurex-bots`, jako pliki `alpaca_key_id` i `alpaca_secret_key` z
   prawami `600`. Na serwerze stosujemy ten sam układ plików. Do czatu, repozytorium i logów
   klucze nie trafiają nigdy, a AI ich nie czyta. Klucz konta na prawdziwe pieniądze podlega
   ADR-B07 bez zmian.

## Konsekwencje

- Symulacja Alpaki nie liczy dywidend, opłat regulacyjnych, poślizgu ani wpływu zlecenia na
  cenę. Wynik na koncie paper bywa więc inny niż na prawdziwym, w obie strony. Backtest liczy
  te koszty sam.
- Darmowe dane to historia od 2016 r. bez ostatnich 15 minut, a na żywo tylko kwotowania
  giełdy IEX. Do decyzji raz dziennie to wystarcza.
- Limity ryzyka dla akcji są w osobnym pliku polityki, bo jedna sesja dziennie i dziesiątki
  spółek wymagają innych wartości niż jedna para kryptowalut.
- Zdjęcie blokady po wyłączniku wymaga wpisania słowa w terminalu. Ponowne uwierzytelnienie z
  ADR-B06 dojdzie z konsolą (krok 14), a przed prawdziwymi pieniędzmi jest obowiązkowe.

## Odrzucone warianty

- **NautilusTrader jako adapter:** wersja, której używamy, nie ma adaptera Alpaki.
- **Zlecenie typu bracket z take-profitem:** strategie wychodzą według własnych reguł, więc
  po stronie Alpaki stoi tylko stop-loss (zlecenie OTO).

Źródła: [konto paper](https://docs.alpaca.markets/docs/paper-trading),
[zlecenia](https://docs.alpaca.markets/us/docs/orders-at-alpaca),
[dane historyczne](https://docs.alpaca.markets/reference/stockbars),
[opłaty regulacyjne](https://docs.alpaca.markets/us/docs/regulatory-fees).
