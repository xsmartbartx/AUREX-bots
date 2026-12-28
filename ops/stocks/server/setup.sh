#!/bin/sh
# Klucze Alpaki, hasło konsoli i kanały alarmów. Wpisuje je właściciel, na ekranie ich nie widać.
#   ./setup.sh keys                          klucze konta paper
#   ./setup.sh password                      hasło konsoli
#   ./setup.sh alerts bot|watchdog           Telegram dla bota albo dla strażnika
#   ./setup.sh alerts bot|watchdog pushover  głośny alarm w telefonie zamiast Telegrama albo obok
#   ./setup.sh alerts-test                   wiadomość próbna wszystkimi kanałami
set -eu
cd /opt/aurex-bots
usage() {
    echo "Użycie: ./setup.sh keys | password | alerts bot|watchdog [pushover] | alerts-test" >&2
    exit 2
}
# Działające programy czytają klucze i dane kanałów przy starcie.
reload() {
    for service in "$@"; do
        if [ -n "$(docker compose ps --quiet "$service")" ]; then
            docker compose restart "$service"
        fi
    done
}
case "${1:-}" in
keys)
    docker compose run --rm --no-deps setup stocks keys --secrets /run/aurex/alpaca
    reload bot watchdog
    ;;
password)
    docker compose run --rm --no-deps setup \
        console password --login /run/aurex/login --control-key /run/aurex/control
    ;;
alerts)
    who=${2:-}
    channel=${3:-telegram}
    case "$who" in bot | watchdog) ;; *) usage ;; esac
    case "$channel" in telegram | pushover) ;; *) usage ;; esac
    docker compose run --rm --no-deps setup \
        alerts setup --channel "$channel" --secrets "/run/aurex/alerts-$who"
    reload "$who"
    ;;
alerts-test)
    # Program bez żadnego kanału (kod 3) to nie błąd, chyba że kanałów nie ma żaden z nich.
    result=3
    for who in bot watchdog; do
        echo "Kanały alarmów, $who:"
        code=0
        docker compose run --rm --no-deps -T setup \
            alerts test --secrets "/run/aurex/alerts-$who" </dev/null || code=$?
        case "$code" in
        0) [ "$result" = 1 ] || result=0 ;;
        3) ;;
        *) result=1 ;;
        esac
    done
    exit "$result"
    ;;
*) usage ;;
esac
