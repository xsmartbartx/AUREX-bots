"""Sieć bota na serwerze: compose, wyłącznik i to, że każdy klient HTTP idzie przez pośrednika."""

from __future__ import annotations

import os
import re
import socket
import subprocess
import threading
from collections.abc import Iterator
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml
from pydantic import SecretStr

from aurex_bots.cli.context import Context
from aurex_bots.integration.alpaca import DATA_URL, PAPER_URL, AlpacaTransportError
from aurex_bots.monitoring import (
    DeliveryError,
    PushoverChannel,
    TelegramChannel,
    Urgency,
    channels,
)

ROOT = Path(__file__).resolve().parents[3]
COMPOSE: dict[str, Any] = yaml.safe_load(
    (ROOT / "ops/stocks/compose.yaml").read_text(encoding="utf-8")
)
SERVICES = COMPOSE["services"]
HOSTS = {
    urlsplit(url).hostname for url in (PAPER_URL, DATA_URL, channels._TELEGRAM, channels._PUSHOVER)
}


def test_bot_and_watchdog_have_no_way_out_but_the_proxy() -> None:
    for name in ("bot", "watchdog"):
        assert SERVICES[name]["networks"] == ["egress"]
        assert SERVICES[name]["environment"] == {"HTTPS_PROXY": "http://proxy:8080"}
    network = COMPOSE["networks"]["egress"]
    assert network["internal"] is True
    assert network["driver_opts"] == {"com.docker.network.bridge.gateway_mode_ipv4": "isolated"}


def test_proxy_allows_exactly_the_services_the_bot_uses() -> None:
    proxy = SERVICES["egress"]
    allowed = [a.removeprefix("--allow=") for a in proxy["command"] if a.startswith("--allow=")]
    assert sorted(allowed) == sorted(str(h) for h in HOSTS)
    assert "volumes" not in proxy
    assert "ports" not in proxy
    assert proxy["networks"] == {"alpaca": None, "egress": {"aliases": ["proxy"]}}
    assert (proxy["cap_drop"], proxy["read_only"], proxy["mem_limit"]) == (["ALL"], True, "64m")


def test_kill_switch_does_not_depend_on_the_proxy() -> None:
    kill = SERVICES["kill"]
    assert kill["networks"] == ["alpaca"]
    assert "environment" not in kill
    assert "depends_on" not in kill
    assert not COMPOSE["networks"]["alpaca"]


@pytest.fixture(autouse=True)
def no_proxy_settings(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ustawienia komputera nie mogą zmieniać wyniku ani wypuścić testu do prawdziwej Alpaki."""
    for name in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "NO_PROXY"):
        monkeypatch.delenv(name, raising=False)
        monkeypatch.delenv(name.lower(), raising=False)


@pytest.fixture
def proxy(monkeypatch: pytest.MonkeyPatch) -> Iterator[list[str]]:
    """Pośrednik, który zapisuje prośby i każdej odmawia."""
    asked: list[str] = []
    server = socket.create_server(("127.0.0.1", 0))

    def serve() -> None:
        while True:
            try:
                link, _ = server.accept()
            except OSError:
                return
            with link:
                asked.append(link.recv(4096).decode().split("\r\n", 1)[0])
                link.sendall(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")

    threading.Thread(target=serve, daemon=True).start()
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{server.getsockname()[1]}")
    yield asked

    server.close()


def use_every_client() -> None:
    """Klienci tacy, jakich tworzy program: bez podstawionego transportu."""
    trading, data = Context().trading_factory(None), Context().data_factory(None)
    for client in (trading, data):
        client._http.hurry(timeout_s=5, max_retries=0)
    with pytest.raises(AlpacaTransportError):
        trading.account()
    with pytest.raises(AlpacaTransportError):
        data._http.request("GET", "/v2/stocks/bars", name="bars")
    secret = SecretStr("x")
    for channel in (TelegramChannel(secret, secret), PushoverChannel(secret, secret)):
        with pytest.raises(DeliveryError) as caught:
            channel.send("próba", Urgency.CRITICAL)
        assert not caught.value.permanent


def test_every_client_goes_through_the_proxy(proxy: list[str]) -> None:
    use_every_client()
    assert sorted(proxy) == sorted(f"CONNECT {host}:443 HTTP/1.1" for host in HOSTS)


def test_missing_proxy_looks_like_a_silent_alpaca(monkeypatch: pytest.MonkeyPatch) -> None:
    with socket.create_server(("127.0.0.1", 0)) as server:
        port = server.getsockname()[1]
    monkeypatch.setenv("HTTPS_PROXY", f"http://127.0.0.1:{port}")
    use_every_client()


def test_no_client_ignores_the_environment() -> None:
    for file in (ROOT / "src").rglob("*.py"):
        code = file.read_text(encoding="utf-8")
        assert not re.search(r"\b(trust_env|mounts=|HTTPTransport\()", code), file


#: Usługa kill nie powstaje, gdy ``FAIL`` zawiera jej próbę; to samo z działającymi kontenerami.
DOCKER = """#!/bin/sh
echo "$*" >>"$HOME/calls"
for bad in $FAIL; do case "$*" in *"-T $bad "*) exit 1 ;; esac; done
exit "${CODE:-0}"
"""


@pytest.mark.parametrize(
    ("fail", "code", "expected", "tried"),
    [
        ("", "0", 0, ["run kill"]),
        ("", "3", 3, ["run kill"]),
        ("kill", "0", 0, ["run kill", "exec bot"]),
        ("kill bot", "0", 0, ["run kill", "exec bot", "exec watchdog"]),
        ("kill bot watchdog", "0", 1, ["run kill", "exec bot", "exec watchdog"]),
    ],
)
def test_kill_tries_its_own_container_first(
    tmp_path: Path, fail: str, code: str, expected: int, tried: list[str]
) -> None:
    script = (ROOT / "ops/stocks/server/kill.sh").read_text(encoding="utf-8")
    for name, text in (
        ("docker", DOCKER),
        ("kill.sh", script.replace("cd /opt/aurex-bots", f"cd {tmp_path}")),
    ):
        (tmp_path / name).write_text(text, encoding="utf-8")
        (tmp_path / name).chmod(0o755)
    env = {"PATH": f"{tmp_path}:{os.environ['PATH']}", "HOME": str(tmp_path)}
    result = subprocess.run(  # noqa: S603 - skrypt z repozytorium
        [str(tmp_path / "kill.sh")],
        env=env | {"FAIL": fail, "CODE": code},
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        check=False,
    )
    calls = (tmp_path / "calls").read_text(encoding="utf-8").splitlines()
    found = [re.search(r"compose (run|exec) .*-T (\w+) ", c) for c in calls]
    assert [f"{m[1]} {m[2]}" for m in found if m] == tried
    assert result.returncode == expected
    assert ("żadna próba się nie udała" in result.stdout) == (expected == 1)
    # Link do panelu Alpaki od razu po pierwszej nieudanej próbie, a nie po wszystkich.
    before_second = result.stdout.partition("Wyłącznik, działający kontener bota:")[0]
    assert ("https://app.alpaca.markets/paper/" in before_second) == ("kill" in fail)
