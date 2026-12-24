#!/bin/sh
# Powrót do poprzedniej wersji. Obraz i pliki są na serwerze, więc nic się nie pobiera.
set -eu
cd /opt/aurex-bots
[ -f release.previous ] || { echo "Nie ma poprzedniej wersji" >&2; exit 1; }
exec ./activate.sh "$(cat release.previous)"
