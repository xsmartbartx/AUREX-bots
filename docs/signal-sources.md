# Źródła sygnałów

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

**Żadne źródło sygnałów nie jest „sprawdzone”, dopóki nasz system sam go nie sprawdzi.** Każdy sygnał przechodzi wirtualny handel z pełnymi kosztami. Na prawdziwe zlecenia wpływają tylko źródła z dodatnią i istotną statystycznie wartością oczekiwaną.

| Źródło | Co daje | Jak pobieramy | Główne ryzyko |
| --- | --- | --- | --- |
| Analizy AUREX | Sentyment i streszczenia newsów z dowodami, scenariusze Macro Agent, Market Impact Graph, fundamenty, alerty Thesis Monitor | API AUREX, konto serwisowe tylko do odczytu | Opóźnienie; licencja danych źródłowych |
| Twoje alerty TradingView | Sygnały z Twoich skryptów Pine | Webhook z sekretem w treści i listą dozwolonych adresów IP nadawcy | Podrobiony webhook |
| Płatni dostawcy sygnałów | Sygnały z historią potwierdzoną przez stronę trzecią | API dostawcy, gdy licencja pozwala na użycie automatyczne | Wyniki pokazywane wybiórczo; warunki licencji |
| Kanały Telegram i Discord | Sygnały społeczności | Oficjalne API, tylko kanały, do których masz prawo | Wysokie: pump & dump, kasowanie przegranych wpisów |
| Dane derywatów krypto | Stopy finansowania, otwarte pozycje, likwidacje, bazis | Publiczne API giełd | Niskie |
| Kalendarz wydarzeń | Okna blokady przed publikacjami makro i decyzjami banków centralnych | AUREX i kalendarz ekonomiczny | Niskie |

**Jak sygnał staje się wiarygodny.**

1. **Walidacja i normalizacja.** Schemat, mapowanie instrumentu na identyfikator wewnętrzny, odrzucenie sygnałów niejednoznacznych.
2. **Czas odbioru z naszego zegara.** Nigdy czas deklarowany przez źródło. To blokuje sygnały dopisywane po fakcie.
3. **Odcisk treści i wykrywanie usunięć.** Hash każdej wiadomości pozwala wykryć edycję treści. Samo usunięcie wymaga osobnego mechanizmu: dla Telegrama i Discorda zdarzenia usunięcia z oficjalnego API oraz okresowe sprawdzanie zapisanych identyfikatorów wiadomości; dla API dostawców okresowe porównanie zapisanych identyfikatorów z historią, o ile dostawca ją udostępnia. **Ograniczenie:** webhook TradingView nie daje dostępu do historii alertów, podobnie jak część API, więc usunięcia po stronie takiego źródła nie wykryjemy. Ocena opiera się wtedy wyłącznie na naszym zapisie odbioru, którego źródło nie może zmienić, a karta wyników pokazuje, że kontroli usunięć brak. Każde wykryte usunięcie lub edycja po fakcie obniża status źródła do „zawieszone” do przeglądu. Reguła nie obejmuje alertów AUREX i kalendarza wydarzeń: odwołanie lub przesunięcie wydarzenia to zwykła aktualizacja, która zmienia okno blokady, a nie ocenę źródła (szczegóły w ADR-B10, faza F4).
4. **Wirtualne wykonanie.** Cena z chwili odbioru plus realne opóźnienie, prowizja, spread, poślizg i finansowanie.
5. **Karta wyników źródła.** Liczba sygnałów, trafność, średni wynik w R, wartość oczekiwana z 95% przedziałem ufności, profit factor, obsunięcie, opóźnienie, korelacja z innymi źródłami, zanik skuteczności w czasie.
6. **Status.** Kwarantanna, obserwowane, zatwierdzone, zawieszone. Awans wymaga co najmniej 100 sygnałów i dodatniej dolnej granicy przedziału ufności po kosztach. Zawieszenie jest automatyczne, gdy wynik z ostatnich 50 sygnałów spada poniżej progu.
7. **Waga, nie rozkaz.** Zatwierdzone źródło wchodzi do strategii jako cecha z wagą zależną od wiarygodności. O wejściu decyduje meta-model i silnik ryzyka.

**Bezpieczeństwo sygnałów.** Treść z Telegrama, newsów i webhooków jest niezaufana. Model językowy może ją klasyfikować, ale nie ma narzędzia, które składa zlecenie (tak jak w ADR-0007 AUREX). Webhook bez poprawnego sekretu jest odrzucany i logowany jako zdarzenie SECURITY.

## Sygnał we wspólnym formacie

Wartości są przykładowe (instrument zmieniony z Binance na Kraken, zob. ADR-B05). Schemat w kodzie: `aurex_bots.core.models.Signal`; `content_hash` ma pełne 64 znaki szesnastkowe. Pole `source_claimed_at` jest zapisywane, ale do oceny źródła liczy się tylko `received_at`.

```json
{
  "signal_id": "sig-2026-12-21-000123",
  "source_id": "tradingview-trend-btc",
  "received_at": "2026-12-21T09:15:02.481Z",
  "source_claimed_at": "2026-12-21T09:15:00Z",
  "instrument_id": "BTC/USD.KRAKEN",
  "direction": "long",
  "entry": {"type": "limit", "price": "100000.0"},
  "stop_loss": "98000.0",
  "targets": ["104000.0"],
  "horizon": "PT48H",
  "confidence": null,
  "content_hash": "sha256:67731f55838cdfcb94bdaa5180d8c59311aa4f7c3ba5d522db8f9cd10c766074",
  "parse_status": "valid"
}
```
