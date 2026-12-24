# Regulacje i compliance w Polsce i UE

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

**Boty handlujące wyłącznie Twoim kapitałem co do zasady nie wymagają licencji; boty, sygnały lub copy trading dla innych osób zwykle jej wymagają.** To wstępna ocena do potwierdzenia przez prawnika i doradcę podatkowego. Ten dokument nie jest poradą prawną ani inwestycyjną.

| Scenariusz | Ocena wstępna | Co zrobić |
| --- | --- | --- |
| Boty na Twoim kapitale, jako osoba lub firma | Zwykle bez licencji, jeśli nie ma bezpośredniego dostępu do giełdy, HFT ani usług dla innych | Potwierdzić z prawnikiem, zwłaszcza przy handlu przez spółkę |
| Copy trading, sygnały lub boty na kontach użytkowników onenexora | Działalność regulowana. ESMA wskazuje, że copy trading kwalifikuje się jako doradztwo albo zarządzanie portfelem, a dla kryptoaktywów stosuje te same wytyczne w MiCA ([ESMA Q&A, 7.04.2025](https://www.esma.europa.eu/node/217075)) | Licencja albo partner z licencją, przed startem |
| Oprogramowanie, które użytkownik sam konfiguruje na własnym koncie | Strefa szara: zależy, czy narzędzie daje spersonalizowane rekomendacje | Opinia prawna przed sprzedażą |

**Kryptoaktywa w Polsce.** Od 1 lipca 2026 świadczenie usług w zakresie kryptoaktywów w UE wymaga zezwolenia CASP, niezależnie od tego, czy państwo wdrożyło MiCA. Polska nie ma ustawy wdrażającej: prezydent zawetował trzy kolejne ustawy, ostatnią 11 czerwca 2026, a Sejm nie odrzucił weta 4 września 2026. Według KNF postępowanie licencyjne w Polsce ruszy dopiero po ustawowym wyznaczeniu organu, więc zezwolenie trzeba by uzyskać w innym państwie UE ([comparic.pl, 29.09.2026](https://comparic.pl/kryptoaktywa-bez-ustawy-luka-regulacyjna-nie-oznacza-bezkarnosci/)). Stan trzeba sprawdzić ponownie przed startem jakiejkolwiek usługi. Dla Twojego własnego handlu wynika z tego jedno: wybieraj giełdy z zezwoleniem CASP.

**Nadużycia na rynku.** Rozporządzenie MAR, a dla kryptoaktywów MiCA, zakazują manipulacji. Docelowo system blokuje handel botów między sobą (self-trade prevention), anulowanie zleceń w nienaturalnym tempie i udział w wolumenie instrumentów o bardzo niskiej płynności powyżej progu, a sygnały promujące małe tokeny oznacza flagą pump & dump. Co z tego już działa, opisuje następny akapit.

**Stan wdrożenia (21.12.2026).** W kodzie działa blokada krzyżowania z własnymi zleceniami (`self_trade_prevention` w `risk`). Kontrola tempa anulowania zleceń, limit udziału w wolumenie instrumentów o niskiej płynności i flaga pump & dump dla sygnałów są zaplanowane (moduły `execution` i `signal-hub`, fazy F2 i F4).

**Licencje danych.** Dane z AUREX używane w automatycznym handlu wymagają wpisu w rejestrze licencji AUREX (ADR-0010), bo dostawcy odróżniają wyświetlanie danych od ich użycia przez algorytmy. Dla akcji i futures trzeba sprawdzić warunki subskrypcji danych u brokera w zakresie użycia algorytmicznego (non-display).

**Podatki.** Moduł `ledger` prowadzi pełny dziennik transakcji z eksportem CSV do rozliczenia, np. PIT-38 dla osoby fizycznej ([opis](ledger.md)). Plik zawiera surowe dane w walucie transakcji, bez przeliczenia na złote. Zasady opodatkowania potwierdza doradca podatkowy.

**Regulaminy.** Giełdy (limity API, zakazane praktyki), Telegram, dostawcy sygnałów (zgoda na użycie automatyczne) i TradingView. Przy usłudze dla użytkowników dochodzą RODO i obowiązki przejrzystości z AI Act, opisane już w punkcie 7.5 definicji AUREX.

## Źródła

- [ESMA: ESMA agrees to prohibit binary options and restrict CFDs to protect retail investors](https://www.esma.europa.eu/node/84933), 27.03.2018
- [ESMA: Q&A o usługach copy trading w MiCA](https://www.esma.europa.eu/node/217075), 7.04.2025
- [comparic.pl: Kryptoaktywa bez ustawy. Luka regulacyjna nie oznacza bezkarności](https://comparic.pl/kryptoaktywa-bez-ustawy-luka-regulacyjna-nie-oznacza-bezkarnosci/), 29.09.2026
- [XTB Help Center: Does XTB offer investment automation tools?](https://www.xtb.com/cy/help-center/our-platforms-6-3/does-xtb-offer-investment-automation-tools-3), aktualizacja 17.04.2026
- [NautilusTrader na PyPI](https://pypi.org/project/nautilus_trader/)
- [NautilusTrader RELEASES.md](https://raw.githubusercontent.com/nautechsystems/nautilus_trader/master/RELEASES.md)
- Definicja AUREX: projekt „IT Projects”, plik `claude/aurex-project-definition.md`, wersja 0.1 z 10.11.2026
- Standardy repozytorium: [xsmartbartx/COPILOT-PROMPTS](https://github.com/xsmartbartx/COPILOT-PROMPTS)
- Literatura metodyczna: M. López de Prado, „Advances in Financial Machine Learning” (2018); D. Bailey, M. López de Prado, „The Deflated Sharpe Ratio” (2014); D. Bailey, J. Borwein, M. López de Prado, Q. Zhu, „The Probability of Backtest Overfitting” (2017)
