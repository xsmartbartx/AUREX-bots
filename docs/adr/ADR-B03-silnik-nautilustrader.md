# ADR-B03: Silnik NautilusTrader z przypiętą wersją

- **Status:** Proponowana, wdrożona w kroku 8 (21.12.2026) z wersją 1.231.0; akceptuje właściciel, scalając PR

## Kontekst

Ten sam kod strategii powinien działać w backteście, paper tradingu i na żywo, żeby wynik
backtestu był wiarygodny. Własny silnik zdarzeniowy to miesiące pracy.

## Decyzja

1. NautilusTrader (LGPL-3.0) jako silnik zdarzeniowy i warstwa adapterów giełd.
2. Framework jest tylko silnikiem wykonawczym. Logika ryzyka, polityka i decyzje zostają w
   naszym module `risk` (ADR-B06); strategia w Nautilus zamienia sygnały na `PositionIntent`
   i wysyła zlecenie wyłącznie na podstawie `RiskDecision`.
3. Wersja przypięta dokładnie w `pyproject.toml` (`==1.231.0`) i w `uv.lock`. Handel na żywo tylko na wersji, która przeszła nasze testy
   kontraktowe adapterów na nagranych odpowiedziach giełdy.
4. Stan na 21.12.2026: najnowsze stabilne wydanie na PyPI to 1.231.0; linia 2.0 jest w fazie
   release candidate. Domyślnie wybieramy stabilną linię 1.x i przechodzimy na 2.0 po wydaniu
   stabilnym i przejściu testów kontraktowych.

5. **Zmiana z 22.12.2026 (krok 10).** Tryb paper nie używa sandboxa Nautilusa, tylko własnej
   giełdy na niby (`execution.PaperVenue`). Powody: jej stan musi przeżyć restart bota i być
   niezależny od jego dziennika, żeby rekonsyliacja miała co porównywać, a wykonanie ma
   używać tego samego modelu kosztów co backtest. Strategia, `BotHost` i `risk` są te same;
   zmienia się tylko `ExecutionPort`. Backtest nadal działa na Nautilusie.
6. **Zmiana z 22.12.2026 (badanie na koszyku).** Backtest wielu par naraz liczy własny symulator
   (`quant_lab.basket`), a nie Nautilus. Powody: miliony świec par, na których bot przez
   większość czasu nie ma pozycji, przycinanie i wspólny limit w jednym hoście oraz wycofane
   pary. Strategie, `risk`, kill switch i model kosztów są te same. Symulator musi dawać na
   jednym instrumencie te same transakcje co Nautilus i pilnuje tego test. Na prawdziwych
   danych BTC i ETH z lat 2017–2025 (ceny zaokrąglone do dzisiejszego kroku) cztery strategie
   dały po 187 transakcji w obu silnikach.
   Różnią się dwie, zamknięte kill switchem: Nautilus bierze ostatnią cenę godziny, a symulator
   pierwszą cenę następnej. Backtest jednego instrumentu zostaje na Nautilusie.

## Konsekwencje

- Backtest i paper liczą wykonanie dwoma kawałkami kodu. Różnice pokaże przegląd tygodniowy
  (krok 17), a do tego czasu oba biorą opłaty, poślizg i opóźnienie z jednego pliku.

- Zależność od cyklu wydań NautilusTrader; aktualizacje tylko świadomie, przez PR z testami.
- LGPL-3.0: używamy biblioteki bez modyfikacji; przy dystrybucji oprogramowania innym osobom
  potrzebna weryfikacja obowiązków licencyjnych (dziś nie dotyczy, kapitał i system są prywatne).

## Odrzucone warianty

Gotowy framework jako cały system (ogranicza własny silnik ryzyka); platforma SaaS (oddanie
kluczy firmie trzeciej).
