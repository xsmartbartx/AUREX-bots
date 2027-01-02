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
**Na koncie paper sprawdzony 31.12.2026, gdy było puste.** Zamykanie otwartych pozycji sprawdziliśmy
tylko na atrapie Alpaki.

## Bot

```bash
uv run aurex-bots stocks run       # działa, aż go zatrzymasz (Ctrl+C)
```

**Pierwszy start tylko pokazuje konto:** bot jest wstrzymany i nic nie kupi, dopóki nie zatrzymasz go
i nie potwierdzisz zgody komendą `stocks resume`. Tak samo zachowa się, gdy straci swój dziennik.
**Bot działa na koncie paper od 31.12.2026.** W pierwszej sesji nic nie kupił.

### Próba techniczna

Żadna strategia nie przeszła bramki B2, więc żadna nie zasłużyła na konto paper. Plik
[`config/bots/stocks-paper-01.yaml`](../config/bots/stocks-paper-01.yaml) zawiera wyjątek z datą
24.12.2026: bot używa strategii `stock_breakout` w wariancie bazowym, żeby sprawdzić program, a nie
żeby zarabiać. Bez pola `technical_trial` bot z taką strategią nie ruszy, a wyjątek działa tylko na
koncie `paper` i nigdy nie liczy się do bramki B3. Panel pisze przy strategii „próba techniczna, nie
przeszła backtestu" i pokazuje obok wynik trzymania SPY.

Przebieg sesji, w czasie nowojorskim:

| Kiedy | Co robi bot |
| --- | --- |
| od 8:45 | pobiera ceny z około półtora roku i liczy sygnały na danych do wczoraj |
| 9:35–10:05 | sprzedaje i kupuje; w każdą spółkę próbuje wejść raz na sesję |
| do 15:50 | powtarza niewykonaną sprzedaż |
| przez cały czas | co 30 sekund porównuje konto ze swoim dziennikiem i pilnuje stop-lossów |

Na koniec decyzji bot zapisuje w dzienniku, skąd wzięła się liczba zakupów, a panel pokazuje to dla
ostatniej sesji: czy filtr rynku był otwarty, ile spółek było w koszyku, ile dało sygnał i co się z
każdym sygnałem stało. Sygnały liczą się także przy zamkniętym filtrze, choć strategia wtedy nie
kupuje. Nie ma wśród nich spółek, które bot już trzyma, ani tych po niedawnym stop-lossie. To same
liczby, bez cen, i nie wpływają na decyzje.

Zasady, które wynikają z działania Alpaki:

- Wejście to zlecenie OTO ze stop-lossem, ważne do odwołania, bo stop ze zlecenia dziennego wygasa
  po sesji. Niewykonane wejście bot sam anuluje po 10 minutach.
- Stop z OTO włącza się dopiero po pełnym wykonaniu wejścia. Częściowe wejście bot anuluje po
  minucie i stawia osobny stop na to, co kupił. Przez tę minutę pozycja jest bez stop-lossa.
- Alpaca nie zmienia ceny takiego stopu przy splicie. Bot zdejmuje go 10 minut przed końcem
  ostatniej sesji przed splitem i stawia nowy po otwarciu. Przez ten czas pozycja jest bez stopu.
- Gdy stopu brakuje, bot go odtwarza. Gdy cena już go przebiła, sprzedaje po cenie rynkowej.
- Gdy na koncie jest coś, czego bot nie zna, po minucie wstrzymuje zakupy i pokazuje rozbieżność.
- Spółkę bez cen skorygowanych bot pomija i zapisuje ostrzeżenie widoczne w panelu. Osobne
  ostrzeżenie dostaje pozycja bez ceny z ostatniej sesji: bot jej wtedy nie sprzeda z własnego
  sygnału, chroni ją tylko stop-loss.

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
i właściciel zatwierdził je 27.12.2026.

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
zatrzymany przez Ctrl+C ani wyłączony w konsoli nie jest traktowany jako awaria. Na serwerze program
bota wysyła puls także przy wyłączonym bocie, więc strażnik zauważy, gdy stanie sam program. Bot, który
miał działać, a nie może wstać, liczy się jako milczący. Zamknięcie zlecone poza sesją czeka w
Alpace na otwarcie. Blokadę strażnika zdejmuje `resume`.

