"""Bot na akcje na atrapie Alpaki: sesja po sesji, z awariami, splitami i restartami."""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from pathlib import Path
from typing import ClassVar
from zoneinfo import ZoneInfo

import httpx
import numpy as np
import pytest

from aurex_bots.core import ConfigurationError, FixedClock, KillSwitchLevel, Lifecycle
from aurex_bots.core.enums import Initiator
from aurex_bots.integration.alpaca import DATA_URL, AlpacaHttp, AlpacaTradingClient
from aurex_bots.ledger import EventKind
from aurex_bots.processing.stock_panel import BoolArray, StockPanel
from aurex_bots.stocks import CHANNEL_FILE, StockBot, StockBotPlan, StockData
from aurex_bots.strategies.stocks import StockDecision, StockEntry, StockHoldings
from aurex_bots.watchdog import Command, SqliteChannel
from tests import factories as f
from tests.unit.stock_panels import FIRST, panel
from tests.unit.stocks.fake_alpaca import FakeAlpaca, FakeTime

NEW_YORK = ZoneInfo("America/New_York")
#: Poniedziałek; wcześniej jest dziesięć sesji historii.
MONDAY = date(2024, 1, 15)
TUESDAY, WEDNESDAY = MONDAY + timedelta(days=1), MONDAY + timedelta(days=2)
SYMBOLS = ("AAA", "BBB", "BRK.B")
LIMITS = {
    "bot_daily_loss_pct": 5,
    "account_daily_loss_pct": 6,
    "bot_max_drawdown_pct": 20,
    "account_max_drawdown_pct": 25,
    "max_effective_leverage": 1,
    "max_instrument_exposure_pct": 10,
    "price_band_pct": 2,
    "max_data_age_seconds": 5,
    "reconciliation_tolerance_seconds": 60,
}


class Script:
    """Decyzje według dnia handlu: ``+AAA 0.1`` kupno ze stopem 10% niżej, ``-AAA`` sprzedaż."""

    name: ClassVar[str] = "script"
    version: ClassVar[str] = "0.1.0"
    warmup = 1

    def __init__(self, steps: Mapping[date, Sequence[str]]) -> None:
        self.steps = steps
        self.day = MONDAY
        self.symbols: tuple[str, ...] = ()
        self.seen: list[StockHoldings] = []

    def prepare(self, prices: StockPanel, eligible: BoolArray) -> Script:
        self.symbols = prices.symbols
        return self

    def decide(self, row: int, holdings: StockHoldings) -> StockDecision:
        self.seen.append(holdings)
        exits, entries = {}, []
        for step in self.steps.get(self.day, ()):
            symbol, _, stop = step[1:].partition(" ")
            column = self.symbols.index(symbol)
            if step.startswith("+") and column not in holdings.held:
                entries.append(StockEntry(column, float(stop), "scenariusz"))
            elif step.startswith("-") and column in holdings.held:
                exits[column] = "scenariusz"
        return StockDecision(exits, tuple(entries))


