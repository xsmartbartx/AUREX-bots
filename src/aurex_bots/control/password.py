"""Hasło właściciela: skrót do logowania i para kluczy do podpisywania próśb.

Z hasła powstają dwie wartości, każda z własną solą: skrót, którym konsola sprawdza hasło, i klucz
prywatny, który istnieje tylko w pamięci przez czas podpisywania. Konsola dostaje skrót i sól
klucza, a bot i strażnik sam klucz publiczny, w pliku, do którego konsola nie ma zapisu.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from pathlib import Path

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import Field, SecretStr, ValidationError

from aurex_bots.control.request import ControlRequest, is_signed_by
from aurex_bots.core import ConfigurationError
from aurex_bots.core.models import DomainModel
from aurex_bots.platform.secrets import read_secret, write_secrets

LOGIN_FILE = "console-login"
KEY_FILE = "control-key.pub"
MIN_LENGTH = 14
#: Dłuższe hasło nic nie daje, a pozwalałoby zająć serwer liczeniem skrótu.
MAX_LENGTH = 256
_BYTES = 32


class PasswordFile(DomainModel):
    """Zawartość pliku logowania. Hasła ani klucza prywatnego z niego nie widać."""

    actor: str = Field(min_length=1, max_length=64)
    login_salt: str = Field(pattern=r"^[0-9a-f]{64}$")
    login_hash: str = Field(pattern=r"^[0-9a-f]{64}$")
    key_salt: str = Field(pattern=r"^[0-9a-f]{64}$")
    #: 32 MB pamięci i trzy przebiegi, zgodnie z zaleceniami OWASP dla scrypt.
    n: int = Field(default=2**15, ge=2**14, le=2**20)
    r: int = Field(default=8, ge=8, le=32)
    p: int = Field(default=3, ge=1, le=16)

    def matches(self, password: str) -> bool:
        if len(password) > MAX_LENGTH:
            return False
        found = _derive(password, self.login_salt, self.n, self.r, self.p)
        return hmac.compare_digest(found, bytes.fromhex(self.login_hash))

    def unlock(self, password: str) -> Ed25519PrivateKey | None:
        """Klucz do podpisu, gdy hasło jest dobre; ``None``, gdy złe."""
        if not self.matches(password):
            return None
        return _signing_key(password, self.key_salt, self.n, self.r, self.p)

    @property
    def fingerprint(self) -> str:
        """Zmienia się razem z hasłem: po zmianie hasła stare sesje przestają działać."""
        return hashlib.sha256(self.login_hash.encode()).hexdigest()


def _derive(password: str, salt: str, n: int, r: int, p: int) -> bytes:
    return hashlib.scrypt(
        password.encode(),
        salt=bytes.fromhex(salt),
        n=n,
        r=r,
        p=p,
        maxmem=256 * n * r,
        dklen=_BYTES,
    )


def _signing_key(password: str, salt: str, n: int, r: int, p: int) -> Ed25519PrivateKey:
    return Ed25519PrivateKey.from_private_bytes(_derive(password, salt, n, r, p))


def set_password(console: Path, control: Path, password: str, *, actor: str) -> None:
    """Zapisuje skrót w ``console``, a klucz publiczny w ``control``."""
    if not MIN_LENGTH <= len(password) <= MAX_LENGTH:
        msg = f"Hasło musi mieć od {MIN_LENGTH} do {MAX_LENGTH} znaków"
        raise ConfigurationError(msg)
    login_salt, key_salt = secrets.token_hex(_BYTES), secrets.token_hex(_BYTES)
    fields = PasswordFile.model_fields
    cost = [int(fields[name].default) for name in ("n", "r", "p")]
    saved = PasswordFile(
        actor=actor,
        login_salt=login_salt,
        login_hash=_derive(password, login_salt, *cost).hex(),
        key_salt=key_salt,
    )
    public = _signing_key(password, key_salt, *cost).public_key().public_bytes_raw()
    # Najpierw klucz: gdyby program przerwano między plikami, stare hasło przestaje podpisywać, a
    # nowe jeszcze nie wpuszcza. Odwrotnie konsola wysyłałaby prośby, których nikt nie przyjmie.
    write_secrets(
        {
            control / KEY_FILE: SecretStr(public.hex()),
            console / LOGIN_FILE: SecretStr(saved.model_dump_json()),
        }
    )


def read_password_file(directory: Path) -> PasswordFile | None:
    value = read_secret(directory, LOGIN_FILE)
    if value is None:
        return None
    try:
        return PasswordFile.model_validate_json(value.get_secret_value())
    except ValidationError:
        msg = f"Plik {directory / LOGIN_FILE} jest uszkodzony. Ustaw hasło jeszcze raz."
        raise ConfigurationError(msg) from None


class Verifier:
    """Sprawdza podpis prośby po stronie, która ją wykonuje."""

    def __init__(self, directory: Path) -> None:
        self._directory = directory

    def accepts(self, request: ControlRequest) -> bool:
        """Klucz czyta za każdym razem, więc zmiana hasła działa bez restartu bota."""
        try:
            saved = read_secret(self._directory, KEY_FILE)
            if saved is None:
                return False
            key = Ed25519PublicKey.from_public_bytes(bytes.fromhex(saved.get_secret_value()))
        except (ConfigurationError, OSError, ValueError):
            return False
        return is_signed_by(request, key)


__all__ = [
    "KEY_FILE",
    "LOGIN_FILE",
    "MAX_LENGTH",
    "MIN_LENGTH",
    "PasswordFile",
    "Verifier",
    "read_password_file",
    "set_password",
]
