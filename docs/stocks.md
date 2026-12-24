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
uv run aurex-bots stocks unlock    # zdejmuje blokadę konta po wpisaniu słowa
uv run aurex-bots stocks resume    # zdejmuje blokadę w dzienniku bota, gdy bot jest zatrzymany
```

Wyłącznik zamyka całe konto, także pozycje otwarte ręcznie. Przy zamkniętej giełdzie zlecenia
czekają na otwarcie; wtedy trzeba uruchomić go jeszcze raz po otwarciu, żeby potwierdzić wynik.
**Sprawdzony tylko na atrapie Alpaki**, próba na koncie paper jest w planie poniżej.

## Bot

```bash
cp config/bots/stocks-paper-01.example.yaml config/bots/stocks-paper-01.yaml
uv run aurex-bots stocks run       # działa, aż go zatrzymasz (Ctrl+C)
```

W przykładzie bot jest na etapie `draft` i komenda go nie uruchomi. **Pierwszy start tylko pokazuje
konto:** bot jest wstrzymany i nic nie kupi, dopóki nie zatrzymasz go i nie potwierdzisz zgody komendą
`stocks resume`. Tak samo zachowa się, gdy straci swój dziennik. **Bot działał dotąd tylko na atrapie Alpaki, nigdy na koncie paper.**

Przebieg sesji, w czasie nowojorskim:

| Kiedy | Co robi bot |
| --- | --- |
| od 8:45 | pobiera ceny z około półtora roku i liczy sygnały na danych do wczoraj |
| 9:35–10:05 | sprzedaje i kupuje; w każdą spółkę próbuje wejść raz na sesję |
| do 15:50 | powtarza niewykonaną sprzedaż |
| przez cały czas | co 30 sekund porównuje konto ze swoim dziennikiem i pilnuje stop-lossów |

Zasady, które wynikają z działania Alpaki:

- Wejście to zlecenie OTO ze stop-lossem, ważne do odwołania, bo stop ze zlecenia dziennego wygasa
  po sesji. Niewykonane wejście bot sam anuluje po 10 minutach.
- Stop z OTO włącza się dopiero po pełnym wykonaniu wejścia. Częściowe wejście bot anuluje po
  minucie i stawia osobny stop na to, co kupił. Przez tę minutę pozycja jest bez stop-lossa.
- Alpaca nie zmienia ceny takiego stopu przy splicie. Bot zdejmuje go 10 minut przed końcem
  ostatniej sesji przed splitem i stawia nowy po otwarciu. Przez ten czas pozycja jest bez stopu.
- Gdy stopu brakuje, bot go odtwarza. Gdy cena już go przebiła, sprzedaje po cenie rynkowej.
- Gdy na koncie jest coś, czego bot nie zna, po minucie wstrzymuje zakupy i pokazuje rozbieżność.

Dziennik i zlecenia leżą w `data/stocks/<bot>`. Po awarii wystarczy uruchomić komendę jeszcze raz.
Ceny do decyzji obejmują okres zamrożony badania, dlatego bot trzyma je tylko w pamięci i ich nie
wypisuje, a plik z historią do badania ich nie dostaje.

Czego jeszcze nie ma:

- Fuzja albo zmiana symbolu spółki zostawia rozbieżność, którą trzeba wyjaśnić ręcznie.
- Podczas pobierania danych bot przez kilka minut nie pilnuje konta. Stop-lossy działają wtedy w
  Alpace, a strażnik ma własny odczyt konta.

### Strażnik i alerty

```bash
# w dwóch osobnych terminalach
uv run aurex-bots stocks run
uv run aurex-bots stocks watchdog
```

`stocks watchdog` to osobny program, zbudowany na tych samych częściach co
[strażnik bota na krypto](watchdog.md). Co 30 sekund sam czyta konto w Alpace. Umie anulować i
zamykać, kupić nie potrafi. Progi są w [`config/watchdog-stocks.yaml`](../config/watchdog-stocks.yaml)
i **czekają na Twoje zatwierdzenie**.

| Co się dzieje | Próg | Reakcja strażnika |
| --- | --- | --- |
| Bot milczy | 15 min | wstrzymuje konto i anuluje czekające zakupy |
| Bot milczy, a pozycje są otwarte | 24 h | zamyka wszystko |
| Pozycja bez pełnego stop-lossa w czasie sesji | 15 min | bot działa: wstrzymuje konto; bot nie działa: zamyka wszystko |
| Dzienna strata konta | 7% (polityka: 6%) | wstrzymuje konto |
| Spadek od szczytu | 27% (polityka: 25%) | zamyka wszystko |
| Wartość pozycji do kapitału | 110% | wstrzymuje konto |
| Zlecenia odrzucane jedno po drugim | 10 | wstrzymuje konto |
| Alpaca nie odpowiada | od razu | tylko alarm; ta przerwa nie liczy się jako cisza bota |

Progi czasu są dłuższe niż u bota na krypto, bo stop-lossy leżą w Alpace i działają bez bota. Bot
zatrzymany przez Ctrl+C nie jest traktowany jako awaria. Zamknięcie zlecone poza sesją czeka w
Alpace na otwarcie. Blokadę strażnika zdejmuje `resume`.

Sam bot zgłasza niezgodność konta z dziennikiem, wstrzymanie po limicie strat, brak danych i każde
zlecenie. Wiadomości na Telegram i telefon włącza opcja `--alerts` z katalogiem sekretów kanałów, a
wskaźniki dla Grafany `--metrics`; opis: [`monitoring.md`](monitoring.md). Bez `--alerts` alarmy
widać tylko w terminalu.

### Powrót po blokadzie

Blokady są dwie: na koncie w Alpace i w dzienniku bota. `resume` zdejmuje tę drugą, także u
strażnika, i nie uruchamia bota. Działa po `unlock`, przy zatrzymanym bocie i strażniku oraz po
wpisaniu słowa w terminalu. Skrypt nie może odpowiedzieć za człowieka.

Po spadku kapitału od szczytu o limit z polityki komenda pokazuje kwoty i wymaga drugiego, osobnego
zdania z procentem spadku. Zgoda ustawia nowy szczyt na obecny kapitał, więc bot może stracić
kolejne tyle samo. Każde zdjęcie blokady zostaje w dzienniku razem z powodem i starym szczytem.
Pauza po dziennej stracie mija sama o północy UTC i `resume` jej nie skraca.

Blokadę wysłaną w trakcie pracy bot odbiera przed każdym zleceniem. Kanał poleceń przenosi tylko
blokady, więc wpis, którego nie da się odczytać, też wstrzymuje bota i daje jeden alarm.

Słowo wpisane w terminalu wystarcza tylko na koncie paper. Przed kontem na prawdziwe pieniądze
potrzebne jest logowanie drugim składnikiem, tak jak zakłada [opis strażnika](watchdog.md).

### Obraz na serwer

Pliki są w [`ops/stocks`](../ops/stocks). **Na serwerze nic jeszcze nie stoi**, wdrożenie wymaga
osobnej zgody właściciela. Obraz powstaje na Macu, bo ma ten sam procesor (arm64) co serwer:

```bash
docker build --platform linux/arm64 -f ops/stocks/Dockerfile -t aurex-bots:local .
```

`compose.yaml` uruchamia dwa kontenery, bota i strażnika. Oba działają bez roota i bez dodatkowych
uprawnień, mają system plików tylko do odczytu, żadnych portów i jeden wspólny wolumen na dziennik.
Bot dostaje najwyżej 768 MB i 0,5 rdzenia, strażnik 256 MB i 0,25 rdzenia.

- Konfiguracja, razem z `config/bots/stocks-paper-01.yaml`, jest częścią obrazu. Zmiana limitu
  wymaga więc nowego obrazu, a bez tego pliku bot nie ruszy.
- Kluczy w obrazie nie ma. Właściciel zapisuje je na serwerze w `secrets/alpaca`, obok
  `compose.yaml`; pliki muszą należeć do użytkownika 10001 i mieć prawa `600`.
- Alerty wymagają dopisania `--alerts` i drugiego katalogu z sekretami do `compose.yaml`.

Pomiar na atrapie, 23.12.2026, w kontenerze z tymi samymi ograniczeniami i dwoma rdzeniami, ale z
limitem 512 MB dla bota. Po nim podniosłem limit do 768 MB. Atrapa działa w tym samym procesie, więc
jej dane wliczają się w zużycie:

| Co działało | Najwięcej pamięci | W tym dane atrapy | Limit |
| --- | --- | --- | --- |
| bot, 8 tys. spółek, 100 godzin czasu giełdy | 436 MB | 101 MB | 512 MB |
| bot, 12 tys. spółek, 3 godziny | 512 MB: dotknął limitu, ale działał dalej | 103 MB | 512 MB |
| strażnik, 100 godzin | 59 MB | 5 MB | 256 MB |

Szczyt trwa tylko podczas pobierania danych przed sesją i nie rośnie z dnia na dzień. Liczba 8 tys.
spółek to moje założenie; prawdziwą pokaże pierwsze pobranie listy z Alpaki. Pomiar powtarza
`ops/stocks/measure_memory.py`:

```bash
docker run --rm --user 10001:10001 --read-only --network none --cpus 0.5 --cpuset-cpus 0,1 \
  --memory 512m --memory-swap 512m --tmpfs /app/data:uid=10001,gid=10001,mode=700 \
  -v "$PWD/tests:/app/tests:ro" -v "$PWD/ops/stocks/measure_memory.py:/app/measure_memory.py:ro" \
  -e PYTHONPATH=/app --entrypoint python aurex-bots:local measure_memory.py run --hours 100
