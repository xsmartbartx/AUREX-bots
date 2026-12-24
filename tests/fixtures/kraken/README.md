# Fixtury Krakena

- Pliki w tym katalogu są **napisane ręcznie** według dokumentacji API (REST i WebSocket v2)
  i mają wymyślone, okrągłe liczby. Służą testom, które sprawdzają konkretne wartości.
- `recorded/` to **prawdziwe odpowiedzi** nagrane 21.12.2026. Test kontraktowy
  (`test_kraken_recorded.py`) sprawdza, że parsery je przyjmują.

Odświeżenie nagrań REST: `uv run aurex-bots kraken record-fixtures`.
