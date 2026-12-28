#!/bin/sh
# Sprawdza sieć kontenerów. Bot i strażnik mają się łączyć tylko przez pośrednika i tylko z nazwami z
# jego listy, więc żaden adres serwera ani chmury nie może im odpowiedzieć, także przez pośrednika.
# Tylko otwiera i zamyka połączenia TCP, niczego nie wysyła i niczego nie zmienia. O zaporze serwera
# decyduje właściciel. Kod 1: bot albo strażnik nie działa, nie ma łączności z Alpaką albo widzi coś,
# czego nie powinien.
set -eu
cd /opt/aurex-bots
ports=$(ss -ltnH | awk '{print $4}' | grep -v '^127\.' | grep -v '^\[::1\]' | sed 's/.*://' | sort -nu)
# Bramy sieci projektu i własny adres serwera; metadane i dyski sieciowe chmury mają stałe adresy.
addresses=$(
    for network in $(docker network ls --quiet --filter label=com.docker.compose.project=aurex-bots); do
        docker network inspect --format '{{range .IPAM.Config}}{{.Gateway}} {{end}}' "$network"
    done | tr ' ' '\n' | grep -E '^[0-9.]+$|^[0-9a-f:]*:[0-9a-f:]*$' || true
    ip -4 route get 1.1.1.1 2>/dev/null | sed -n 's/.* src \([0-9.]*\).*/\1/p'
)
targets="169.254.169.254:80 169.254.0.2:3260"
for address in $addresses; do
    for port in $ports; do targets="$targets $address:$port"; done
done
result=0
for service in bot watchdog console; do
    # Konsola nie używa pośrednika, a jej wynik jest tylko do wiadomości.
    strict=1
    [ "$service" = console ] && strict=0
    if [ -z "$(docker compose ps --quiet --status running "$service")" ]; then
        echo "  $service: kontener nie działa, nie sprawdziłem"
        [ "$strict" = 0 ] || result=1
        continue
    fi
    # shellcheck disable=SC2086 # adresy mają być osobnymi argumentami
    docker compose exec -T "$service" python - "$service" $targets <<'PYTHON' || [ "$strict" = 0 ] || result=1
import os
import socket
import sys
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

PROXY = urlsplit(os.environ.get("HTTPS_PROXY", ""))


def connects(target: str) -> bool:
    host, port = target.rsplit(":", 1)
    try:
        socket.create_connection((host, int(port)), 2).close()
    except OSError:
        return False
    return True


def tunnels(target: str) -> bool:
    try:
        with socket.create_connection((PROXY.hostname, PROXY.port), 15) as link:
            link.sendall(f"CONNECT {target} HTTP/1.1\r\n\r\n".encode())
            return b" 200 " in link.recv(4096).split(b"\r\n", 1)[0]
    except OSError:
        return False


def reached(check, targets, at_once):
    with ThreadPoolExecutor(at_once) as pool:
        return [t for t, seen in zip(targets, pool.map(check, targets), strict=True) if seen]


service, *targets = sys.argv[1:]
found = reached(connects, targets, 32)
alpaca = True
if PROXY.hostname:
    outside = ["1.1.1.1:443", "example.com:443"]
    found += [f"{t} bez pośrednika" for t in reached(connects, ["1.1.1.1:443"], 1)]
    found += [f"{t} przez pośrednika" for t in reached(tunnels, [*targets, *outside], 8)]
    alpaca = tunnels("paper-api.alpaca.markets:443")
    print(f"  {service}: Alpaka przez pośrednika {'odpowiada' if alpaca else 'NIE ODPOWIADA'}")
if found:
    print(f"  UWAGA: {service} łączy się z: {', '.join(found)}")
else:
    print(f"  {service}: żaden z {len(targets)} adresów serwera i chmury nie odpowiada")
sys.exit(bool(found) or not alpaca)
PYTHON
done
exit "$result"