```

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

**Żadna nie przeszła badania na historii z lat 2017–2025** i każda wypadła gorzej niż zwykłe trzymanie
SPY ([wynik](strategies/stock-study-2026-12.md#wynik-badania-24122026)). Reguły, warianty i progi są
w karcie badania, zapisanej **przed** pobraniem danych i przed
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

1. Historia od 2016 r. w DuckDB (`stocks history`): pobrana, 7966 symboli. Przegląd
   nazw i kontrola znanych splitów i dywidend zrobione przed pierwszym wynikiem.
2. Badanie komendą `stocks backtest`: zrobione 24.12.2026, żadna strategia nie przeszła.
3. Osobna polityka ryzyka dla akcji ([`config/risk-policy-stocks.yaml`](../config/risk-policy-stocks.yaml)):
   0,5% na transakcję, bez dźwigni, najwyżej 10% kapitału w jednej spółce, 5% straty dziennie, 20%
   obsunięcia. Zatwierdzona przez właściciela 23.12.2026; limity całego konta (6% i 25%) to nadal
   propozycja.
4. Bot na koncie paper: kod i komenda `stocks run` gotowe, sprawdzone na atrapie Alpaki. Pierwsze
   uruchomienie na koncie po decyzji właściciela, i tylko jako próba programu: sprawdzonej strategii
   nie ma.
5. Próba wyłącznika na koncie paper, potem praca bez przerwy na serwerze.