class Rig:
    def __init__(self, directory: Path, steps: Mapping[date, Sequence[str]]) -> None:
        self.directory = directory
        self.alpaca = FakeAlpaca()
        self.clock = FixedClock(datetime(2024, 1, 15, 13, 0, tzinfo=UTC))
        self.strategy = Script(steps)
        self.missing_sessions = 0
        self.loads: list[tuple[date, frozenset[str]]] = []
        for symbol in SYMBOLS:
            self.alpaca.quote(symbol, "100")
        self._move(MONDAY, "08:00")
        self.bot = self.start()

    def start(self, **bot: object) -> StockBot:
        config = {
            "bot_id": "stocks-test",
            "strategy": "script",
            "venue": "ALPACA",
            "account": "paper",
            "instruments": ["SPY"],
            "lifecycle": Lifecycle.PAPER,
            "risk": {
                "risk_per_trade_pct": "0.5",
                "daily_loss_limit_pct": 5,
                "max_drawdown_pct": 20,
                "max_effective_leverage": 1,
                "max_orders_per_minute": 10,
            },
        }
        plan = StockBotPlan(
            bot=f.bot(**{**config, **bot}),
            policy=f.policy(**LIMITS),
            strategy=self.strategy,
            entry_limit_pct=Decimal(1),
            fee_rate=Decimal("0.00003"),
        )
        return StockBot(
            plan,
            trading=self.alpaca.trading(FakeTime()),
            data=self.alpaca.data(FakeTime()),
            load=self._load,
            clock=self.clock,
            directory=self.directory,
            sleep=lambda _s: None,
        )

    def restart(self) -> None:
        self.bot.close()
        self.bot = self.start()

    def _load(self, day: date, held: Collection[str]) -> StockData:
        self.loads.append((day, frozenset(held)))
        self.strategy.day = day
        days = (FIRST + timedelta(days=i) for i in range((day - FIRST).days))
        count = sum(d.weekday() < 5 for d in days) - self.missing_sessions
        prices = panel({s: [100.0] * count for s in SYMBOLS})
        return StockData(prices, ~np.isnan(prices.close))

    def _move(self, day: date, at: str) -> None:
        now = datetime.combine(day, time.fromisoformat(at), tzinfo=NEW_YORK).astimezone(UTC)
        if now.astimezone(NEW_YORK).date() > self.alpaca.now.astimezone(NEW_YORK).date():
            self.alpaca.expire_day_orders()
        self.clock.set(now)
        self.alpaca.now = now
        self.alpaca.is_open = day.weekday() < 5 and "09:30" <= at < "16:00"

    def at(self, day: date, *times: str) -> None:
        for moment in times:
            self._move(day, moment)
            self.alpaca.match()
            self.bot.tick()

    def stops(self, symbol: str = "AAA") -> list[tuple[Decimal, Decimal]]:
        """Działające stop-lossy: liczba akcji i cena."""
        return [
            (Decimal(o["qty"]), Decimal(o["stop_price"]))
            for o in self.alpaca.live(symbol)
            if o["type"] == "stop" and o["status"] != "held"
        ]

    def sent(self, side: str) -> list[str]:
        return [o["symbol"] for o in self.alpaca.orders if o["side"] == side]

    def alerts(self) -> list[str]:
        return [e.body["message"] for e in self.bot.ledger.events(EventKind.ALERT)]


@pytest.fixture
def make(tmp_path: Path):
    rigs: list[Rig] = []

    def build(steps: Mapping[date, Sequence[str]] | None = None) -> Rig:
        rigs.append(Rig(tmp_path / "bot", steps or {MONDAY: ["+AAA 0.1"]}))
        return rigs[-1]

    yield build
    for rig in rigs:
        rig.bot.close()


# --- zwykły dzień ---------------------------------------------------------------------------


def test_buys_once_after_the_open_with_a_stop_that_does_not_expire(make) -> None:
    rig = make()
    rig.at(MONDAY, "08:50", "09:31")
    assert rig.alpaca.orders == []  # spready po otwarciu są szerokie
    rig.at(MONDAY, "09:35", "09:36", "09:37", "15:00")

    entry = rig.alpaca.orders[0]
    assert (entry["order_class"], entry["time_in_force"], entry["type"]) == ("oto", "gtc", "limit")
    # 0,5% z 100 000 to 500; do stopu 90 z ceny granicznej 101,01 jest 11,01 i opłaty.
    assert rig.alpaca.positions == {"AAA": Decimal(45)}
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]
    assert rig.sent("buy") == ["AAA"]
    assert rig.bot.journal.has_session(MONDAY)
    assert rig.bot.account.mismatches == ()
    assert rig.bot.ledger.verify() > 0


