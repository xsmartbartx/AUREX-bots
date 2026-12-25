#!/bin/sh
# Sprawdza, które porty serwera widać z kontenerów bota i konsoli. Tylko otwiera i zamyka
# połączenie TCP, niczego nie wysyła i niczego nie zmienia. O zaporze decyduje właściciel.
set -eu
cd /opt/aurex-bots
ports=$(ss -ltnH | awk '{print $4}' | grep -v '^127\.' | grep -v '^\[::1\]' | sed 's/.*://' | sort -nu)
for service in bot console; do
    id=$(docker compose ps --quiet "$service")
    [ -n "$id" ] || { echo "  $service: kontener nie działa, nie sprawdziłem"; continue; }
    gateway=$(docker inspect --format '{{range .NetworkSettings.Networks}}{{.Gateway}} {{end}}' "$id")
    targets="169.254.169.254:80"
    for address in $(echo "$gateway" | tr ' ' '\n' | grep -E '^[0-9.]+$|^[0-9a-f:]*:[0-9a-f:]*$' || true); do
        for port in $ports; do targets="$targets $address:$port"; done
    done
    # shellcheck disable=SC2086 # adresy mają być osobnymi argumentami
    docker compose exec -T "$service" python - "$service" $targets <<'PYTHON'
import socket
import sys
from concurrent.futures import ThreadPoolExecutor


def is_open(target: str) -> bool:
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), 2).close()
    except OSError:
        return False
    return True


service, *targets = sys.argv[1:]
with ThreadPoolExecutor(16) as pool:
    found = [t for t, seen in zip(targets, pool.map(is_open, targets), strict=True) if seen]
if found:
    print(f"  UWAGA: {service} łączy się z: {', '.join(found)}")
else:
    print(f"  {service}: żaden z {len(targets)} adresów nie odpowiada")
PYTHON
done
