"""Bot na akcje na atrapie Alpaki: sesja po sesji, z awariami, splitami i restartami."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path

import httpx
import pytest

from aurex_bots.core import ConfigurationError, Lifecycle
from aurex_bots.integration.alpaca import DATA_URL, AlpacaHttp, AlpacaTradingClient
from aurex_bots.ledger import EventKind
from aurex_bots.stocks import CHANNEL_FILE
from aurex_bots.strategies.stocks import StockHoldings
from aurex_bots.watchdog import SqliteChannel
from tests.unit.stocks.rig import MONDAY, TUESDAY, WEDNESDAY, Rig, order_flatten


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


def test_held_company_without_a_price_is_reported_once(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35", "09:36")
    assert rig.alpaca.positions == {"AAA": Decimal(45)}
    rig.unpriced = "AAA"
    rig.at(TUESDAY, "09:35", "09:36", "12:00")
    assert rig.alerts() == [
        "brak ceny z ostatniej sesji: AAA. Bot ich dziś nie sprzeda, chroni je tylko stop-loss"
    ]


def test_wide_spread_waits_and_then_gives_up(make) -> None:
    rig = make()
    rig.alpaca.quotes["AAA"] = (Decimal(90), Decimal(110))
    rig.at(MONDAY, "09:35", "09:40", "10:00")
    assert rig.alpaca.orders == []
    assert not rig.bot.journal.has_session(MONDAY)
    rig.at(MONDAY, "10:06")
    assert rig.bot.journal.has_session(MONDAY)


# --- dlaczego bot kupił tyle, ile kupił --------------------------------------------------------

LOOKED = {"rising_market": True, "basket": 3}


def test_session_without_signals_is_told_from_a_closed_market_filter(make) -> None:
    rig = make({TUESDAY: ["+AAA 0.1", "?BBB"]})
    rig.at(MONDAY, "09:35")
    assert rig.report() == LOOKED
    rig.strategy.rising_market = False
    rig.at(TUESDAY, "09:35")
    assert rig.report() == {"basket": 3, "signals": 2}
    assert rig.alpaca.orders == []


def test_every_signal_ends_in_one_counter(make) -> None:
    rig = make({MONDAY: ["+AAA 0.1", "+BBB 0.1", "+BRK.B 0.1"], TUESDAY: ["+BBB 0.1", "?BRK.B"]})
    rig.alpaca.quote("BRK.B", "200000")  # jedna akcja przekracza limit na spółkę
    rig.alpaca.fail_next("POST", "/orders", lambda: httpx.Response(403, json={"message": "nie"}))
    rig.at(MONDAY, "09:35", "09:36", "09:37")
    fates = {"bought": 1, "refused": 1, "over_limits": 1}
    assert rig.report() == {**LOOKED, "signals": 3, **fates}
    assert rig.alpaca.positions == {"BBB": Decimal(45)}

    # Trzymana spółka nie jest już sygnałem, a dla drugiej zabrakło miejsca.
    rig.at(TUESDAY, "09:35")
    assert rig.report() == {**LOOKED, "signals": 1, "no_room": 1}


def test_order_without_a_fill_is_not_called_a_refusal(make) -> None:
    rig = make()
    rig.alpaca.fills = False
    rig.at(MONDAY, "09:35", "09:45", "09:46", "09:47")
    assert rig.report() == {**LOOKED, "signals": 1, "unfilled": 1}


def test_purchase_is_counted_also_after_a_restart(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35")
    rig.restart()
    rig.at(MONDAY, "09:36", "09:37")
    assert rig.report() == {**LOOKED, "signals": 1, "bought": 1}


def test_blocked_bot_says_that_it_did_not_try(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "bot", {MONDAY: ["+AAA 0.1"]}, waiting=True)
    rig.at(MONDAY, "09:35")
    assert rig.report() == {**LOOKED, "signals": 1, "not_tried": 1, "blocked": True}
    rig.bot.close()


@pytest.mark.parametrize("spread", [False, True])
def test_signal_that_waited_too_long_was_not_tried(make, spread: bool) -> None:
    rig = make()
    if spread:
        rig.alpaca.quotes["AAA"] = (Decimal(90), Decimal(110))
        rig.at(MONDAY, "09:35")
    rig.at(MONDAY, "12:00")
    assert rig.report() == {**LOOKED, "signals": 1, "not_tried": 1}


@pytest.mark.parametrize("error", [ValueError, KeyError, RuntimeError])
def test_broken_report_does_not_stop_the_bot(
    make, monkeypatch: pytest.MonkeyPatch, error: type[Exception]
) -> None:
    def broken(_decision_id: str) -> None:
        raise error("treść błędu")

    rig = make()
    monkeypatch.setattr(rig.bot.book, "entry_for", broken)
    rig.at(MONDAY, "09:35")
    assert rig.alpaca.positions == {"AAA": Decimal(45)}
    rig.alpaca._cancel(rig.alpaca.orders[1])
    assert rig.stops() == []

    rig.at(MONDAY, "09:36")  # w tym kroku bot kończy sesję i liczy powód
    assert rig.stops() == [(Decimal(45), Decimal("90.00"))]
    rig.at(MONDAY, "09:37", "09:45", "12:00")
    assert rig.report() is None
    assert len(list(rig.bot.ledger.events(EventKind.SESSION))) == 1
    [alert] = rig.alerts()
    assert error.__name__ in alert
    assert "treść błędu" not in alert
    assert rig.sent("buy") == ["AAA"]
    with SqliteChannel(rig.directory / CHANNEL_FILE) as channel:
        pulse = channel.last_pulse("stocks-test")
    assert pulse is not None
    assert pulse.sent_at == rig.clock.now()

    # Następna sesja idzie zwykłą drogą, także gdy raport dalej nie działa.
    rig.at(TUESDAY, "09:35", "09:36")
    assert rig.bot.journal.has_session(TUESDAY)


def test_orders_are_the_same_with_and_without_the_report(tmp_path: Path) -> None:
    def trade(name: str, *, scans: bool) -> tuple[list[tuple[object, ...]], bool]:
        steps = {MONDAY: ["+AAA 0.1", "+BBB 0.05", "?BRK.B"], TUESDAY: ["-AAA", "+BRK.B 0.2"]}
        rig = Rig(tmp_path / name, steps)
        rig.strategy.scans = scans
        for day in (MONDAY, TUESDAY, WEDNESDAY):
            rig.at(day, "08:50", "09:35", "09:36", "09:37", "12:00", "15:55", "17:00")
        fields = ("symbol", "side", "type", "qty", "limit_price", "stop_price", "status")
        sent = [tuple(o.get(k) for k in fields) for o in rig.alpaca.orders]
        reported = rig.report() is not None
        rig.bot.close()
        return sent, reported

    (with_report, yes), (without, no) = trade("a", scans=True), trade("b", scans=False)
    assert (yes, no) == (True, False)
    assert with_report == without
    assert len(without) > 4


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


def test_peak_survives_a_crash_on_the_first_day(make) -> None:
    rig = make()
    rig.at(MONDAY, "09:35")
    rig.alpaca.cash -= Decimal(10_000)
    rig.restart()
    baseline = rig.bot.journal.baseline()
    assert baseline is not None
    assert baseline.peak >= Decimal(99_990)


def test_only_one_process_can_run_the_bot(make) -> None:
    rig = make()
    with pytest.raises(ConfigurationError, match="już działa"):
        rig.start()


# --- blokady i cudze zmiany na koncie ------------------------------------------------------------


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
