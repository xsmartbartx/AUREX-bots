#!/bin/sh
# Usuwa bota z serwera i zostawia kopię dzienników w /opt/aurex-bots/backups.
# Rusza tylko projekt aurex-bots, wszystko z nazwy. Z --dry-run tylko wypisuje polecenia.
# Przerwane usuwanie można uruchomić jeszcze raz: brakujące rzeczy pomija.
set -eu
cd /opt/aurex-bots
dry=0
[ "${1:-}" = --dry-run ] && dry=1
run() {
    if [ "$dry" = 1 ]; then echo "+ $*"; else "$@"; fi
}

echo "Otwartych pozycji ten skrypt nie zamyka. Zostają na koncie paper ze stop-lossami."
echo "Jeśli mają zniknąć, najpierw uruchom /opt/aurex-bots/kill.sh."
if [ "$dry" = 0 ]; then
    printf 'Usunąć kontenery, dane, klucze i obrazy aurex-bots? Wpisz USUŃ: '
    read -r answer
    [ "$answer" = "USUŃ" ] || { echo "Niczego nie usunąłem."; exit 1; }
fi

if [ -f compose.yaml ]; then
    run docker compose stop
    if ! run ./backup.sh; then
        echo "Kopia się nie udała, więc niczego nie usunąłem. Programy stoją." >&2
        echo "Uruchomisz je z powrotem: /opt/aurex-bots/start.sh" >&2
        exit 1
    fi
    run docker compose --profile setup down
elif docker volume inspect aurex-bots_data >/dev/null 2>&1; then
    echo "Są dane, a nie ma compose.yaml, więc nie zrobię kopii. Niczego nie usunąłem." >&2
    exit 1
fi
# Klucze najpierw, żeby nie zostały, gdy zawiedzie coś dalej.
run sudo rm -rf /opt/aurex-bots/secrets
for name in data view console lab inbox; do
    run docker volume rm --force "aurex-bots_$name"
done
for path in releases/*/; do
    [ -d "$path" ] || continue
    tag=${path#releases/}
    image="aurex-bots:${tag%/}"
    if docker image inspect "$image" >/dev/null 2>&1; then
        run docker image rm "$image" || echo "Obraz $image został, usuń go ręcznie." >&2
    else
        echo "Obrazu $image już nie ma."
    fi
done
run rm -rf /opt/aurex-bots/releases /opt/aurex-bots/history
run rm -f release release.previous compose.yaml \
    kill.sh setup.sh start.sh activate.sh rollback.sh backup.sh platform.sh network.sh remove.sh
echo "Zostały kopie: /opt/aurex-bots/backups"
echo "Klucze Alpaki przestaną działać dopiero po unieważnieniu ich w panelu Alpaki:"
echo "https://app.alpaca.markets/paper/dashboard/overview, API Keys, Regenerate albo Delete."
echo "Boty z alarmami usuwasz w Telegramie u @BotFather: /deletebot."