def test_symbol_with_a_share_class_goes_through(make) -> None:
    rig = make({MONDAY: ["+BRK.B 0.1"]})
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    assert rig.alpaca.positions == {"BRK.B": Decimal(45)}
    assert rig.bot.account.mismatches == ()


def test_exit_releases_the_stop_and_sells_everything(make) -> None:
    rig = make({MONDAY: ["+AAA 0.1"], TUESDAY: ["-AAA"]})
    rig.at(MONDAY, "09:35", "09:36", "16:30")
    rig.at(TUESDAY, "09:35", "09:36", "09:37")
    assert rig.alpaca.positions == {}
    assert rig.alpaca.live() == []
    assert rig.bot.journal.has_session(TUESDAY)
    # Wejście w poniedziałek po otwarciu, więc do wtorku minęło jedno zamknięcie.
    assert rig.strategy.seen[-2].held == {0: 1}
    assert rig.strategy.seen[-1] == StockHoldings()


def test_orders_above_the_minute_limit_wait_for_the_next_one(make) -> None:
    rig = make({MONDAY: ["+AAA 0.1", "+BBB 0.1", "+BRK.B 0.1"]})
    rig.bot.close()
    rig.bot = rig.start(
        risk={
            "risk_per_trade_pct": "0.5",
            "daily_loss_limit_pct": 5,
            "max_drawdown_pct": 20,
            "max_effective_leverage": 1,
            "max_orders_per_minute": 2,
        }
    )
    rig.at(MONDAY, "09:35")
    assert sorted(rig.alpaca.positions) == ["AAA", "BBB"]
    rig.at(MONDAY, "09:36")
    assert sorted(rig.alpaca.positions) == ["AAA", "BBB", "BRK.B"]


def test_late_start_only_sells(make) -> None:
    rig = make({MONDAY: ["+AAA 0.1"], TUESDAY: ["-AAA", "+BBB 0.1"]})
    rig.at(MONDAY, "09:35", "09:36")
    rig.at(TUESDAY, "12:00", "12:01", "12:10")
    assert rig.alpaca.positions == {}
    assert rig.sent("buy") == ["AAA"]


def test_stale_data_stop_the_decision_and_are_fetched_again(make) -> None:
    rig = make()
    rig.missing_sessions = 1
    rig.at(MONDAY, "09:35", "09:36")
    assert rig.alpaca.orders == []
    assert "ostatnia sesja była 2024-01-12" in rig.alerts()[0]
    rig.missing_sessions = 0
    rig.at(MONDAY, "09:41")
    assert rig.alpaca.positions == {"AAA": Decimal(45)}


def test_wide_spread_waits_and_then_gives_up(make) -> None:
    rig = make()
    rig.alpaca.quotes["AAA"] = (Decimal(90), Decimal(110))
    rig.at(MONDAY, "09:35", "09:40", "10:00")
    assert rig.alpaca.orders == []
    assert not rig.bot.journal.has_session(MONDAY)
    rig.at(MONDAY, "10:06")
    assert rig.bot.journal.has_session(MONDAY)


# --- częściowe wykonania i brakujące stopy ----------------------------------------------------


def test_partly_filled_entry_gets_its_own_stop(make) -> None:
    rig = make()
    rig.alpaca.partial = Decimal(10)
    rig.at(MONDAY, "09:35")
    assert rig.alpaca.positions == {"AAA": Decimal(10)}
    assert rig.stops() == []  # stop z OTO czeka na pełne wykonanie
    rig.at(MONDAY, "09:36")
    assert rig.stops() == [(Decimal(10), Decimal("90.00"))]
    rig.at(MONDAY, "09:37", "09:38")
    assert rig.sent("buy") == ["AAA"]
    assert rig.bot.account.mismatches == ()


def test_unfilled_entry_is_cancelled_and_not_repeated_that_day(make) -> None:
    rig = make()
    rig.alpaca.fills = False
    rig.at(MONDAY, "09:35", "09:40")
    assert len(rig.alpaca.live("AAA")) == 2  # wejście i czekający stop
    rig.at(MONDAY, "09:45", "09:46", "09:50")
    assert rig.alpaca.live() == []
    assert rig.sent("buy") == ["AAA"]
    assert rig.bot.journal.has_session(MONDAY)


