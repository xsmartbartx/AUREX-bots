"""Pośrednik, przez którego bot i strażnik łączą się z internetem (docs/stocks.md, „Serwer").

Przyjmuje tylko ``CONNECT nazwa:443`` dla dokładnie podanych nazw. Nazwę rozwiązuje sam, odrzuca
adresy inne niż publiczne i łączy się z tym adresem, który sprawdził. Treści nie widzi: szyfrowanie
sięga od programu do celu, więc pośrednik nie potrzebuje kluczy. Kontener bez niego nie ma innej
drogi na zewnątrz, a brak pośrednika wygląda dla programów tak samo jak brak odpowiedzi z Alpaki.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import socket
from collections import Counter
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from http import HTTPStatus
from ipaddress import IPv4Address

from aurex_bots.core.enums import Severity
from aurex_bots.platform.logging import configure_logging, get_logger

_log = get_logger("egress")

_PORT = 443
_CHUNK = 65536
_REQUEST = re.compile(rb"CONNECT ([a-z0-9.-]{1,253}):([0-9]{1,5}) HTTP/1\.[01]")

type Streams = tuple[asyncio.StreamReader, asyncio.StreamWriter]


@dataclass(frozen=True, slots=True)
class EgressLimits:
    #: Tyle ma program na całą prośbę o połączenie.
    header_s: float = 10
    header_bytes: int = 8192
    #: Rozwiązanie nazwy i połączenie razem.
    connect_s: float = 10
    #: Cisza w obie strony, po której połączenie jest zamykane.
    idle_s: float = 120
    connections: int = 48
    #: Osobno dla każdego programu, żeby bot nie zajął miejsca strażnikowi.
    per_client: int = 16


class _RefusedError(Exception):
    def __init__(self, status: HTTPStatus, reason: str) -> None:
        super().__init__(reason)
        self.status = status


async def resolve(host: str) -> list[str]:
    loop = asyncio.get_running_loop()
    found = await loop.getaddrinfo(host, _PORT, family=socket.AF_INET, type=socket.SOCK_STREAM)
    return [str(address[0]) for *_, address in found]


async def dial(address: str) -> Streams:
    return await asyncio.open_connection(address, _PORT)


def is_public(address: str) -> bool:
    ip = IPv4Address(address)
    return ip.is_global and not ip.is_multicast


class EgressProxy:
    def __init__(
        self,
        allowed: Sequence[str],
        *,
        limits: EgressLimits | None = None,
        resolve: Callable[[str], Awaitable[Sequence[str]]] = resolve,
        dial: Callable[[str], Awaitable[Streams]] = dial,
    ) -> None:
        self._allowed = frozenset(allowed)
        self._limits = limits or EgressLimits()
        self._resolve = resolve
        self._dial = dial
        self._clients: Counter[str] = Counter()

    async def start(self, host: str, port: int) -> asyncio.Server:
        return await asyncio.start_server(self.serve, host, port, limit=self._limits.header_bytes)

    async def serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        peer = writer.get_extra_info("peername")
        client = str(peer[0]) if peer else "?"
        self._clients[client] += 1
        try:
            await self._handle(client, reader, writer)
        except ConnectionError:
            pass  # jedna ze stron zamknęła połączenie bez pożegnania; tak kończy się wiele zwykłych
        except OSError as exc:  # także TimeoutError po ciszy z obu stron
            _log.event("egress.closed", client=client, reason=type(exc).__name__)
        finally:
            self._clients[client] -= 1
            self._clients += Counter()  # usuwa zera
            writer.close()

    async def _handle(
        self, client: str, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        try:
            if (
                self._clients[client] > self._limits.per_client
                or self._clients.total() > self._limits.connections
            ):
                raise _RefusedError(HTTPStatus.SERVICE_UNAVAILABLE, "za dużo połączeń")
            host = await self._requested_host(reader)
            target_reader, target_writer = await self._connect(host)
        except _RefusedError as exc:
            _log.event("egress.refused", Severity.WARN, client=client, reason=str(exc))
            await self._answer(writer, exc.status)
            return
        try:
            await self._answer(writer, HTTPStatus.OK)
            await self._tunnel((reader, writer), (target_reader, target_writer))
        finally:
            target_writer.close()

    async def _requested_host(self, reader: asyncio.StreamReader) -> str:
        try:
            async with asyncio.timeout(self._limits.header_s):
                header = await reader.readuntil(b"\r\n\r\n")
        except asyncio.LimitOverrunError:
            raise _RefusedError(
                HTTPStatus.REQUEST_HEADER_FIELDS_TOO_LARGE, "za długa prośba"
            ) from None
        except asyncio.IncompleteReadError:
            raise _RefusedError(HTTPStatus.BAD_REQUEST, "urwana prośba") from None
        except TimeoutError:
            raise _RefusedError(HTTPStatus.REQUEST_TIMEOUT, "prośba nie nadeszła") from None
        line = header.split(b"\r\n", 1)[0]
        if not line.startswith(b"CONNECT "):
            raise _RefusedError(HTTPStatus.METHOD_NOT_ALLOWED, "inna metoda niż CONNECT")
        # Do logu trafia tylko nazwa, która pasuje do wzoru, nigdy surowe bajty z prośby.
        if (match := _REQUEST.fullmatch(line)) is None:
            raise _RefusedError(HTTPStatus.BAD_REQUEST, "nieczytelna prośba")
        host, port = match[1].decode(), int(match[2])
        if host not in self._allowed or port != _PORT:
            raise _RefusedError(HTTPStatus.FORBIDDEN, f"{host}:{port} spoza listy")
        return host

    async def _connect(self, host: str) -> Streams:
        try:
            async with asyncio.timeout(self._limits.connect_s):
                addresses = await self._resolve(host)
                # Jeden zły adres wystarczy: publiczna nazwa nie ma powodu wskazywać sieci serwera.
                if not addresses or not all(is_public(a) for a in addresses):
                    raise _RefusedError(HTTPStatus.FORBIDDEN, f"{host}: adres nie jest publiczny")
                for address in addresses[:-1]:
                    try:
                        return await self._dial(address)
                    except OSError:
                        continue
                return await self._dial(addresses[-1])
        except OSError as exc:
            reason = f"{host}: brak połączenia ({type(exc).__name__})"
            raise _RefusedError(HTTPStatus.BAD_GATEWAY, reason) from None

    async def _answer(self, writer: asyncio.StreamWriter, status: HTTPStatus) -> None:
        extra = "" if status is HTTPStatus.OK else "Content-Length: 0\r\nConnection: close\r\n"
        writer.write(f"HTTP/1.1 {status.value} {status.phrase}\r\n{extra}\r\n".encode())
        async with asyncio.timeout(self._limits.header_s):
            await writer.drain()

    async def _tunnel(self, client: Streams, target: Streams) -> None:
        """Przekazuje bajty w obie strony, aż jedna skończy albo obie zamilkną."""
        loop = asyncio.get_running_loop()
        async with asyncio.timeout(self._limits.idle_s) as limit:

            async def copy(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
                while data := await reader.read(_CHUNK):
                    limit.reschedule(loop.time() + self._limits.idle_s)
                    writer.write(data)
                    await writer.drain()

            ways = [
                asyncio.create_task(copy(client[0], target[1])),
                asyncio.create_task(copy(target[0], client[1])),
            ]
            try:
                done, _ = await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                for way in done:
                    way.result()
            finally:
                for way in ways:
                    way.cancel()
                await asyncio.gather(*ways, return_exceptions=True)


async def _run(host: str, port: int, allowed: Sequence[str]) -> None:
    server = await EgressProxy(allowed).start(host, port)
    _log.event("egress.started", allowed=sorted(allowed))
    async with server:
        await server.serve_forever()


def main(argv: Sequence[str] | None = None) -> None:
    parser = argparse.ArgumentParser(prog="python -m aurex_bots.platform.egress")
    parser.add_argument("--host", required=True, help="nazwa albo adres, na którym słucha")
    parser.add_argument("--port", type=int, default=8080)
    parser.add_argument("--allow", action="append", required=True, metavar="NAZWA")
    args = parser.parse_args(argv)
    configure_logging()
    asyncio.run(_run(args.host, args.port, args.allow))


if __name__ == "__main__":
    main()


__all__ = ["EgressLimits", "EgressProxy", "is_public", "main"]
