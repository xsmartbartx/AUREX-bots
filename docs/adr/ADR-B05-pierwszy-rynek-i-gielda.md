# ADR-B05: Pierwszy rynek i giełda

- **Status:** Zaakceptowany 21.12.2026. Właściciel wybrał wariant A: Kraken (spot, perpetual później).

## Kontekst

Dokument źródłowy proponuje krypto spot i perpetual na giełdzie z zezwoleniem CASP (MiCA). Od
1 lipca 2026 usługi kryptoaktywów w UE wymagają zezwolenia CASP. Przykład w dokumencie używał
Binance, ale **Binance nie ma zezwolenia CASP** i w czerwcu 2026 wycofał wniosek w UE, więc
odpada.

## Warianty

| Wariant | Zezwolenia | Derywaty dla klientów z UE | Adapter NautilusTrader | Uwagi |
| --- | --- | --- | --- | --- |
| **Kraken** (rekomendacja) | CASP (Irlandia), MiFID (Cypr) | Regulowane perpetual, do 10x | Tak (`nautilus_kraken`) | Spot na start, perpetual i carry później |
| OKX | CASP (Malta), MiFID (Malta) | X-Perps (kontrakt 5-letni, nie klasyczny perpetual) | Tak | Dobre API; inny model kontraktu |
| Bybit EU | CASP (Austria) | Brak perpetual w EOG | Tak | Tylko spot; odpada strategia carry |
| Interactive Brokers | Broker z licencją MiFID | Akcje, ETF, futures | Tak | Handel w godzinach sesji; płatne dane do użytku algorytmicznego |

Źródła: [coinperps.com, lipiec 2026](https://www.coinperps.com/learn/mica-licensed-exchanges),
[micawatch.com, rejestr z 18.11.2026](https://micawatch.com/article/mica-licensed-crypto-exchanges-list-2026),
[NautilusTrader: integracja Kraken](https://nautilustrader.io/docs/latest/integrations/kraken/).
Stan zezwoleń trzeba sprawdzić w rejestrze ESMA przed pilotem na żywo.

## Rekomendacja

Kraken: zezwolenie CASP i regulowane derywaty w UE, gotowy adapter, handel 24/7. Start od
spot (BTC/USD, ETH/USD), bez dźwigni; perpetual dopiero po pilocie i osobnej decyzji.

## Decyzja

Kraken. Pierwsze instrumenty: BTC/USD i ETH/USD na rynku spot, bez dźwigni. Kontrakty
perpetual (do 10x dla klientów z UE) dopiero po pilocie i po osobnej decyzji właściciela.

## Konsekwencje

- Kroki 5–7 (dane rynkowe, historia, model kosztów) powstały dla Krakena: pakiet
  `aurex_bots.integration.kraken` (publiczne REST i WebSocket v2), moduły `market_data` i
  `processing.costs`. Opis w [`docs/market-data.md`](../market-data.md).
- Identyfikatory instrumentów mają postać symbolu WebSocket v2 z dopiskiem giełdy:
  `BTC/USD.KRAKEN`, `ETH/USD.KRAKEN`. Stare kody Krakena (`XBT`, `XDG`) są zamieniane na
  `BTC`, `DOGE`.
- `config/risk-policy.yaml` i przykładowy bot używają tych identyfikatorów.
- Handel (zlecenia) pójdzie przez adapter NautilusTradera dla Krakena w kroku 8 i dalszych.