def test_missing_stop_is_put_back_also_at_night(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig.at(MONDAY, "18:00")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]


def test_price_below_a_missing_stop_sells_at_market(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig.alpaca.is_open = False
    rig.alpaca.quote("AAA", "85")
    rig.at(MONDAY, "18:00")
    assert rig.stops() == []
    rig.at(TUESDAY, "09:31")
    assert rig.alpaca.positions == {}
    rig.at(TUESDAY, "09:35")
    assert rig.strategy.seen[-1].stopped == {0: 0}


def test_unfilled_exit_is_repeated_and_the_stop_returns_before_the_close(make) -> None:
    rig = make({MONDAY: ["+AAA 0.1"], TUESDAY: ["-AAA"]})
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca.fills = False
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.stops() == []
    first = len(rig.sent("sell"))
    rig.at(TUESDAY, "09:37", "09:38")
    assert len(rig.sent("sell")) > first
    rig.at(TUESDAY, "15:50", "15:51", "15:56", "15:57")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]
    assert "nie sprzedano: AAA" in rig.alerts()[-1]


def test_refused_stop_is_repeated_after_a_pause(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig.alpaca.fail_next("POST", "/orders", lambda: httpx.Response(403, json={"message": "nie"}))
    rig.at(MONDAY, "11:00", "11:01")
    assert rig.stops() == []
    rig.at(MONDAY, "11:02")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]


def test_stop_of_unknown_fate_is_not_doubled(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig.alpaca.fail_next("POST", "/orders")
    rig.at(MONDAY, "11:00:00", "11:00:30")
    assert rig.stops() == []
    rig.at(MONDAY, "11:01:30")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]


# --- splity ----------------------------------------------------------------------------------


@pytest.mark.parametrize("restarted", [False, True])
def test_stop_leaves_before_a_split_and_returns_at_the_new_price(make, restarted: bool) -> None:
    rig = make()
    rig.alpaca.splits = [("AAA", TUESDAY, 4)]
    rig.at(MONDAY, "09:35", "09:36", "15:49")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]
    rig.at(MONDAY, "15:51", "17:00")
    assert rig.stops() == []
    rig.alpaca.split("AAA", 4)
    if restarted:
        rig.restart()
    rig.at(TUESDAY, "08:00", "09:00")
    assert rig.stops() == []
    rig.at(TUESDAY, "09:30")
    assert rig.stops() == [(Decimal(180), Decimal("22.50"))]
    assert rig.alpaca.positions == {"AAA": Decimal(180)}
    assert rig.bot.account.mismatches == ()


def test_split_booked_after_the_open_is_covered_in_two_steps(make) -> None:
    rig = make()
    rig.alpaca.splits = [("AAA", TUESDAY, 4)]
    rig.at(MONDAY, "09:35", "09:36", "15:55")
    rig.alpaca.quotes["AAA"] = (Decimal("24.99"), Decimal("25.01"))
    rig.at(TUESDAY, "09:30")
    assert rig.stops() == [(Decimal(45), Decimal("22.50"))]
    rig.alpaca.positions["AAA"] = Decimal(180)
    rig.at(TUESDAY, "09:31")
    assert sum(q for q, _ in rig.stops()) == Decimal(180)
    assert {p for _, p in rig.stops()} == {Decimal("22.50")}
    assert rig.bot.account.mismatches == ()


def test_old_stop_is_replaced_after_a_reverse_split_missed_by_the_bot(make) -> None:
    rig = make()
    rig.alpaca.splits = [("AAA", TUESDAY, 0.1)]
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca.split("AAA", 0.1)
    rig.at(TUESDAY, "10:30", "10:31")
    # Z 45 akcji zostaje 4,5: połówkę bot sprzedaje, bo stop na ułamek wygasłby po sesji.
    assert rig.alpaca.positions == {"AAA": Decimal(4)}
    assert rig.stops() == [(Decimal(4), Decimal("900.00"))]
    assert rig.bot.account.mismatches == ()


