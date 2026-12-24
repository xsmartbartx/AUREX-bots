# Checklista przed pierwszym zleceniem na żywo

> Źródło: [`docs/source/aurex-bots-architektura-i-plan.md`](../source/aurex-bots-architektura-i-plan.md), wersja 0.1 z 21.12.2026. Zmiany wprowadzamy tutaj; dokument źródłowy zostaje bez zmian jako zapis decyzji.

- [ ] Klucz API bez wypłat i przelewów, z listą IP, zapisany w sejfie
- [ ] Subkonto z kapitałem pilota
- [ ] Limity z polityki ryzyka wczytane i przetestowane
- [ ] Aktywna wersja polityki i kolejka zmian limitów zapisane w ledgerze; podwyższenie limitu w pliku czeka 24 h
- [ ] Ćwiczenie kill switcha na trzech poziomach zaliczone w paper
- [ ] Stop-loss po stronie giełdy stawiany przy każdym wejściu
- [ ] Rekonsyliacja bez rozbieżności przez cały okres paper
- [ ] Alerty dochodzą na telefon (test)
- [ ] `watchdog` na osobnym serwerze; test utraty pulsu zaliczony
- [ ] Kopia zapasowa i test odtworzenia zaliczone
- [ ] Runbooki przeczytane; kontakt do wsparcia giełdy pod ręką
- [ ] Twoja decyzja o starcie zapisana w dzienniku audytu
