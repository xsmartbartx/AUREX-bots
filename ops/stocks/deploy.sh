#!/usr/bin/env bash
# Wdrożenie z Maca przez SSH: obraz, pliki, porównanie stanu platformy przed i po.
#   ops/stocks/deploy.sh                 wdraża bieżący commit na serwer nexora
#   ops/stocks/deploy.sh --dry-run       sprawdza serwer i pokazuje, co by zrobił; niczego nie zmienia
#   ops/stocks/deploy.sh --history       wysyła też historię cen do badań (262 MB)
#   ops/stocks/deploy.sh --host NAZWA    inny serwer z ~/.ssh/config
#
# Na serwerze zmienia tylko /opt/aurex-bots i projekt compose aurex-bots. Nie usuwa obrazów, nie
# restartuje Dockera i nie rusza Caddy, DNS ani platformy. Serwer niczego nie pobiera z internetu.
set -euo pipefail

host=nexora
dry=0
history=0
while [ $# -gt 0 ]; do
    case "$1" in
    --dry-run) dry=1 ;;
    --history) history=1 ;;
    --host) host=${2:?podaj nazwę serwera}; shift ;;
    *) echo "Nieznana opcja: $1" >&2; exit 2 ;;
    esac
    shift
done

root=/opt/aurex-bots
site=https://onenexora.com
quiet_minutes=10
cd "$(dirname "$0")/../.."
tag=$(git rev-parse --short=12 HEAD)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

say() { printf '\n== %s\n' "$*"; }
stop() { echo "STOP: $*" >&2; exit 1; }
remote() { ssh -o BatchMode=yes -o ConnectTimeout=15 "$host" "$@"; }
site_status() { curl --silent --output /dev/null --max-time 15 --write-out '%{http_code}' "$site" || true; }

say "Commit $tag"
# Do obrazu trafia tylko to, co jest w commicie, więc niezapisane zmiany muszą zatrzymać wdrożenie.
[ -z "$(git status --porcelain --untracked-files=no)" ] || stop "są niezapisane zmiany w repozytorium"

say "Serwer przed zmianą, tylko odczyt"
remote sh -s -- "$quiet_minutes" <<'REMOTE' || stop "serwer nie spełnia warunków"
set -eu
problem() { echo "  NIE  $*"; bad=1; }
fine() { echo "  OK   $*"; }
bad=0
docker=$(docker version --format '{{.Server.Version}}')
[ "${docker%%.*}" -ge 28 ] && fine "Docker $docker" || problem "Docker $docker, potrzebny co najmniej 28"
[ "$(uname -m)" = aarch64 ] && fine "procesor aarch64" || problem "procesor $(uname -m)"
# Z SELinuksem w Dockerze kontenery nie odczytałyby katalogów secrets i history.
case "$(docker info --format '{{.SecurityOptions}}')" in
*name=selinux*) problem "Docker wymusza SELinux" ;;
*) fine "Docker nie wymusza SELinuksa" ;;
esac
memory=$(awk '/^MemAvailable:/ {print int($2 / 1024)}' /proc/meminfo)
[ "$memory" -ge 2560 ] && fine "wolna pamięć $memory MB" || problem "wolna pamięć $memory MB, potrzeba 2560"
disk=$(df --output=avail -m /var/lib | tail -1 | tr -d ' ')
[ "$disk" -ge 5120 ] && fine "wolny dysk $disk MB" || problem "wolny dysk $disk MB, potrzeba 5120"
owner=$(docker ps --filter publish=8090 --format '{{.Names}}')
command -v ss >/dev/null || owner="nie wiadomo co, brak programu ss"
if [ -z "$owner" ] && ss -ltnH | awk '{print $4}' | grep -q ':8090$'; then owner="inny program"; fi
case "$owner" in "" | aurex-bots-console-1) fine "port 8090" ;; *) problem "port 8090 zajmuje $owner" ;; esac
# Trwające wdrożenie platformy przeczekujemy.
since=$(($(date +%s) - $1 * 60))
fresh=$(docker ps --format '{{.Names}}' | grep -v '^aurex-bots-' | while read -r name; do
    started=$(date -d "$(docker inspect --format '{{.State.StartedAt}}' "$name")" +%s)
    if [ "$started" -gt "$since" ]; then printf '%s ' "$name"; fi
done)
[ -z "$fresh" ] && fine "platforma bez zmian od $1 min" || problem "w ostatnich $1 min wystartowały: $fresh"
exit "$bad"
REMOTE

remote sh -s <ops/stocks/server/platform.sh >"$work/before"
status_before=$(site_status)
echo "  platforma: $(grep -c '^kontener' "$work/before") kontenerów, $site odpowiada $status_before"