Sam bot zgłasza niezgodność konta z dziennikiem, wstrzymanie po limicie strat, brak danych i każde
zlecenie. Wiadomości na Telegram i telefon włącza opcja `--alerts` z katalogiem sekretów kanałów, a
wskaźniki dla Grafany `--metrics`; opis: [`monitoring.md`](monitoring.md). Bez `--alerts` alarmy
widać tylko w terminalu.

### Pełny dysk

| Program | Co robi, dopóki nie ma miejsca |
| --- | --- |
| Strażnik | pilnuje konta i zamyka pozycje jak zwykle, a wpisy do dziennika trzyma w pamięci i dopisuje potem |
| Bot | przerywa pracę, bo bez zapisu nie wolno mu składać zleceń; co minutę próbuje wstać i zaczyna od stanu konta w Alpace |
| Konsola | przyjmuje pauzę, zatrzymanie i wyłącznik; na start, zdjęcie blokady i badania się nie zgadza |
| Badania | czeka |

Wyłącznik działa wtedy tak samo, ale na stronie Sterowanie zostaje „czekam na odpowiedź", bo programy
nie mają gdzie jej zapisać. Wynik widać w panelu Alpaki. Alarm na telefon wychodzi z pominięciem
dziennika. Restart strażnika przed zwolnieniem miejsca gubi wpisy, które trzymał w pamięci.

### Powrót po blokadzie

Blokadę można zdjąć dopiero po pierwszym uruchomieniu bota. Wcześniej konsola i `resume` odmawiają,
a blokady zostają.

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

## Panel i konsola

Strona w przeglądarce, decyzja: [ADR-B13](adr/ADR-B13-konsola.md). Działa tylko na adresie
`127.0.0.1`, więc na serwer wchodzi się przez tunel SSH.

| Strona | Co pokazuje |
| --- | --- |
| Panel | napis „konto paper", stan bota i strażnika, kapitał, limity, pozycje ze stop-lossami, zlecenia, powód braku zakupów w ostatniej sesji, ostatnie decyzje |
| Sterowanie | pauza, wyłącznik, zatrzymanie, start, zdjęcie blokady i odpowiedzi programów |
| Historia | transakcje, decyzje z powodem, także odrzucone, i alarmy strażnika |
| Strategie | wyniki wszystkich badań; żadna strategia nie przeszła |
| Badania | backtesty z listy [`config/console/studies.yaml`](../config/console/studies.yaml) i raporty |
| Audyt | kto, kiedy i co zrobił, z kontrolą, czy nikt nie zmienił wpisów |

- Pauza, zatrzymanie i wyłącznik działają od razu po jednym potwierdzeniu, bez hasła. Start i zdjęcie
  blokady wymagają hasła za każdym razem.
- „Zamykanie trwa" oznacza, że wyłącznik jeszcze nie zamknął wszystkiego i program próbuje dalej.
  Wyłącznik z terminala działa niezależnie od konsoli.
- Dane starsze niż 2 minuty są oznaczone jako stare, a milczący program jako milczący.
- Zapomnianego hasła nie da się odzyskać, ustawia się nowe.

Badanie z listy działa w osobnym kontenerze bez sieci, jedno naraz. Każdy wariant dopisuje się do
rejestru prób i podnosi próg oceny. Program odmawia, gdy po starcie zostałoby mniej niż 1 GB wolnej
pamięci serwera.

## Serwer

Pliki są w [`ops/stocks`](../ops/stocks). Obraz powstaje na Macu z commitu i idzie na serwer przez
SSH, z numerem commitu w nazwie. Serwer niczego nie pobiera z GitHuba ani z rejestru obrazów.

```bash
ops/stocks/deploy.sh --dry-run     # sprawdza serwer i wypisuje, co powstanie; niczego nie zmienia
ops/stocks/deploy.sh --history     # pierwsze wdrożenie, razem z historią cen do badań
ops/stocks/deploy.sh               # następne wersje
```

Skrypt nie ruszy, gdy brakuje pamięci, dysku albo wolnego portu 8090, gdy Docker wymusza SELinux albo
gdy w ostatnich 10 minutach wystartował jakiś kontener platformy. Stan platformy porównuje przed
wdrożeniem i po nim.

**Co powstaje na serwerze:**

| Rodzaj | Nazwy |
| --- | --- |
| Katalog | `/opt/aurex-bots`: `compose.yaml`, 9 skryptów, `releases`, `secrets`, `history`, `backups` |
| Kontenery | `aurex-bots-bot-1`, `-watchdog-1`, `-egress-1`, `-console-1`, `-lab-1` |
| Sieci | `aurex-bots_alpaca`, `aurex-bots_egress`, `aurex-bots_console` |
| Wolumeny | `aurex-bots_data`, `_view`, `_console`, `_lab` na dysku i `_inbox` w pamięci |
| Port | `127.0.0.1:8090` |

