# Monitoring i alerty

Bot i strażnik wysyłają wiadomości na Telegram, a w sprawach pilnych włączają alarm w
telefonie. Oba podają też wskaźniki, z których Grafana rysuje panel.

Monitoring niczym nie steruje. Jego awaria nie zatrzymuje bota, a sieć działa w osobnych
wątkach, więc wolny Telegram nie opóźnia zleceń.

## Co i kiedy przychodzi

| Zdarzenie | Od kogo | Telegram | Alarm w telefonie |
| --- | --- | --- | --- |
| Konto wstrzymane albo pozycja zamykana przez limity bota | bot | tak | tak |
| Konto wstrzymane albo pozycja zamykana przez strażnika | strażnik | tak | tak |
| Blokada wydana przez Ciebie, pauza samego bota | bot | tak | nie |
| Wykonane zlecenie: ilość, średnia cena, opłata | bot | tak | nie |
| Odrzucone zlecenie, niezgodność z giełdą, zatrzymanie bota | bot | tak | nie |
| Brak pulsu bota, cen albo odpowiedzi giełdy, zatrzymanie strażnika | strażnik | tak | nie |
| Wynik poprzedniego dnia; strażnik działa (codziennie po północy UTC) | oba | bez dźwięku | nie |
| Uruchomienie, koniec problemu | oba | bez dźwięku | nie |

Codzienne wiadomości są też testem. Jeśli rano nie ma wiadomości od bota albo od strażnika,
coś nie działa, nawet gdy nie przyszedł żaden alarm.

## Dlaczego wiadomości nie giną

Kolejką jest [dziennik](ledger.md). Każdy kanał pamięta numer ostatniego zdarzenia, które
doszło. Po awarii sieci albo restarcie zaległe wiadomości wychodzą razem, z godziną zdarzenia.
Gdy przepadnie samo potwierdzenie, ta sama wiadomość może przyjść dwa razy.

Przerwy między próbami rosną od 5 s do 5 min. Po błędnym tokenie kolejna próba jest po
15 minutach, bo częste błędne zapytania kończą się blokadą adresu IP.

## Włączenie alertów

Sekrety zapisujesz na serwerze sam. Nie wysyłaj ich na czacie ani nie dodawaj do repozytorium
(ADR-B07). Każda wartość to osobny plik w jednym katalogu, z prawami `600`; plik dostępny dla
innych użytkowników program odrzuca.

1. **Telegram.** Utwórz bota u [@BotFather](https://t.me/BotFather), zapisz token w
   `telegram-token` i napisz do swojego bota dowolną wiadomość. Numer rozmowy pokaże pierwsza
   komenda poniżej; zapisz go w `telegram-chat-id`.
2. **Telefon.** Zainstaluj [Pushover](https://pushover.net/) (jednorazowo 4,99 USD za
   platformę, 30 dni próby). Zapisz klucz użytkownika w `pushover-user`, a token aplikacji w
   `pushover-token`. Alarm powtarza się co minutę, aż go potwierdzisz, najdłużej 50 minut.
3. Uruchom próbę i sprawdź, czy telefon dzwoni także w trybie nocnym.

```bash
uv run aurex-bots alerts telegram-chats --secrets /etc/aurex-bots/secrets
uv run aurex-bots alerts test           --secrets /etc/aurex-bots/secrets

uv run aurex-bots paper run    --bot config/bots/trend-btc-01.yaml \
  --secrets /etc/aurex-bots/secrets --metrics 127.0.0.1:9101
uv run aurex-bots watchdog run --bot config/bots/trend-btc-01.yaml \
  --secrets /etc/aurex-bots/watchdog-secrets --metrics 127.0.0.1:9102
```

Bot na akcje i jego strażnik mają te same opcje, tylko katalog z sekretami kanałów podajesz im jako
`--alerts`, bo `--secrets` wskazuje tam klucze Alpaki:

```bash
uv run aurex-bots stocks run      --alerts /etc/aurex-bots/secrets          --metrics 127.0.0.1:9101
uv run aurex-bots stocks watchdog --alerts /etc/aurex-bots/watchdog-secrets --metrics 127.0.0.1:9102
```

**Na serwerze bota na akcje** nie zapisujesz plików sam. Robi to `setup.sh alerts bot` i
`setup.sh alerts watchdog`; opis: [`stocks.md`](stocks.md), część „Serwer". Ta sama komenda bez
kontenerów pyta o dane bez pokazywania ich na ekranie i zapisuje je po udanej wiadomości próbnej:

```bash
uv run aurex-bots alerts setup --secrets /etc/aurex-bots/secrets                     # Telegram
uv run aurex-bots alerts setup --secrets /etc/aurex-bots/secrets --channel pushover
```

Programy na serwerze mają jeszcze opcję `--alerts-optional`: kanał, którego danych brakuje albo nie
da się odczytać, jest wymieniony w logu i pominięty, a pozostałe działają. Bez żadnego kanału program
pracuje bez alarmów. Bez tej opcji błąd w danych kanału zatrzymuje start.

Wystarczy jeden kanał. Strażnikowi daj osobnego bota w Telegramie i osobny token Pushovera,
żeby awaria albo blokada jednego nie uciszyła obu.

Wiadomości zawierają kwoty i wielkość pozycji, więc widzą je też serwery Telegrama i
Pushovera. Nie ma w nich kluczy ani numeru konta.

## Panel w Grafanie

```bash
cd ops/monitoring
mkdir -p secrets && (umask 077; openssl rand -base64 24 > secrets/grafana-password)
sudo chown 472 secrets/grafana-password   # użytkownik, na którym działa Grafana
docker compose up -d
```

Panel jest dostępny tylko z tego samego komputera, pod `http://127.0.0.1:3000`. Z innego
wchodzisz przez tunel SSH; komenda jest w [`compose.yaml`](../ops/monitoring/compose.yaml).

Panel pokazuje, czy bot i strażnik działają, blokadę, kapitał, wynik dnia, wykorzystanie
limitów, pozycję, opłaty, poślizg, wiek cen i błędy API. Poślizg to różnica między ceną
wykonania a środkiem rynku z chwili złożenia zlecenia, a dla stop-lossa jego progiem.

Dla bota na akcje panel pokazuje też liczbę pozycji i pozycje bez stop-lossa. Wykres wieku cen jest
wtedy pusty, a kafelek „Bot” pokazuje przerwę przez kilka minut przed sesją, gdy bot pobiera dane.

## Próba, 22.12.2026

Bot i strażnik na żywych cenach BTC/USD, zlecenia na niby, skrócone progi ciszy jak w
[ćwiczeniu kill switcha](watchdog.md). Prometheus 3.17.0 i Grafana 13.4.0 były prawdziwe, a
Telegram i Pushover zastępował lokalny serwer, który przez pierwsze 8 s odpowiadał błędem.

- Wiadomości z czasu awarii doszły po jej końcu, żadna nie zginęła.
- Po zabiciu procesu bota alarm strażnika wyszedł w tej samej sekundzie co blokada.
- Po powrocie bot nie włączył drugiego alarmu o tym samym zdarzeniu.

## Ograniczenia

- Wysyłki przez prawdziwy Telegram i Pushover nikt jeszcze nie sprawdził. Potrzebne są Twoje
  konta i komenda `alerts test`.
- Jeśli padnie cały serwer z botem i strażnikiem, nie wyjdzie żaden alarm. Rozwiązuje to
  strażnik na drugim serwerze (decyzja o budżecie).
- Kill switch z Telegrama powstanie razem z konsolą (krok 14).