if [ "$dry" = 1 ]; then
    say "Próba na sucho: tyle zmieniłoby prawdziwe wdrożenie"
    cat <<PLAN
  Mac       obraz aurex-bots:$tag z commitu $tag
  serwer    obraz aurex-bots:$tag wczytany przez SSH
  katalog   $root i w nim releases/$tag, secrets/{alpaca,login,control,alerts-bot,alerts-watchdog}, history, backups
  pliki     compose.yaml, $(cd ops/stocks/server && echo *.sh)
  kontenery aurex-bots-{bot,watchdog,egress,console,lab}-1
  sieci     aurex-bots_alpaca, aurex-bots_egress, aurex-bots_console
  wolumeny  aurex-bots_{data,view,console,lab} na dysku, aurex-bots_inbox w pamięci
  port      127.0.0.1:8090
PLAN
    exit 0
fi

say "Obraz aurex-bots:$tag"
mkdir "$work/source"
git archive HEAD | tar -x -C "$work/source"
docker build --platform linux/arm64 --build-arg "COMMIT=$tag" \
    -f "$work/source/ops/stocks/Dockerfile" -t "aurex-bots:$tag" "$work/source"

say "Katalogi i pliki w $root"
# Jedyne miejsce z sudo: /opt należy do roota, a katalogi sekretów do użytkownika z kontenera.
remote sh -s -- "$root" "$tag" <<'REMOTE'
set -eu
me=$(id -un) group=$(id -gn)
[ -d "$1" ] || sudo install -d -o "$me" -g "$group" -m 755 "$1"
[ -d "$1/secrets" ] || install -d -m 755 "$1/secrets"
for name in alpaca login control alerts-bot alerts-watchdog; do
    [ -d "$1/secrets/$name" ] || sudo install -d -o 10001 -g 10001 -m 700 "$1/secrets/$name"
done
install -d -m 755 "$1/releases" "$1/releases/$2" "$1/history"
install -d -m 700 "$1/backups"
REMOTE
mkdir "$work/release"
sed "s#image: aurex-bots:local#image: aurex-bots:$tag#" "$work/source/ops/stocks/compose.yaml" \
    >"$work/release/compose.yaml"
grep -q "image: aurex-bots:$tag" "$work/release/compose.yaml" || stop "compose.yaml bez wersji obrazu"
cp "$work/source/ops/stocks/server/"*.sh "$work/release/"
tar -c -C "$work/release" . | remote "tar -x --no-same-owner -C $root/releases/$tag"
if [ "$history" = 1 ]; then
    remote "cat > $root/history/history.part && mv $root/history/history.part $root/history/history.duckdb && chmod 644 $root/history/history.duckdb" \
        <data/stocks/history.duckdb
fi

say "Obraz na serwer"
docker save "aurex-bots:$tag" | gzip -1 | remote "gzip -d | docker load"

say "Uruchomienie"
code=0
remote "$root/releases/$tag/activate.sh $tag" || code=$?
[ "$code" = 0 ] || [ "$code" = 3 ] || echo "Uruchomienie nie powiodło się (kod $code). Powrót: ssh $host $root/rollback.sh"

say "Platforma po zmianie"
remote sh -s <"$work/release/platform.sh" >"$work/after"
if diff "$work/before" "$work/after"; then
    echo "  bez zmian"
else
    echo "  UWAGA: powyższe linie zmieniły się w trakcie wdrożenia, sprawdź je"
fi
echo "  $site: przed $status_before, po $(site_status)"
if [ "$code" = 0 ]; then
    say "Konsola"
    remote sh -s -- "$root" <<'REMOTE'
set -eu
cd "$1"
for _ in 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15; do
    health=$(curl --silent --max-time 3 --output /dev/null --write-out '%{http_code}' http://127.0.0.1:8090/health || true)
    [ "$health" = 200 ] && break
    sleep 2
done
echo "  http://127.0.0.1:8090/health: $health"
echo "  nasłuch: $(ss -ltnH | awk '{print $4}' | grep ':8090$' | tr '\n' ' ')"
# Sieć konsoli nie tłumaczy adresów, więc połączenie na zewnątrz ma się nie udać.
if docker compose exec -T console python -c 'import socket; socket.create_connection(("1.1.1.1", 443), 5)' 2>/dev/null; then
    echo "  UWAGA: konsola ma wyjście do internetu"
else
    echo "  konsola nie ma wyjścia do internetu"
fi
[ "$health" = 200 ]
REMOTE
    say "Sieć kontenerów"
    remote "$root/network.sh" || echo "  UWAGA: sieć nie jest taka, jak ma być. Powtórz: ssh $host $root/network.sh"
fi
exit "$code"