Wszystkie kontenery działają bez roota i dodatkowych uprawnień, a system plików mają tylko do odczytu.

**Sieć.** Bot i strażnik są w sieci bez bramy, więc nie mają drogi do serwera, do chmury ani do
internetu. Łączą się przez pośrednika, kontener `egress`:

- przepuszcza tylko port 443 i cztery nazwy: `paper-api.alpaca.markets`, `data.alpaca.markets`,
  `api.telegram.org` i `api.pushover.net`,
- sam rozwiązuje nazwę, odrzuca adresy inne niż publiczne i łączy się z tym, który sprawdził,
- nie ma kluczy i nie widzi treści, bo szyfrowanie sięga od programu do celu,
- ogranicza czas, długość prośby i liczbę połączeń, osobno dla każdego programu.

Gdy pośrednik stoi, bot i strażnik zgłaszają to tak samo jak brak odpowiedzi z Alpaki, a alarmy na
telefon czekają, bo idą tą samą drogą. Docker podnosi go sam, a `start.sh` to sprawdza. Stop-lossy
leżą w Alpace i działają dalej. `kill.sh` pośrednika nie potrzebuje: najpierw uruchamia osobny
kontener z własnym wyjściem do Alpaki, a dopiero potem próbuje w kontenerach bota i strażnika.

**Pierwsze uruchomienie** robi właściciel w swoim Terminalu, bo tylko on wpisuje klucze i hasło:

```bash
ssh -t nexora /opt/aurex-bots/setup.sh keys        # klucze konta paper, na ekranie ich nie widać
ssh -t nexora /opt/aurex-bots/setup.sh password    # hasło konsoli, co najmniej 14 znaków
ssh nexora /opt/aurex-bots/start.sh
ssh -N -L 8090:127.0.0.1:8090 nexora               # tunel; potem http://127.0.0.1:8090
```

`start.sh` można uruchomić ponownie w każdej chwili. Pyta Dockera o prawdziwy stan każdego programu,
podnosi ten, który nie działa, i kończy się błędem, gdy to się nie uda. `docker compose ps` po pełnym
dysku potrafi pokazać „Up" przy programie, który stoi. Gdy dysk jest wciąż pełny, `start.sh` mówi, ile
miejsca zostało, i niczego nie uruchamia.

**Później, na serwerze, w `/opt/aurex-bots`:**

| Skrypt | Co robi |
| --- | --- |
| `kill.sh` | wyłącznik; działa też bez konsoli, przy zatrzymanym bocie albo pośredniku i przy pełnym dysku |
| `rollback.sh` | wraca do poprzedniej wersji, także gdy kopia dzienników się nie uda. Po powrocie do `d49674b` nie uruchamiaj bota: starsza wersja nie ma pośrednika |
| `setup.sh` | klucze, hasło i kanały alarmów; bez opcji wypisuje, co umie |
| `network.sh` | sprawdza, że bot i strażnik widzą Alpakę, a nie widzą serwera, chmury ani reszty internetu, także przez pośrednika; wynik konsoli tylko wypisuje; niczego nie zmienia |
| `backup.sh` | kopia dzienników, audytu i raportów, bez kluczy; programy muszą stać |
| `remove.sh` | usuwa wszystko z tabeli wyżej poza kopiami, po wpisaniu słowa; z `--dry-run` tylko wypisuje. Klucze trzeba potem unieważnić w Alpace |

- Zmiana limitu albo bota wymaga nowego obrazu, bo konfiguracja jest jego częścią.

**Alarmy na telefon** są osobne dla bota i dla strażnika. Dopóki ich nie wpiszesz, oba programy działają,
a alarmy widać tylko w panelu i w logach. Włącz je, zanim bot zacznie handlować.

```bash
ssh -t nexora /opt/aurex-bots/setup.sh alerts bot         # Telegram dla bota
ssh -t nexora /opt/aurex-bots/setup.sh alerts watchdog    # drugi bot w Telegramie, dla strażnika
ssh nexora /opt/aurex-bots/setup.sh alerts-test           # wiadomość próbna wszystkimi kanałami
```

