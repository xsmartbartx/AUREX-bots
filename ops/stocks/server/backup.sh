#!/bin/sh
# Kopia dzienników, audytu konsoli, rejestru prób i raportów, bez kluczy. Programy muszą stać, bo
# kopia bazy w trakcie zapisu mogłaby być uszkodzona.
set -eu
umask 077
cd /opt/aurex-bots
if [ -n "$(docker compose ps --quiet --status running --status restarting)" ]; then
    echo "Najpierw zatrzymaj programy: cd /opt/aurex-bots && docker compose stop" >&2
    exit 1
fi
mkdir -p backups
file="backups/$(date -u +%Y%m%d-%H%M%S).tar.gz"
trap 'rm -f "$file.part"' EXIT
docker compose run --rm --no-deps -T backup </dev/null >"$file.part"
gzip --test "$file.part"
tar --list --gzip --file "$file.part" >/dev/null
mv "$file.part" "$file"
echo "Kopia: /opt/aurex-bots/$file"
