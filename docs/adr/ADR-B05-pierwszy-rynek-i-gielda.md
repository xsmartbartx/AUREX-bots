# ADR-B05: Pierwszy rynek i giełda

- **Status:** Czeka na wybór właściciela (21.12.2026). Rekomendacja: Kraken, start od spot.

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

## Konsekwencje po wyborze

- Kroki 5–7 (dane rynkowe, historia, model kosztów) powstają dla wybranej giełdy.
- `config/risk-policy.yaml` i przykładowe boty dostają właściwe identyfikatory instrumentów.
