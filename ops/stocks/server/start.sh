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
# Po pełnym dysku Docker potrafi pokazywać „Up” przy programie, który nie działa. Wtedy „up” go
# omija, więc prawdziwy stan pokazuje dopiero inspect, a podnosi go restart.
down() {
    for service in bot watchdog console lab; do
        id=$(docker compose ps --all --quiet "$service")
        state=$([ -z "$id" ] || docker inspect --format '{{.State.Status}}' "$id" || true)
        [ "$state" = running ] || printf '%s ' "$service"
    done
}
stopped=$(down)
if [ -n "$stopped" ]; then
    echo "Nie działa: ${stopped}- uruchamiam jeszcze raz"
    # shellcheck disable=SC2086 # nazwy mają być osobnymi argumentami
    docker compose restart $stopped || true
    sleep 3
    stopped=$(down)
fi
docker compose ps
if [ -n "$stopped" ]; then
    echo "UWAGA: dalej nie działa: $stopped" >&2
    echo "Sprawdź miejsce na dysku: df -h /var/lib, a potem: docker compose logs --tail 50 $stopped" >&2
    exit 1
fi
