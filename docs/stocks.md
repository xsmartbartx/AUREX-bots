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

1. Pobranie historii od 2016 r. do DuckDB: świece surowe i skorygowane, splity, dywidendy, także
   spółki dziś nienotowane. Bez ostatnich 12 miesięcy, które są okresem zamrożonym.
2. Badanie: `quant_lab/stock_study.py` na wspólnej ocenie z `quant_lab/evaluation.py`, karta w
   `docs/strategies/` i plik w `config/research/`, zapisane przed wynikiem. Do progów dochodzi
   porównanie ze zwykłym trzymaniem indeksu, bo na rosnącym rynku zarabia prawie wszystko.
3. Osobna polityka ryzyka dla akcji ([`config/risk-policy-stocks.yaml`](../config/risk-policy-stocks.yaml)):
   bez dźwigni, najwyżej 10% kapitału w jednej spółce. Zapisana; limity strat (5% dziennie, 20%
   obsunięcia) czekają na zatwierdzenie przez właściciela.
4. Bot na koncie paper: raz dziennie po otwarciu, wejście jako zlecenie OTO ze stop-lossem,
   uzupełnianie brakujących stopów, zdejmowanie stopu przed splitem.
5. Próba wyłącznika na koncie paper, potem praca bez przerwy na serwerze.
