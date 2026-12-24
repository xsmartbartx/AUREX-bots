# Dziennik i raporty

Moduł `ledger` zapisuje wszystko, co zrobił bot, i liczy z tego wynik. Zdarzenia można tylko
dopisywać. Ten sam dziennik jest pamięcią bota po restarcie.

## Co jest w dzienniku

| Zdarzenie | Kiedy powstaje |
| --- | --- |
| Start i planowe zatrzymanie | Z konfiguracją bota i wersją polityki ryzyka |
| Początek dnia | Pierwszy pomiar kapitału po północy UTC |
| Decyzja `risk` | Każda, także odmowa, razem z intencją strategii i listą kontroli |
| Zlecenie | Raz na każdy etap: wysłane, częściowo wykonane, wykonane, anulowane, odrzucone |
| Wykonanie | Raz na `fill_id`, z czasem giełdy |
| Kill switch | Przed zdjęciem blokady; założenie blokady działa nawet wtedy, gdy zapis się nie uda |
| Kapitał | Przy każdej decyzji strategii |
| Polecenie | Raz na polecenie strażnika albo właściciela, po wykonaniu |
| Alarm strażnika | Gdy problem się zaczyna i gdy się kończy |
| Rozbieżność z giełdą | Gdy się zaczyna, zmienia i kończy |

Każde zdarzenie zawiera skrót SHA-256 poprzedniego. Zmiana albo usunięcie starego wpisu
wychodzi przy `ledger verify`, a raport i eksport najpierw robią to sprawdzenie.

## Co bot pamięta po restarcie

| Pamięć | Skąd | Bez tego |
| --- | --- | --- |
| Blokady kill switcha i czas ich końca | Zdarzenia kill switcha | Restart zdejmowałby blokadę |
| Kapitał na początku dnia i szczyt kapitału | Osobna tabela stanu | Limity strat liczyłyby się od nowa |
| Zlecenia z ostatniej minuty | Decyzje | Restart omijałby limit częstotliwości |
| Pozycja i stop-lossy widziane przez strategię | Wykonania i historia świec | Strategia mogłaby wejść od razu po stop-lossie |

Moduł `paper` (`PaperSession`) składa z tego całego bota: giełdę na niby, `execution`,
`risk`, strategię i dziennik. Każdy bot ma własny katalog z plikami
SQLite. Strażnik trzyma tam osobny dziennik, `watchdog.sqlite`, o tym samym formacie.

## Kopia zapasowa

```bash
uv run aurex-bots paper backup --bot config/bots/trend-btc-01.yaml --out /kopie/trend-btc-01
```

Komenda działa przy włączonym bocie. Kopiuje wszystkie jego pliki do katalogu z czasem w nazwie
i sprawdza w kopii łańcuch skrótów. Uruchamiaj ją z crona co najmniej raz na dobę i przenoś
kopie na inny komputer, bo kopia na tym samym dysku nie chroni przed jego awarią.

Powrót: zatrzymaj bota i strażnika, odłóż na bok katalog bota, wstaw w jego miejsce kopię i
uruchom oba programy. Test sprawdza, że bot wraca z pozycją, stop-lossem i blokadą. Wracaj
tylko do najnowszej kopii: starsza nie zna późniejszych transakcji.

## Komendy

```bash
uv run aurex-bots ledger report --ledger data/paper/trend-btc-01/ledger.sqlite --day 2026-12-22
uv run aurex-bots ledger export --ledger data/paper/trend-btc-01/ledger.sqlite --year 2026 --out transakcje-2026.csv
uv run aurex-bots ledger verify --ledger data/paper/trend-btc-01/ledger.sqlite --copy /kopie/…/ledger.sqlite
```

- **Raport dzienny** obejmuje dobę UTC: kapitał, zysk ze sprzedaży, opłaty, zmianę wyceny
  otwartej pozycji, transakcje, odmowy z powodami, nieudane zlecenia, blokady i rozbieżności.
  Kapitał na koniec dnia to pierwszy pomiar dnia następnego, więc pojawia się po północy.
- **Eksport** ma jeden wiersz na wykonanie, w walucie transakcji i w czasie UTC. Nie przelicza
  na złote i nie liczy podatku; kurs i metodę ustala doradca podatkowy.

Zysk ze sprzedaży liczymy metodą średniej ceny zakupu, a opłaty pokazujemy osobno. Test
własności sprawdza, że zysk, opłaty i wycena pozycji razem dają dokładnie zmianę kapitału.

## Ograniczenia

- **Ucięty koniec dziennika.** Łańcuch skrótów wykrywa zmianę w środku, ale nie usunięcie
  ostatnich wpisów. Wykrywa je porównanie z kopią (`ledger verify --copy`).
- **Metoda średniej ceny to miara wyniku, nie zasada podatkowa.**
- **Dwa pliki, nie jedna transakcja.** `execution` i `ledger` mają osobne bazy. Po awarii
  brakujące wykonania dopisują się przy starcie, z czasem giełdy i późniejszym czasem zapisu.
- **Polityka ryzyka w dzienniku.** Zapisujemy numer wersji. Kolejka zmian limitów z
  24-godzinną karencją dojdzie razem z konsolą, przed handlem na żywo.
