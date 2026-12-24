#!/bin/sh
# Wyłącznik z terminala serwera: zamyka wszystkie pozycje na koncie paper i blokuje nowe zlecenia.
# Działa bez konsoli, także gdy kontener bota stoi albo ciągle się restartuje.
set -eu
cd /opt/aurex-bots
exec docker compose run --rm --no-deps -T bot \
    stocks kill --secrets /run/aurex/alpaca "$@" </dev/null
