# Bot na akcje z USA (Alpaca, konto paper)

Decyzja i jej granice: [ADR-B12](adr/ADR-B12-alpaca-paper.md). Bot trzyma pozycje od kilku dni do
kilku tygodni, decyduje raz na sesję i handluje **wyłącznie na koncie paper**.

## Klucze

```bash
uv run aurex-bots stocks keys      # wpisz klucze konta paper, na ekranie ich nie widać
uv run aurex-bots stocks status    # stan konta, pozycje, zlecenia
```

Klucze leżą w `~/.config/aurex-bots`, poza repozytorium. Komenda odmawia klucza konta na prawdziwe
pieniądze i nie zapisuje pary, której Alpaca nie przyjęła.

## Wyłącznik

```bash
uv run aurex-bots stocks kill      # zamyka wszystkie pozycje, anuluje zlecenia, blokuje nowe
uv run aurex-bots stocks unlock    # zdejmuje blokadę po wpisaniu słowa
```

Wyłącznik zamyka całe konto, także pozycje otwarte ręcznie. Przy zamkniętej giełdzie zlecenia
czekają na otwarcie; wtedy trzeba uruchomić go jeszcze raz po otwarciu, żeby potwierdzić wynik.
**Sprawdzony tylko na atrapie Alpaki**, próba na koncie paper jest w planie poniżej.

## Historia do badania

```bash
uv run aurex-bots stocks history     # pobiera ceny; przerwane uruchom jeszcze raz, pójdzie dalej
uv run aurex-bots stocks candidates  # nazwy spółek, które mogły wejść do koszyka, bez cen
```

Dane trafiają do `data/stocks/history.duckdb`, poza repozytorium. Zakres dat pochodzi z pliku
badania i nie da się go zmienić z komendy, więc okres zamrożony nie jest pobierany.

- Najpierw ceny surowe wszystkich akcji z listy Alpaki, także wycofanych, a ceny skorygowane tylko
  dla spółek, które choć raz były wśród najpłynniejszych.
- Splity i dywidendy wynikają ze zmiany stosunku ceny skorygowanej do surowej. Dywidendy mniejsze
  niż zaokrąglenie do centa giną, co lekko zaniża wynik bota.
- Kod sprawdzony na atrapie Alpaki. Na prawdziwych danych jeszcze nie działał.

## Strategie

Kod: `src/aurex_bots/strategies/stocks.py`. Każda działa na koszyku najpłynniejszych spółek z danego
dnia, otwiera pozycje tylko wtedy, gdy szeroki rynek jest powyżej swojej długiej średniej, i zawsze
ustawia stop-loss.

| Strategia | Pomysł |
| --- | --- |
| `stock_momentum` | raz w tygodniu kupuje spółki, które najmocniej urosły w ostatnim roku |
| `stock_pullback` | kupuje krótkie spadki spółek w trendzie wzrostowym i sprzedaje odbicie |
| `stock_breakout` | kupuje szczyt z wielu miesięcy i trzyma do nowego dołka |

Żadna nie jest jeszcze sprawdzona na historii. Reguły, warianty i progi są w
[karcie badania](strategies/stock-study-2026-12.md), zapisanej **przed** pobraniem danych i przed
pierwszym wynikiem ([metodologia](validation-methodology.md)).

## Backtester

`src/aurex_bots/quant_lab/stocks.py` prowadzi bota sesja po sesji tą samą drogą co na koncie paper:
strategia, `risk`, zlecenie. Decyzja zapada na danych do wczorajszego zamknięcia, a wykonanie jest
dziś po cenie otwarcia. Symulator dolicza to, czego Alpaca paper nie liczy:

- opłatę, połowę spreadu, poślizg i wpływ zlecenia na cenę,
- lukę cenową na stop-lossie (sprzedaż po otwarciu, a nie po cenie stopu) i dodatkowy poślizg stopu,
- dywidendy po 15% podatku u źródła i splity razem z ułamkami akcji,
- spółki wycofane z giełdy: zwykle z małym potrąceniem, a po załamaniu kursu prawie całą stratę.

## Co dalej

1. Pobranie historii od 2016 r. do DuckDB komendą `stocks history` (kod gotowy, czeka na klucze) i
   przegląd nazw kandydatów. Potem kontrola kilku znanych splitów i dywidend.
2. Badanie komendą `stocks backtest`, dopiero po zatwierdzeniu limitów strat i po przeglądzie nazw
   kandydatów. Karta, ocena i raport są gotowe. Do progów doszło porównanie z trzymaniem SPY, bo na
   rosnącym rynku zarabia prawie wszystko.
3. Osobna polityka ryzyka dla akcji ([`config/risk-policy-stocks.yaml`](../config/risk-policy-stocks.yaml)):
   bez dźwigni, najwyżej 10% kapitału w jednej spółce. Zapisana; limity strat (5% dziennie, 20%
   obsunięcia) czekają na zatwierdzenie przez właściciela.
4. Bot na koncie paper: raz dziennie po otwarciu, wejście jako zlecenie OTO ze stop-lossem,
   uzupełnianie brakujących stopów, zdejmowanie stopu przed splitem.
5. Próba wyłącznika na koncie paper, potem praca bez przerwy na serwerze.
