"""Zapis sekretów: albo wszystkie nowe, albo wszystkie stare."""

from __future__ import annotations

import errno
import os
import stat
from pathlib import Path

import pytest
from pydantic import SecretStr

from aurex_bots.core import ConfigurationError
from aurex_bots.platform.secrets import read_secret, write_secrets


def saved(directory: Path) -> dict[str, str]:
    return {p.name: p.read_text(encoding="utf-8") for p in directory.iterdir()}


def test_secrets_are_replaced_and_private(tmp_path: Path) -> None:
    directory = tmp_path / "nowy"
    write_secrets({directory / "a": SecretStr("1"), directory / "b": SecretStr("2")})
    (directory / "a").chmod(0o644)
    write_secrets({directory / "a": SecretStr("3")})

    assert saved(directory) == {"a": "3", "b": "2"}
    assert stat.S_IMODE(directory.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in directory.iterdir())


@pytest.mark.parametrize("fails_on", [1, 2])
def test_full_disk_keeps_every_old_value(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fails_on: int
) -> None:
    write_secrets({tmp_path / "a": SecretStr("stary-a"), tmp_path / "b": SecretStr("stary-b")})
    calls = []

    def full(_descriptor: int) -> None:
        calls.append(1)
        if len(calls) == fails_on:
            raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(os, "fsync", full)
    with pytest.raises(OSError, match="No space left"):
        write_secrets({tmp_path / "a": SecretStr("nowy-a"), tmp_path / "b": SecretStr("nowy-b")})

    assert saved(tmp_path) == {"a": "stary-a", "b": "stary-b"}


def test_unreadable_secret_is_a_configuration_error(tmp_path: Path) -> None:
    broken = tmp_path / "token"
    broken.write_bytes(b"tajne\xff")
    broken.chmod(0o600)
    with pytest.raises(
        ConfigurationError, match=r"nie da się odczytać \(UnicodeDecodeError\)"
    ) as e:
        read_secret(tmp_path, "token")
    assert "tajne" not in str(e.value)
    broken.chmod(0o000)
    if os.geteuid() != 0:
        with pytest.raises(ConfigurationError, match="PermissionError"):
            read_secret(tmp_path, "token")
