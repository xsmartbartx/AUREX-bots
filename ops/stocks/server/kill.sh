#!/bin/sh
# Wyłącznik z terminala serwera: zamyka wszystkie pozycje na koncie paper i blokuje nowe zlecenia.
# Działa bez konsoli, także gdy kontener bota stoi albo ciągle się restartuje. Najpierw próbuje w
# osobnym kontenerze, który łączy się z Alpaką bez pośrednika. Nowy kontener nie powstanie przy pełnym
# dysku, więc potem próbuje w tych, które już działają.
set -u
cd /opt/aurex-bots || exit 1

panel=https://app.alpaca.markets/paper/dashboard/overview
# Gdy Alpaca nie odpowiada, już pierwsza próba trwa półtorej minuty, więc link jest na początku.
echo "Zamykam pozycje. To może potrwać kilka minut. Zamkniesz je też w panelu Alpaki: $panel" >&2

attempt() {
    where=$1
    shift
    echo "Wyłącznik, $where:"
    "$@" </dev/null
    code=$?
    # 3: giełda jest zamknięta, a sprzedaż czeka na otwarcie.
    if [ "$code" = 0 ] || [ "$code" = 3 ]; then
        echo "Wyłącznik zadziałał, $where."
        exit "$code"
    fi
    echo "Nie udało się, $where (kod $code)." >&2
}

set -- stocks kill --secrets /run/aurex/alpaca \
    --unlock "w konsoli, strona Sterowanie, Zdejmij blokadę" "$@"
attempt "nowy kontener" docker compose run --rm --no-deps -T kill "$@"
attempt "działający kontener bota" docker compose exec -T bot aurex-bots "$@"
attempt "działający kontener strażnika" docker compose exec -T watchdog aurex-bots "$@"
cat >&2 <<TEXT
UWAGA: żadna próba się nie udała. Pozycje mogą być nadal otwarte.
Zamknij je w panelu Alpaki: $panel
TEXT
exit "$code"
