#!/bin/sh
# Klucze Alpaki i hasło konsoli. Wpisuje je właściciel, na ekranie ich nie widać.
#   ./setup.sh keys        klucze konta paper
#   ./setup.sh password    hasło konsoli
set -eu
cd /opt/aurex-bots
case "${1:-}" in
keys)
    docker compose run --rm --no-deps setup stocks keys --secrets /run/aurex/alpaca
    # Działające programy czytają klucze przy starcie.
    for service in bot watchdog; do
        if [ -n "$(docker compose ps --quiet "$service")" ]; then
            docker compose restart "$service"
        fi
    done
    ;;
password)
    docker compose run --rm --no-deps setup \
        console password --login /run/aurex/login --control-key /run/aurex/control
    ;;
*)
    echo "Użycie: ./setup.sh keys albo ./setup.sh password" >&2
    exit 2
    ;;
esac
