#!/bin/sh
# Uruchamia wszystkie cztery programy. Bot po pierwszym starcie jest wstrzymany.
set -eu
cd /opt/aurex-bots
ready() {
    docker compose run --rm --no-deps -T --entrypoint test setup -s "$1" </dev/null
}
missing=0
if ! ready /run/aurex/alpaca/alpaca_key_id || ! ready /run/aurex/alpaca/alpaca_secret_key; then
    echo "Brakuje kluczy Alpaki: /opt/aurex-bots/setup.sh keys"
    missing=1
fi
if ! ready /run/aurex/login/console-login; then
    echo "Brakuje hasła konsoli: /opt/aurex-bots/setup.sh password"
    missing=1
fi
if [ "$missing" = 1 ]; then
    echo "Niczego nie uruchomiłem. Potem: /opt/aurex-bots/start.sh"
    exit 3
fi
docker compose up --detach --remove-orphans
docker compose ps
