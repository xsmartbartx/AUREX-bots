#!/bin/sh
# Stan wszystkiego poza aurex-bots, tylko odczyt. Do porównania przed wdrożeniem i po nim.
# Nie czyta zmiennych środowiska ani plików platformy.
set -eu
docker ps --all --format '{{.Names}}' | grep -v '^aurex-bots-' | sort | while read -r name; do
    docker inspect --format 'kontener {{.Name}} {{slice .Id 0 12}} {{.State.Status}} restarty={{.RestartCount}} start={{.State.StartedAt}}' "$name"
done
docker ps --filter health=unhealthy --format 'niezdrowy {{.Names}}' | { grep -v ' aurex-bots-' || true; } | sort
docker network ls --format 'sieć {{.Name}} {{.ID}}' | grep -v '^sieć aurex-bots_' | sort
docker volume ls --format 'wolumen {{.Name}}' | grep -v '^wolumen aurex-bots_' | sort
ss -ltnH | awk '{print "port " $4}' | grep -v ':8090$' | sort -u
