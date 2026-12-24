# ADR-B13: Konsola bota na akcje

- **Status:** Proponowana (23.12.2026). Właściciel poprosił o panel i konsolę do testów; szczegóły
  poniżej czekają na jego akceptację. Dotyczy tylko konta paper.

## Kontekst

Bot, strażnik i badania działają z terminala. Właściciel chce to oglądać i obsługiwać w
przeglądarce, na serwerze, na którym stoi też platforma. Konsola jest najłatwiejszym celem ataku,
więc przejęcie jej nie może oznaczać przejęcia bota.

## Decyzja

1. **Osobny proces bez kluczy.** Konsola nie ma kluczy Alpaki, gniazda Dockera ani dostępu do
   katalogu bota. Bot i strażnik publikują dla niej kopie swoich dzienników i krótki stan, a ona je
   tylko czyta. Zawieszona konsola nie trzyma więc żadnej blokady, na którą bot mógłby czekać.
2. **Prośby zamiast poleceń.** Konsola zapisuje prośbę w osobnej skrzynce, a wykonuje ją bot,
   strażnik albo program badań. Start i stop to stan bota w działającym kontenerze, nie operacja na
   kontenerach.
3. **Asymetria pilnowana po stronie bota.** Pauza, wyłącznik i stop działają po jednym
   potwierdzeniu. Start i zdjęcie blokady muszą mieć podpis Ed25519 kluczem, który powstaje z hasła
   właściciela (scrypt, hasło od 14 znaków). Bot i strażnik mają tylko klucz publiczny. Konsola tego klucza nie przechowuje, wylicza go w chwili podania hasła. Kto przejmie
   konsolę albo skrzynkę, może bota zatrzymać, ale nie może zwiększyć ryzyka bez hasła.
4. **Prośba działa raz.** To mały plik JSON w skrzynce w pamięci serwera (wolumen tmpfs, 2 MB).
   - Start, zdjęcie blokady i badanie są ważne 2 minuty. Program zapisuje je w dzienniku, do którego
     konsola nie ma zapisu, **przed** wykonaniem, więc po awarii się nie powtórzą.
   - Pauza, zatrzymanie i wyłącznik czekają do 24 godzin na program, który chwilowo nie działa.
     Program zapisuje je dopiero **po** ostatecznej odpowiedzi, więc awaria ich nie zgubi, a
     nieudane ponawia.
   - Późniejsza blokada wygrywa ze zdejmowaniem poprzedniej, także w trakcie. Wcześniejsza nie
     cofa zdjęcia.
5. **Kanał blokad się nie zmienia.** `watchdog.Channel` dalej przenosi tylko blokady. Zdjęcie
   blokady idzie tą samą drogą co `stocks resume`, razem z osobną zgodą po spadku od szczytu.
6. **Wyłącznik wykonuje bot, a po 60 sekundach bez skutku strażnik.** Gdy bot nie działa, strażnik zamyka
   pozycje od razu. Potem strażnik blokuje nowe zlecenia na koncie w Alpace. `stocks kill` w
   terminalu działa bez konsoli, bota i strażnika.
7. **Logowanie hasłem.** W pliku jest tylko skrót scrypt. Sesja jest w pamięci, wygasa po 30
   minutach bez ruchu i po 12 godzinach. Ciasteczko jest `HttpOnly` i `SameSite=Strict`, a przy
   adresie `https` także `Secure`. Formularze mają token CSRF, a serwer sprawdza `Origin` i `Host`.
   Po 5 błędnych hasłach logowanie i akcje z hasłem są zablokowane, coraz dłużej, do godziny.
8. **Nasłuch na 127.0.0.1**, wejście przez tunel SSH. Adres publiczny pochodzi z konfiguracji, a
   nagłówków `X-Forwarded-*` konsola nie czyta, więc późniejsze proxy wymaga tylko zmiany adresu.
9. **Strony składa serwer** (Starlette, Uvicorn, Jinja2), z jednym małym plikiem JavaScript i bez
   zasobów z obcych serwerów. FastAPI stoi na Starlette, więc da się je dołożyć, gdy powstanie API dla
   widżetu w AUREX. Next.js nie jest potrzebny do kilku stron dla jednej osoby.
10. **Badania w osobnym kontenerze** bez sieci, jedno naraz, tylko z zapisanych kart. Przed startem
    program dopisuje warianty do rejestru prób, a rejestr podnosi liczbę prób w ocenie. Zakres dat
    pochodzi z karty, więc okres zamrożony jest niedostępny także stąd.
11. **Sieci i prawa kontenerów.** Konsola ma własną sieć bez wyjścia do internetu, a bot i strażnik
    nie mają żadnych portów. Każdy katalog ma jednego piszącego: skrzynkę konsola, stan bot i
    strażnik, raporty program badań. Plik logowania konsola tylko czyta, a klucza publicznego nie
    widzi wcale.

## Konsekwencje

- Hasło bez drugiego składnika wystarcza tylko na koncie paper i za tunelem. Przed prawdziwymi
  pieniędzmi obowiązują WebAuthn i 24-godzinna karencja z [`security.md`](../security.md).
- ADR-B04 przewidywał PostgreSQL najpóźniej z konsolą. Zostaje SQLite: każdy plik ma nadal jeden
  program, który w nim zapisuje, a konsola czyta kopie.
- Zapomnianego hasła nie da się odzyskać. Właściciel ustawia nowe komendą w terminalu.
- Restart konsoli wylogowuje, a bota i strażnika nie dotyka.

## Odrzucone warianty

- **Grafana jako panel:** nie pokaże decyzji z powodem i nie obsłuży potwierdzeń. Zostaje do
  wykresów technicznych.
- **Sterowanie przez Dockera:** dostęp do gniazda Dockera to w praktyce root na serwerze platformy.
- **Klucze Alpaki w konsoli:** wyłącznik byłby prostszy, ale przejęcie konsoli dawałoby pełny handel.
- **Podpis kluczem zapisanym w konsoli:** działałby bez hasła, więc nie chroniłby niczego.
