# ADR-B06: Silnik ryzyka jako jedyna droga do zleceń

- **Status:** Proponowana (21.12.2026); wdrożona w kodzie (`src/aurex_bots/risk/`)

## Kontekst

Strategie, modele ML i sygnały zewnętrzne mogą się mylić, a treści z newsów i komunikatorów
mogą zawierać prompt injection. Żaden z tych komponentów nie może samodzielnie złożyć zlecenia.

## Decyzja

1. Strategia zwraca `PositionIntent` (kierunek, stop-loss, pewność, uzasadnienie), nigdy
   zlecenie ani wielkość nowej pozycji.
2. `RiskEngine.evaluate` jest jedyną funkcją, która zamienia intencję w `RiskDecision`
   z ilością i ceną graniczną. Nie wykonuje I/O, a jej obliczenia są deterministyczne:
   te same dane wejściowe i ten sam zegar dają tę samą decyzję. Wyjątkiem jest
   identyfikator decyzji: domyślna fabryka nadaje nowy przy każdym wywołaniu, a od niego
   zależy identyfikator zlecenia. Ponowienie wysyłki musi więc używać pierwotnej decyzji
   (albo kontrolowanej fabryki identyfikatorów), a nie oceniać intencję od nowa.
3. `Order.from_decision` tworzy zlecenie tylko z decyzji zaakceptowanej; identyfikator klienta
   wynika z identyfikatora decyzji (idempotencja przy ponowieniu).
4. Granice są sprawdzane automatycznie przez `import-linter` w CI:
   - `core` nie importuje żadnego innego modułu,
   - `risk` importuje tylko `core`.
   - `strategies`, `strategy_runtime` i `quant_lab` nie importują `execution`,
   - `execution` importuje tylko `core` i `processing`, a przyjmuje wyłącznie `Order`, który
     powstaje w `Order.from_decision` i ma status „do wysłania”.
   Przy dodaniu `analysis` dojdzie taki sam zakaz dla niego.

## Konsekwencje

- Każda odmowa ma listę sprawdzonych limitów i powód, który trafia do `ledger`.
- Wyjątek: `watchdog` może sprzedać całą pozycję bez decyzji `risk`, gdy bot nie działa. Składa
  tylko zlecenia `reduce_only`, a otworzyć pozycji nie umie.
- Moduły krytyczne (`core`, `risk`, `execution`) wymagają 90% pokrycia testami; `risk` i
  `execution` mają testy własności.
