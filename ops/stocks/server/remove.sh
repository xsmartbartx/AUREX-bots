#!/bin/sh
# Usuwa bota z serwera i zostawia kopię dzienników w /opt/aurex-bots/backups.
# Rusza tylko projekt aurex-bots, wszystko z nazwy. Z --dry-run tylko wypisuje polecenia.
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

run docker compose stop
# Bez udanej kopii skrypt kończy się tutaj.
run ./backup.sh
run docker compose --profile setup down
for name in data view console lab inbox; do
    run docker volume rm "aurex-bots_$name"
done
for path in releases/*/; do
    tag=${path#releases/}
    run docker image rm "aurex-bots:${tag%/}"
done
run sudo rm -rf /opt/aurex-bots/secrets
run rm -rf /opt/aurex-bots/releases /opt/aurex-bots/history
run rm -f release release.previous compose.yaml \
    kill.sh setup.sh start.sh activate.sh rollback.sh backup.sh platform.sh
echo "Zostały kopie: /opt/aurex-bots/backups"
