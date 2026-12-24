#!/bin/sh
# Włącza wersję z /opt/aurex-bots/releases. Obraz musi już być na serwerze.
set -eu
cd /opt/aurex-bots
tag=${1:-}
case "$tag" in
"" | *[!0-9a-f]*)
    echo "Podaj wersję, jedną z:" >&2
    ls releases >&2
    exit 2
    ;;
esac
[ -f "releases/$tag/compose.yaml" ] || { echo "Nie ma wersji $tag" >&2; exit 1; }
docker image inspect "aurex-bots:$tag" >/dev/null || { echo "Nie ma obrazu $tag" >&2; exit 1; }

if [ -f release ]; then
    # Stop-lossy leżą w Alpace i działają także przez tę chwilę, a kill.sh nie potrzebuje bota.
    docker compose stop
    ./backup.sh
fi
# Podmiana przez zmianę nazwy: uruchomiony skrypt czyta dalej swoją starą treść.
for file in "releases/$tag/"*; do
    name=${file##*/}
    cp -p "$file" ".new-$name"
    mv ".new-$name" "$name"
done
active=$(cat release 2>/dev/null || true)
if [ -n "$active" ] && [ "$active" != "$tag" ]; then
    echo "$active" >release.previous
fi
echo "$tag" >release
echo "Wersja: $tag"
exec ./start.sh