def test_old_stop_is_replaced_after_a_small_stock_dividend(make) -> None:
    rig = make()
    rig.alpaca.splits = [("AAA", TUESDAY, 1.05)]
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca.split("AAA", 1.05)
    rig.at(TUESDAY, "10:30")
    assert rig.stops() == [(Decimal(47), Decimal("85.71"))]
    assert rig.alpaca.positions == {"AAA": Decimal(47)}


def test_unknown_split_does_not_sell_the_position(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig.alpaca.split("AAA", 4)
    rig.at(TUESDAY, "09:31")
    assert rig.alpaca.positions == {"AAA": Decimal(180)}
    assert "na koncie 180, według bota 45" in rig.bot.account.mismatches[0]


def test_without_the_list_of_splits_the_bot_touches_nothing(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    for _ in range(2):
        rig.alpaca.fail_next("GET", "/v1/corporate-actions")
    before = len(rig.alpaca.orders)
    with pytest.raises(Exception, match="zdarzenia spółek"):
        rig.at(TUESDAY, "09:31")
    assert len(rig.alpaca.orders) == before
    rig.at(TUESDAY, "09:32")
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]


# --- awarie i restarty -------------------------------------------------------------------------


def test_restart_in_the_same_session_does_not_trade_again(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    count = len(rig.alpaca.orders)
    rig.restart()
    rig.at(MONDAY, "09:40", "09:41")
    assert len(rig.alpaca.orders) == count
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]


def test_order_accepted_before_a_crash_is_recognised(make, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = make()
    submit = rig.alpaca._submit

    def die_after_sending(body: dict[str, object]) -> httpx.Response:
        submit(body)
        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(rig.alpaca, "_submit", die_after_sending)
        with pytest.raises(KeyboardInterrupt):
            rig.at(MONDAY, "09:35")
    assert rig.alpaca.positions == {"AAA": Decimal(45)}
    rig.restart()
    rig.at(MONDAY, "09:36", "09:37", "09:38")
    assert rig.sent("buy") == ["AAA"]
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]
    assert rig.bot.account.mismatches == ()


def test_order_that_never_arrived_is_written_off(make) -> None:
    rig = make()
    rig.alpaca.fail_next("POST", "/orders")
    rig.at(MONDAY, "09:35", "09:37", "09:38")
    assert rig.alpaca.orders == []
    assert rig.bot.journal.has_session(MONDAY)
    reasons = [e.body["reason"] for e in rig.bot.ledger.events(EventKind.ORDER)]
    assert "zlecenie nie dotarło do Alpaki" in reasons


def test_stop_filled_while_the_bot_was_down_is_remembered(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    rig.bot.close()
    rig.alpaca.quote("AAA", "89")
    assert rig.alpaca.positions == {}
    rig._move(TUESDAY, "08:50")
    rig.bot = rig.start()
    rig.at(TUESDAY, "08:50", "09:35")
    assert rig.bot.account.mismatches == ()
    # Stop z poniedziałku: od tego czasu zamknęła się jedna sesja.
    assert rig.strategy.seen[-1].stopped == {0: 1}
    fills = [e.body["purpose"] for e in rig.bot.ledger.events(EventKind.FILL)]
    assert fills == ["entry", "stop"]


def test_only_one_process_can_run_the_bot(make) -> None:
    rig = make()
    with pytest.raises(ConfigurationError, match="już działa"):
        rig.start()


# --- blokady i cudze zmiany na koncie ------------------------------------------------------------


def order_flatten(rig: Rig) -> None:
    """To, co ``stocks kill`` wysyła działającemu botowi."""
    with SqliteChannel(rig.directory / CHANNEL_FILE) as channel:
        channel.send_command(
            Command(
                command_id="halt-1",
                bot_id="stocks-test",
                level=KillSwitchLevel.FLATTEN,
                trigger="test",
                initiator=Initiator.USER_CONSOLE,
                issued_at=rig.clock.now(),
            )
        )


def test_kill_at_night_is_not_undone_by_a_new_stop(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36", "16:30")
    order_flatten(rig)
    rig.alpaca._cancel_all()
    rig.at(MONDAY, "18:00", "18:01")
    assert rig.alpaca.live() == []
    rig.at(TUESDAY, "09:31")
    assert rig.alpaca.positions == {}


def test_kill_command_closes_positions_and_leaves_no_stops(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    order_flatten(rig)
    rig.alpaca.fills = False
    for moment in ("11:00", "11:01", "11:02", "11:03"):
        rig.at(MONDAY, moment)
        assert rig.stops() == []  # stop zająłby akcje, które mają zostać sprzedane
    rig.alpaca.fills = True
    rig.at(MONDAY, "11:04", "11:05")
    assert rig.alpaca.positions == {}
    assert rig.alpaca.live() == []
    rig.strategy.steps = {TUESDAY: ["+BBB 0.1"]}
    rig.restart()
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.alpaca.positions == {}


def test_foreign_position_blocks_buying(make) -> None:
    rig = make({TUESDAY: ["+AAA 0.1"]})
    rig.at(MONDAY, "09:35")
    rig.alpaca.hold("TSLA", "3")
    rig.at(MONDAY, "15:00", "15:02")
    assert "TSLA: na koncie 3, według bota 0" in rig.bot.account.mismatches
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.sent("buy") == []
    assert rig.alpaca.positions == {"TSLA": Decimal(3)}


def test_sale_made_by_the_owner_is_added_to_the_record(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    rig.alpaca._cancel(rig.alpaca.orders[1])
    rig._move(MONDAY, "11:00")
    rig.alpaca.add_order("AAA", "sell", "45")
    rig.alpaca.match()
    rig.at(MONDAY, "11:01", "11:03")
    assert rig.bot.account.mismatches == ()
    assert rig.alpaca.live() == []
    fills = [e.body["purpose"] for e in rig.bot.ledger.events(EventKind.FILL)]
    assert fills == ["entry", "unknown"]


def test_daily_loss_stops_buying_until_the_next_day(make) -> None:
    rig = make({TUESDAY: ["+AAA 0.1"], WEDNESDAY: ["+BBB 0.1"]})
    rig.at(MONDAY, "20:00")
    rig.alpaca.cash = Decimal(94_500)
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.sent("buy") == []
    rig.at(TUESDAY, "20:00")
    rig.at(WEDNESDAY, "09:35", "09:36")
    assert rig.sent("buy") == ["BBB"]


# --- odmowy ----------------------------------------------------------------------------------


def test_real_money_address_is_refused() -> None:
    with pytest.raises(ConfigurationError, match="tylko na koncie paper"):
        AlpacaHttp(base_url="https://api.alpaca.markets")
    with pytest.raises(ConfigurationError, match="tylko na konto paper"):
        AlpacaTradingClient(AlpacaHttp(base_url=DATA_URL))


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ({"lifecycle": Lifecycle.DRAFT}, "a nie paper"),
        ({"lifecycle": Lifecycle.LIVE}, "a nie paper"),
        ({"venue": "KRAKEN"}, "a nie ALPACA"),
        ({"strategy": "stock_momentum"}, "uruchomiono script"),
    ],
)
def test_wrong_configuration_never_reaches_the_account(make, change, reason: str) -> None:
    rig = make()
    rig.bot.close()
    seen = len(rig.alpaca.requests)
    with pytest.raises(ConfigurationError, match=reason):
        rig.start(**change)
    assert len(rig.alpaca.requests) == seen
