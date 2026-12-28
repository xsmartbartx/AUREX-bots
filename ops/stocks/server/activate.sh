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

# Nowe pliki powstają obok, zanim cokolwiek stanie. Potem zostaje sama zmiana nazw, która uda się
# też przy pełnym dysku, a uruchomiony skrypt czyta dalej swoją starą treść.
trap 'rm -f .new-*' EXIT
active=$(cat release 2>/dev/null || true)
for file in "releases/$tag/"*; do
    cp -p "$file" ".new-${file##*/}"
done
echo "$tag" >.new-release
if [ -n "$active" ] && [ "$active" != "$tag" ]; then
    echo "$active" >.new-release.previous
fi

if [ -n "$active" ]; then
    # Stop-lossy leżą w Alpace i działają także przez tę chwilę, a kill.sh nie potrzebuje bota.
    if docker compose stop && ./backup.sh; then
        :
    elif [ "${2:-}" = --backup-optional ]; then
        echo "UWAGA: kopia się nie udała. Dzienniki zostają na miejscu, zmieniam wersję bez kopii." >&2
    else
        echo "Kopia się nie udała. Uruchamiam z powrotem dotychczasową wersję $active." >&2
        docker compose up --detach
        exit 1
    fi
fi
for file in .new-*; do
    mv "$file" "${file#.new-}"
done
echo "Wersja: $tag"
code=0
./start.sh || code=$?
# Starsze wersje nie mają pośrednika. Jego kontener usuwa wtedy start.sh, a pusta sieć by została.
if ! grep -q '^  egress:' compose.yaml && docker network inspect aurex-bots_egress >/dev/null 2>&1; then
    docker network rm aurex-bots_egress || true
fi
exit "$code"
