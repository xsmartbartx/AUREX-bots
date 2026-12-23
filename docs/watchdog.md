# Strażnik bota

`watchdog` to osobny program, który pilnuje jednego bota i konta. Nie ufa botowi: stan konta
czyta sam z giełdy, cenę bierze z własnego strumienia, a ciszę mierzy własnym zegarem. Umie
tylko patrzeć, anulować i zamykać. Otworzyć pozycji nie potrafi.

Ten opis dotyczy bota na krypto. Strażnik bota na akcje ma te same reguły, ale inne progi i własną
komendę: [`stocks.md`](stocks.md#strażnik-i-alerty).

## Kiedy reaguje

Progi są w [`config/watchdog.yaml`](../config/watchdog.yaml). To wartości startowe do Twojego
zatwierdzenia. Limity strat są luźniejsze niż w polityce ryzyka, bo strażnik ma wkroczyć
dopiero wtedy, gdy limity bota nie zadziałały.

| Co się dzieje | Próg | Reakcja |
| --- | --- | --- |
| Bot milczy | 60 s | Pauza konta (poziom 2) |
| Bot milczy, a pozycja jest otwarta | 15 min | Zamknięcie (poziom 3) |
| Pozycja bez pełnego stop-lossa | 2 min | Zamknięcie |
| Obsunięcie konta | 17% (polityka: 15%) | Zamknięcie |
| Dzienna strata konta | 4% (polityka: 3%) | Pauza konta |
| Wartość pozycji do kapitału | 50% (polityka: 25%) | Pauza konta |
| Zlecenia odrzucane jedno po drugim | 5 | Pauza konta |
| Brak cen albo odpowiedzi giełdy | 30 s dla cen | Tylko alarm |

Przez 15 minut ciszy pozycję chroni stop-loss na giełdzie. Zamykanie od razu oznaczałoby
opłatę i utratę pozycji przy każdej krótkiej awarii serwera.

## Jak działa blokada

1. Strażnik podnosi poziom kill switcha, zapisuje to w swoim dzienniku i wysyła polecenie.
2. Żywy bot wykonuje je sam. Na zamknięcie pozycji ma 90 s.
3. Jeśli bot nie żyje albo nie zdążył, strażnik anuluje wszystkie zlecenia i sprzedaje całą
   pozycję. Co 30 s ponawia próbę, dopóki pozycja nie zniknie.
4. Po powrocie bot odczytuje zaległe polecenia, zanim zrobi cokolwiek innego, rozpoznaje
   sprzedaż strażnika i zostaje zablokowany.

Kanał między nimi przenosi tylko puls i polecenia blokady. Polecenia zdjęcia blokady nie da
się w nim nawet zapisać, więc przejęcie kanału nie pozwala zwiększyć ryzyka.

## Uruchomienie

Bot i strażnik działają na publicznych cenach Krakena, bez kluczy. Zlecenia trafiają tylko na
giełdę na niby.

```bash
# w dwóch osobnych terminalach
uv run aurex-bots paper run    --bot config/bots/trend-btc-01.yaml
uv run aurex-bots watchdog run --bot config/bots/trend-btc-01.yaml

# Twój kill switch: 1 pauza bota, 2 pauza konta, 3 zamknięcie pozycji
uv run aurex-bots paper halt --bot config/bots/trend-btc-01.yaml --level 3 --reason "decyzja właściciela"
```

Bot rusza tylko z `lifecycle: paper` w konfiguracji. Przykładowe konfiguracje mają `draft`, bo
żadna strategia nie przeszła jeszcze bramki B2. Pierwszą decyzję nowy bot podejmuje po
zamknięciu najbliższej świecy. Świecę, która zamknęła się podczas przerwy, nadrabia po
starcie, jeśli nie minęła jeszcze połowa następnej.

Alarmy na Telegram i telefon oraz wskaźniki włączają opcje `--secrets` i `--metrics`; opis:
[`monitoring.md`](monitoring.md).

## Ćwiczenie trzech poziomów, 22.12.2026

Żywe ceny BTC/USD, bot i strażnik jako osobne procesy, zlecenia na niby. Na czas ćwiczenia
próg ciszy skrócono do 10 s, a próg przejęcia do 20 s. Wejścia wymuszał skrypt, nie strategia.

| Poziom | Przebieg | Wynik |
| --- | --- | --- |
| 1 | Polecenie właściciela przy otwartej pozycji, potem próba nowego wejścia | Pozycja i stop-lossy zostały, wejście odrzucone |
| 2 | Proces bota zabity (`kill -9`) przy otwartej pozycji | Pauza konta po ok. 10 s od ostatniego pulsu |
| 3a | Ten sam bot nie wraca | Strażnik zamknął pozycję w ok. 1 s; bot po restarcie zablokowany, zapisy zgodne |
| 3b | Polecenie właściciela, bot działa | Bot zamknął pozycję sam w ok. 1 s |

Ćwiczenie z docelowymi progami i na dwóch serwerach trzeba powtórzyć przed handlem na żywo.

## Ograniczenia

- **Jeden komputer.** Bot i strażnik łączą się przez wspólny plik. Osobny serwer wymaga łącza
  sieciowego i drugiej maszyny, czyli Twojej decyzji o budżecie.
- **Zdjęcie blokady.** Bot na krypto nie ma jeszcze komendy (bot na akcje ma `stocks resume`).
  Dojdzie z konsolą i ponownym uwierzytelnieniem (krok 14). Do tego czasu zablokowany bot paper
  zaczyna od nowa w pustym katalogu.
- **Klucz do giełdy.** Kraken musi dać strażnikowi osobny klucz bez wypłat. Ograniczenia „tylko
  zamykanie” giełda może nie oferować, więc pilnuje go kod. Do sprawdzenia w kroku 16.
- **Tryb L1.** Bot na niby nie czeka na zatwierdzenie zleceń; kolejka zatwierdzeń powstanie w
  konsoli (krok 14).
