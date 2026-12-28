"""Skrypt start.sh z serwera, z podstawionym Dockerem: co mówi, gdy czegoś brakuje."""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[3] / "ops/stocks/server/start.sh"
KEYS = ("alpaca/alpaca_key_id", "alpaca/alpaca_secret_key")
PASSWORD = "login/console-login"
#: ``compose run`` wykonuje sprawdzenie z ``start.sh`` w katalogu próby albo nie tworzy kontenera.
DOCKER = """#!/bin/sh
case "$*" in
info*) echo "$HOME" ;;
"compose run"*)
    if [ -n "$NO_SPACE" ]; then echo "no space left on device" >&2; exit 1; fi
    for last in "$@"; do :; done
    sh -c "$(printf '%s' "$last" | sed "s#/run/aurex#$HOME/secrets#")" ;;
"compose up"*) echo "programy ruszyły" ;;
"compose ps --all --quiet"*) echo kontener ;;
inspect*) echo running ;;
esac
"""


def start(
    path: Path, *present: str, alerts: tuple[str, ...] = (), no_space: bool = False
) -> subprocess.CompletedProcess[str]:
    tools = path / "bin"
    tools.mkdir()
    for name, text in (
        ("docker", DOCKER),
        (
            "start.sh",
            SCRIPT.read_text(encoding="utf-8").replace("cd /opt/aurex-bots", f"cd {path}"),
        ),
    ):
        (tools / name).write_text(text, encoding="utf-8")
        (tools / name).chmod(0o755)
    for name in (*KEYS, PASSWORD):
        file = path / "secrets" / name
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("x" if name in present else "", encoding="utf-8")
    for name in alerts:
        (path / "secrets" / name).parent.mkdir(exist_ok=True)
        (path / "secrets" / name).write_text("x", encoding="utf-8")
    env = {
        "PATH": f"{tools}:{os.environ['PATH']}",
        "HOME": str(path),
        "NO_SPACE": "1" if no_space else "",
    }
    return subprocess.run(  # noqa: S603 - skrypt z repozytorium
        [str(tools / "start.sh")], env=env, capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize(
    ("present", "missing"),
    [
        ((), {"kluczy Alpaki", "hasła konsoli"}),
        (KEYS, {"hasła konsoli"}),
        ((KEYS[0], PASSWORD), {"kluczy Alpaki"}),
    ],
)
def test_start_names_only_what_is_missing(
    tmp_path: Path, present: tuple[str, ...], missing: set[str]
) -> None:
    result = start(tmp_path, *present)

    assert result.returncode == 3
    named = {w for w in ("kluczy Alpaki", "hasła konsoli") if f"Brakuje {w}" in result.stdout}
    assert named == missing
    assert "programy ruszyły" not in result.stdout


def test_start_without_space_does_not_blame_the_keys(tmp_path: Path) -> None:
    result = start(tmp_path, *KEYS, PASSWORD, no_space=True)

    assert result.returncode == 1
    assert "Najczęstszy powód to pełny dysk. Wolne miejsce: " in result.stderr
    assert "no space left on device" in result.stderr
    assert "Brakuje" not in result.stdout + result.stderr
    assert "programy ruszyły" not in result.stdout


def test_start_runs_the_programs_when_everything_is_there(tmp_path: Path) -> None:
    result = start(tmp_path, *KEYS, PASSWORD)

    assert result.returncode == 0, result.stderr
    assert "programy ruszyły" in result.stdout
    assert "Alarmy, bot: wyłączone. Włącza je /opt/aurex-bots/setup.sh alerts bot" in result.stdout


def test_start_says_which_alerts_are_on(tmp_path: Path) -> None:
    names = ("telegram-token", "telegram-chat-id", "pushover-token", "pushover-user")
    alerts = (*(f"alerts-bot/{n}" for n in names), *(f"alerts-watchdog/{n}" for n in names[:3]))
    result = start(tmp_path, *KEYS, PASSWORD, alerts=alerts)

    assert result.returncode == 0, result.stderr
    assert "Alarmy, bot: Telegram Pushover\n" in result.stdout
    assert "Alarmy, watchdog: Telegram Pushover (niepełny, nie działa)\n" in result.stdout
