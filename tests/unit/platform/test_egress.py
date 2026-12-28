"""Pośrednik na prawdziwych gniazdach tego komputera; podstawione są tylko nazwy i cel."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Sequence

import pytest

from aurex_bots.platform.egress import EgressLimits, EgressProxy, Streams, is_public

HOST = "paper-api.alpaca.markets"
PUBLIC = "8.8.8.8"
FAST = EgressLimits(header_s=0.2, connect_s=0.2, idle_s=0.3)


class Net:
    """Sieć za pośrednikiem: jedna nazwa, a każdy adres prowadzi do serwera, który odsyła bajty."""

    def __init__(self, *addresses: str, unreachable: tuple[str, ...] = ()) -> None:
        self.addresses = addresses or (PUBLIC,)
        self.unreachable = unreachable
        self.asked: list[str] = []
        self.dialed: list[str] = []
        self.port = 0

    async def resolve(self, host: str) -> Sequence[str]:
        self.asked.append(host)
        return self.addresses

    async def dial(self, address: str) -> Streams:
        self.dialed.append(address)
        if address in self.unreachable:
            raise ConnectionRefusedError
        return await asyncio.open_connection("127.0.0.1", self.port)


async def echo(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    while data := await reader.read(1000):
        writer.write(data)
        await writer.drain()
    writer.close()


def through(
    net: Net, talk: Callable[[int], Awaitable[None]], limits: EgressLimits | None = None
) -> None:
    async def run() -> None:
        target = await asyncio.start_server(echo, "127.0.0.1", 0)
        net.port = target.sockets[0].getsockname()[1]
        proxy = EgressProxy([HOST], limits=limits, resolve=net.resolve, dial=net.dial)
        server = await proxy.start("127.0.0.1", 0)
        async with asyncio.timeout(10):
            await talk(server.sockets[0].getsockname()[1])
        server.close()
        target.close()

    asyncio.run(run())


async def ask(port: int, request: bytes) -> tuple[bytes, Streams]:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(request)
    return (await reader.readline()).strip(), (reader, writer)


def connect(target: str) -> bytes:
    return f"CONNECT {target} HTTP/1.1\r\nHost: {target}\r\n\r\n".encode()


def test_allowed_name_gets_a_tunnel_to_the_checked_address() -> None:
    net = Net(PUBLIC)

    async def talk(port: int) -> None:
        status, (reader, writer) = await ask(port, connect(f"{HOST}:443"))
        assert status == b"HTTP/1.1 200 OK"
        assert await reader.readline() == b"\r\n"
        writer.write(b"\x16\x03" * 50_000)
        assert await reader.readexactly(100_000) == b"\x16\x03" * 50_000
        writer.close()

    through(net, talk)
    assert (net.asked, net.dialed) == ([HOST], [PUBLIC])


@pytest.mark.parametrize(
    ("request_", "status"),
    [
        (connect("api.alpaca.markets:443"), 403),
        (connect(f"{HOST}:80"), 403),
        (connect(f"{HOST}:22"), 403),
        (connect(f"{HOST}.:443"), 403),
        (connect(f"x.{HOST}:443"), 403),
        (connect("169.254.169.254:443"), 403),
        (connect("8.8.8.8:443"), 403),
        (connect(HOST.upper() + ":443"), 400),
        (connect(HOST), 400),
        (connect("[::1]:443"), 400),
        (f"CONNECT {HOST}:443 HTTP/1.1 x\r\n\r\n".encode(), 400),
        (f"GET http://{HOST}/ HTTP/1.1\r\n\r\n".encode(), 405),
        (b"\x16\x03\x01\r\n\r\n", 405),
        (connect(f"{HOST}:443")[:-2] + b"X: " + b"a" * 20_000 + b"\r\n\r\n", 431),
        (b"CONNECT", 408),
    ],
)
def test_everything_else_is_refused_before_any_connection(request_: bytes, status: int) -> None:
    net = Net()

    async def talk(port: int) -> None:
        answer, (reader, _writer) = await ask(port, request_)
        assert answer.split()[1] == str(status).encode()
        with pytest.raises(asyncio.IncompleteReadError):  # pośrednik zamyka połączenie
            await reader.readexactly(1000)

    through(net, talk, FAST)
    assert (net.asked, net.dialed) == ([], [])


@pytest.mark.parametrize(
    "address",
    [
        *("10.0.0.5", "127.0.0.1", "169.254.169.254", "169.254.0.2", "172.17.0.1", "192.168.1.1"),
        *("100.64.0.1", "0.0.0.0", "224.0.0.1", "240.0.0.1", "255.255.255.255"),  # noqa: S104
    ],
)
def test_name_pointing_inside_is_refused(address: str) -> None:
    assert not is_public(address)
    for addresses in ((address,), (PUBLIC, address)):
        net = Net(*addresses)

        async def talk(port: int) -> None:
            status, _ = await ask(port, connect(f"{HOST}:443"))
            assert status == b"HTTP/1.1 403 Forbidden"

        through(net, talk)
        assert net.dialed == []


def test_next_address_is_tried_and_failure_is_reported() -> None:
    async def answered(port: int, expected: bytes) -> None:
        status, _ = await ask(port, connect(f"{HOST}:443"))
        assert status == expected

    net = Net("1.1.1.1", PUBLIC, unreachable=("1.1.1.1",))
    through(net, lambda port: answered(port, b"HTTP/1.1 200 OK"))
    assert net.dialed == ["1.1.1.1", PUBLIC]
    net = Net(unreachable=(PUBLIC,))
    through(net, lambda port: answered(port, b"HTTP/1.1 502 Bad Gateway"))


def test_silent_tunnel_is_closed_and_a_one_way_download_is_not() -> None:
    async def talk(port: int) -> None:
        _, (reader, writer) = await ask(port, connect(f"{HOST}:443"))
        await reader.readline()
        for _ in range(4):  # razem dłużej niż idle_s, ale bez takiej przerwy
            writer.write(b"x")
            assert await reader.readexactly(1) == b"x"
            await asyncio.sleep(0.15)
        assert await reader.read() == b""

    through(Net(), talk, FAST)


def test_one_program_cannot_take_every_connection() -> None:
    async def talk(port: int) -> None:
        opened = [await ask(port, connect(f"{HOST}:443")) for _ in range(3)]
        assert [status.split()[1] for status, _ in opened] == [b"200", b"200", b"503"]
        opened[0][1][1].close()
        await asyncio.sleep(0.05)
        status, _ = await ask(port, connect(f"{HOST}:443"))
        assert status.split()[1] == b"200"

    through(Net(), talk, EgressLimits(per_client=2))
