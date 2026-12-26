#!/bin/sh
# Układa w pustym katalogu to, co na serwerze leży w /opt/aurex-bots, ale z atrapą Alpaki.
#   ops/stocks/trial/prepare.sh KATALOG [CHWILA]    np. 2027-01-11T09:24, czas nowojorski
# Potem w KATALOGU: ./setup.sh password, ./start.sh, http://127.0.0.1:8090
set -eu
repo=$(cd "$(dirname "$0")/../../.." && pwd)
directory=${1:?podaj katalog próby}
moment=${2:-2027-01-11T09:24}
for name in alpaca login control alerts-bot alerts-watchdog; do
    mkdir -p "$directory/secrets/$name"
done
mkdir -p "$directory/history"
directory=$(cd "$directory" && pwd)
shift_s=$(python3 -c '
import sys, time
from datetime import datetime
from zoneinfo import ZoneInfo
start = datetime.fromisoformat(sys.argv[1]).replace(tzinfo=ZoneInfo("America/New_York"))
print(int(start.timestamp() - time.time()))' "$moment")
cp "$repo/ops/stocks/compose.yaml" "$directory/compose.yaml"
sed -e "s#TRIAL_REPO/#$repo/#" -e "s#SHIFT_SECONDS#$shift_s#" \
    "$repo/ops/stocks/trial/compose.yaml" >"$directory/compose.override.yaml"
for file in "$repo/ops/stocks/server/"*.sh; do
    sed -e "s#/opt/aurex-bots#$directory#g" -e 's/aurex-bots_/aurex-bots-trial_/g' \
        "$file" >"$directory/${file##*/}"
    chmod +x "$directory/${file##*/}"
done
# Atrapa nie sprawdza kluczy, a start.sh pyta tylko, czy pliki istnieją.
printf 'PK-zmyslony-klucz-do-atrapy' >"$directory/secrets/alpaca/alpaca_key_id"
printf 'zmyslony-sekret-do-atrapy' >"$directory/secrets/alpaca/alpaca_secret_key"
chmod 600 "$directory/secrets/alpaca/"*
echo "Próba w $directory, na giełdzie jest teraz $moment"