- Komenda prosi o token od [@BotFather](https://t.me/BotFather), którego nie widać na ekranie, a potem
  pokazuje kod. Wysyłasz go swojemu nowemu botowi, żeby program wiedział, która rozmowa jest Twoja.
- Dane trafiają do pliku dopiero po udanej wiadomości próbnej. Program, którego dotyczą, uruchamia się
  wtedy ponownie.
- Dopisek `pushover`, np. `alerts watchdog pushover`, dodaje głośny alarm w sprawach pilnych.
- `start.sh` na końcu wypisuje, które alarmy są włączone i któremu brakuje pliku. Co i kiedy
  przychodzi: [`monitoring.md`](monitoring.md).
- `alerts-test` kończy się kodem 0, gdy wszystkie wpisane kanały wysłały wiadomość, 1, gdy któryś nie
  działa, i 3, gdy nie ma żadnego.

### Próba na atrapie

`ops/stocks/trial` uruchamia te same kontenery z tymi samymi limitami i tym samym pośrednikiem, ale
ze zmyśloną giełdą i przesuniętym zegarem. Panel ma wtedy napis „dane przykładowe". Nazwy Alpaki,
Telegrama i Pushovera prowadzą w sieci próby do kontenera `exchange`, a wiadomości na telefon wypisuje
jego log. Nic nie wychodzi do internetu.

```bash
docker build --platform linux/arm64 -f ops/stocks/Dockerfile -t aurex-bots:local .
ops/stocks/trial/prepare.sh KATALOG 2027-01-11T09:24   # czas nowojorski
```

Atrapa nie pamięta pozycji po restarcie, więc bot zobaczy wtedy rozbieżność i wstrzyma zakupy.

Pomiar 24.12.2026 na Macu, 8 tys. zmyślonych spółek (pośrednik 28.12.2026):

| Kontener | Limit | Zwykle | Najwięcej |
| --- | --- | --- | --- |
| bot | 768 MB, 0,5 rdzenia | 114 MB | 183 MB przy pobieraniu danych |
| strażnik | 256 MB, 0,25 rdzenia | 56 MB | 56 MB |
| konsola | 256 MB, 0,25 rdzenia | 63 MB | 64 MB |
| pośrednik | 64 MB, 0,25 rdzenia | 30 MB | 37 MB przy pobieraniu danych |
| badania | 2 GB, 1 rdzeń | 52 MB | 1,6 GB przez około minutę backtestu |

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
- Alpaca gubi czasem spółkę, gdy w tym samym zapytaniu jest inna z tą samą dawną nazwą, np. DOW i
  DD. Dlatego o każdą spółkę bez świec program pyta jeszcze raz, osobno.
- Gdy spółka ma ceny surowe, a nie ma skorygowanych, `stocks history` i badanie zatrzymują się z
  komunikatem. Wyjątkiem są spółki z listy `known_gaps` w pliku badania, z podanym powodem: badanie
  liczy się bez nich, a komunikat i raport je wymieniają. Na liście jest tylko DOW, której brakuje w
  pliku z 24.12.2026.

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

Drugie badanie, `etf_industry_trend` (trend na branżach), też nie przeszło: na danych od 1963 r. strategia
była lepsza od rynku, ale tylko do 1990 r. ([wynik](strategies/etf-study-2027-01.md#wynik-badania-2012027)).
Bot jej nie zna.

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
2. Badanie komendą `stocks backtest`: zrobione 24.12.2026, żadna strategia nie przeszła. Trend na branżach
   (`stocks industries-backtest`) zrobiony 2.01.2027, też nie przeszedł.
3. Osobna polityka ryzyka dla akcji ([`config/risk-policy-stocks.yaml`](../config/risk-policy-stocks.yaml)):
   0,5% na transakcję, bez dźwigni, najwyżej 10% kapitału w jednej spółce, 5% straty dziennie, 20%
   obsunięcia. Zatwierdzona przez właściciela 23.12.2026, a limity całego konta (6% i 25%) i progi
   strażnika 27.12.2026.
4. Bot, panel i konsola: gotowe, na serwerze.
5. Bot działa na koncie paper od 31.12.2026, blokadę zdjął właściciel. To próba programu:
   sprawdzonej strategii nadal nie ma.
6. Wyłącznik sprawdzony na koncie paper 31.12.2026, z konsoli i skryptem, ale na pustym koncie.
   Zamykania otwartych pozycji na prawdziwym koncie paper jeszcze nie sprawdziliśmy.
7. Zostały alarmy na telefon.
