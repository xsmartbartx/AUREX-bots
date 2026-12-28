#!/bin/sh
# Uruchamia wszystkie cztery programy. Bot po pierwszym starcie jest wstrzymany.
set -eu
cd /opt/aurex-bots
# Wolne miejsce tam, gdzie Docker trzyma kontenery. Puste, gdy nie da się tego odczytać.
free=$(df -Pm "$(docker info --format '{{.DockerRootDir}}')" 2>/dev/null | awk 'NR == 2 {print $4}')
if [ -n "$free" ] && [ "$free" -lt 200 ]; then
    echo "UWAGA: na dysku Dockera zostało $free MB wolnego miejsca." >&2
fi
# Pliki sprawdza kontener, bo tylko on może je czytać. Przy pełnym dysku nie powstanie, a kod wyjścia
# jest wtedy taki sam jak przy braku pliku, dlatego liczy się dopiero słowo „sprawdzone".
found=$(docker compose run --rm --no-deps -T --entrypoint sh setup -c '
    cd /run/aurex || exit
    for file in alpaca/alpaca_key_id alpaca/alpaca_secret_key login/console-login \
        alerts-bot/telegram-token alerts-bot/telegram-chat-id \
        alerts-bot/pushover-token alerts-bot/pushover-user \
        alerts-watchdog/telegram-token alerts-watchdog/telegram-chat-id \
        alerts-watchdog/pushover-token alerts-watchdog/pushover-user; do
        if [ -s "$file" ] && [ -r "$file" ]; then echo "$file"; fi
    done
    echo sprawdzone' </dev/null) || true
has() { printf '%s\n' "$found" | grep -qx "$1"; }
if ! has sprawdzone; then
    echo "Docker nie uruchomił kontenera, więc nie wiem, czy klucze i hasło są na miejscu." >&2
    echo "Najczęstszy powód to pełny dysk. Wolne miejsce: ${free:-nie wiadomo ile} MB." >&2
    echo "Niczego nie uruchomiłem. Zwolnij miejsce, a potem: /opt/aurex-bots/start.sh" >&2
    exit 1
fi
missing=0
if ! has alpaca/alpaca_key_id || ! has alpaca/alpaca_secret_key; then
    echo "Brakuje kluczy Alpaki: /opt/aurex-bots/setup.sh keys"
    missing=1
fi
if ! has login/console-login; then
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
# Kanał ma dwa pliki. Z jednym nie działa, więc nie wolno pisać, że jest włączony.
channel() {
    if has "$2" && has "$3"; then
        channels="$channels $1"
    elif has "$2" || has "$3"; then
        channels="$channels $1 (niepełny, nie działa)"
    fi
}
for who in bot watchdog; do
    channels=
    channel Telegram "alerts-$who/telegram-token" "alerts-$who/telegram-chat-id"
    channel Pushover "alerts-$who/pushover-token" "alerts-$who/pushover-user"
    echo "Alarmy, $who:${channels:- wyłączone. Włącza je /opt/aurex-bots/setup.sh alerts $who}"
done
