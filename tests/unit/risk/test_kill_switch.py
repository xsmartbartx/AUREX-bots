import contextlib
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aurex_bots.core import (
    FixedClock,
    Initiator,
    KillSwitchError,
    KillSwitchEvent,
    KillSwitchLevel,
)
from aurex_bots.core.models import KillSwitchTrigger
from aurex_bots.risk import KillSwitch
from tests import factories as f


@pytest.fixture
def ks() -> KillSwitch:
    return KillSwitch(FixedClock(f.NOW), id_factory=f.sequential_ids)


@pytest.mark.parametrize(
    "initiator",
    [
        Initiator.USER_CONSOLE,
        Initiator.USER_AUREX_WIDGET,
        Initiator.USER_TELEGRAM,
        Initiator.RISK_ENGINE,
        Initiator.WATCHDOG,
    ],
)
def test_any_channel_can_reduce_risk(ks: KillSwitch, initiator: Initiator) -> None:
    event = ks.engage_account(KillSwitchLevel.PAUSE_ACCOUNT, initiator=initiator, trigger="t")
    assert event is not None
    assert event.previous_level is KillSwitchLevel.NONE
    assert ks.account_level is KillSwitchLevel.PAUSE_ACCOUNT
    assert ks.is_bot_blocked("any-bot")


def test_engage_is_idempotent_and_never_lowers(ks: KillSwitch) -> None:
    ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="dd")
    assert (
        ks.engage_account(KillSwitchLevel.PAUSE_ACCOUNT, initiator=Initiator.WATCHDOG, trigger="x")
        is None
    )
    assert (
        ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="x")
        is None
    )
    assert ks.account_level is KillSwitchLevel.FLATTEN
    assert len(ks.events) == 1


def test_bot_level_is_not_account_level(ks: KillSwitch) -> None:
    with pytest.raises(KillSwitchError):
        ks.engage_account(KillSwitchLevel.PAUSE_BOT, initiator=Initiator.WATCHDOG, trigger="x")


def test_pause_and_resume_bot(ks: KillSwitch) -> None:
    event = ks.pause_bot("trend-btc-01", initiator=Initiator.USER_TELEGRAM, trigger="manual")
    assert event is not None
    assert event.bot_id == "trend-btc-01"
    assert ks.pause_bot("trend-btc-01", initiator=Initiator.USER_TELEGRAM, trigger="again") is None
    assert ks.is_bot_blocked("trend-btc-01")
    assert not ks.is_bot_blocked("other-bot")

    resumed = ks.resume_bot(
        "trend-btc-01", initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason="ok"
    )
    assert resumed.level is KillSwitchLevel.NONE
    assert resumed.reauthenticated
    assert not ks.is_bot_blocked("trend-btc-01")
    with pytest.raises(KillSwitchError, match="nie jest wstrzymany"):
        ks.resume_bot(
            "trend-btc-01", initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason="ok"
        )


@pytest.mark.parametrize(
    ("initiator", "reauth", "match"),
    [
        (Initiator.USER_TELEGRAM, True, "konsoli"),
        (Initiator.USER_AUREX_WIDGET, True, "konsoli"),
        (Initiator.WATCHDOG, True, "konsoli"),
        (Initiator.USER_CONSOLE, False, "uwierzytelnienia"),
    ],
)
def test_release_requires_console_and_reauth(
    ks: KillSwitch, initiator: Initiator, reauth: bool, match: str
) -> None:
    ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="dd")
    ks.pause_bot("b1", initiator=Initiator.RISK_ENGINE, trigger="rate")
    with pytest.raises(KillSwitchError, match=match):
        ks.release_account(
            KillSwitchLevel.NONE, initiator=initiator, reauthenticated=reauth, reason="x"
        )
    with pytest.raises(KillSwitchError, match=match):
        ks.resume_bot("b1", initiator=initiator, reauthenticated=reauth, reason="x")
    assert ks.account_level is KillSwitchLevel.FLATTEN


def test_release_steps_down(ks: KillSwitch) -> None:
    ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="dd")
    event = ks.release_account(
        KillSwitchLevel.PAUSE_ACCOUNT,
        initiator=Initiator.USER_CONSOLE,
        reauthenticated=True,
        reason="pozycje zamknięte",
    )
    assert event.previous_level is KillSwitchLevel.FLATTEN
    assert ks.account_level is KillSwitchLevel.PAUSE_ACCOUNT
    with pytest.raises(KillSwitchError, match="obniżać"):
        ks.release_account(
            KillSwitchLevel.FLATTEN,
            initiator=Initiator.USER_CONSOLE,
            reauthenticated=True,
            reason="x",
        )
    with pytest.raises(KillSwitchError, match="nie dotyczy"):
        ks.release_account(
            KillSwitchLevel.PAUSE_BOT,
            initiator=Initiator.USER_CONSOLE,
            reauthenticated=True,
            reason="x",
        )


def test_apply_triggers_from_risk_decision(ks: KillSwitch) -> None:
    triggers = [
        KillSwitchTrigger(level=KillSwitchLevel.PAUSE_BOT, scope="bot", reason="rate"),
        KillSwitchTrigger(level=KillSwitchLevel.FLATTEN, scope="account", reason="dd"),
        KillSwitchTrigger(level=KillSwitchLevel.PAUSE_ACCOUNT, scope="account", reason="recon"),
    ]
    events = ks.apply_triggers(triggers, bot_id="b1")
    assert [e.level for e in events] == [KillSwitchLevel.PAUSE_BOT, KillSwitchLevel.FLATTEN]
    assert all(e.initiator is Initiator.RISK_ENGINE for e in events)
    assert ks.account_level is KillSwitchLevel.FLATTEN


def test_engine_triggers_flow_into_kill_switch(ks: KillSwitch) -> None:
    account = f.account(equity="8000", day_start_equity="8000", peak_equity="10000")
    decision = f.engine().evaluate(
        f.open_intent(),
        bot=f.bot(),
        instrument=f.instrument(),
        market=f.market(),
        account=account,
        bot_state=f.bot_state(),
    )
    ks.apply_triggers(decision.kill_switch_triggers, bot_id=decision.bot_id)
    assert ks.account_level is KillSwitchLevel.FLATTEN


def test_invalid_engage_leaves_state_and_history_unchanged(ks: KillSwitch) -> None:
    with pytest.raises(ValueError, match="trigger"):
        ks.engage_account(KillSwitchLevel.PAUSE_ACCOUNT, initiator=Initiator.WATCHDOG, trigger="")
    assert ks.account_level is KillSwitchLevel.NONE
    assert ks.events == ()
    event = ks.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT, initiator=Initiator.WATCHDOG, trigger="heartbeat"
    )
    assert event is not None
    assert len(ks.events) == 1


def test_invalid_release_leaves_block_in_place(ks: KillSwitch) -> None:
    ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="dd")
    ks.pause_bot("b1", initiator=Initiator.WATCHDOG, trigger="loop")
    with pytest.raises(ValueError, match="trigger"):
        ks.release_account(
            KillSwitchLevel.NONE, initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason=""
        )
    with pytest.raises(ValueError, match="trigger"):
        ks.resume_bot("b1", initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason="")
    assert ks.account_level is KillSwitchLevel.FLATTEN
    assert ks.is_bot_paused("b1")
    assert len(ks.events) == 2
    ks.release_account(
        KillSwitchLevel.NONE, initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason="ok"
    )
    assert ks.account_level is KillSwitchLevel.NONE
    assert len(ks.events) == 3


def test_timed_pauses_expire_at_given_time() -> None:
    clock = FixedClock(f.NOW)
    ks = KillSwitch(clock, id_factory=f.sequential_ids)
    midnight = datetime(2026, 12, 22, tzinfo=UTC)
    ks.pause_bot(
        "b1", initiator=Initiator.RISK_ENGINE, trigger="dzienna strata", expires_at=midnight
    )
    ks.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT,
        initiator=Initiator.RISK_ENGINE,
        trigger="dzienna strata konta",
        expires_at=midnight,
    )
    assert ks.is_bot_blocked("b1")
    assert ks.account_level is KillSwitchLevel.PAUSE_ACCOUNT
    # Ponowne zgłoszenie tej samej pauzy nic nie zmienia.
    assert (
        ks.pause_bot("b1", initiator=Initiator.RISK_ENGINE, trigger="x", expires_at=midnight)
        is None
    )
    assert ks.expire_timed_pauses() == []

    clock.set(midnight)
    assert not ks.is_bot_blocked("b1")
    assert ks.account_level is KillSwitchLevel.NONE
    expired = ks.expire_timed_pauses()
    assert [e.scope for e in expired] == ["bot", "account"]
    assert all(e.level is KillSwitchLevel.NONE for e in expired)


def test_manual_pause_overrides_timed_pause(ks: KillSwitch) -> None:
    later = f.NOW + timedelta(hours=1)
    ks.pause_bot("b1", initiator=Initiator.RISK_ENGINE, trigger="t", expires_at=later)
    event = ks.pause_bot("b1", initiator=Initiator.USER_TELEGRAM, trigger="manual")
    assert event is not None
    assert event.previous_level is KillSwitchLevel.PAUSE_BOT
    assert ks.is_bot_paused("b1")


def test_console_can_end_timed_pause_early(ks: KillSwitch) -> None:
    ks.pause_bot(
        "b1", initiator=Initiator.RISK_ENGINE, trigger="t", expires_at=f.NOW + timedelta(hours=5)
    )
    ks.resume_bot("b1", initiator=Initiator.USER_CONSOLE, reauthenticated=True, reason="przegląd")
    assert not ks.is_bot_paused("b1")


def test_flatten_never_expires_on_its_own() -> None:
    clock = FixedClock(f.NOW)
    ks = KillSwitch(clock, id_factory=f.sequential_ids)
    event = ks.engage_account(
        KillSwitchLevel.FLATTEN,
        initiator=Initiator.WATCHDOG,
        trigger="dd",
        expires_at=f.NOW + timedelta(hours=1),
    )
    assert event is not None
    assert event.expires_at is None
    clock.advance(timedelta(days=2))
    assert ks.account_level is KillSwitchLevel.FLATTEN
    assert ks.is_bot_blocked("any-bot")
    assert ks.expire_timed_pauses() == []
    ks.release_account(
        KillSwitchLevel.NONE,
        initiator=Initiator.USER_CONSOLE,
        reauthenticated=True,
        reason="po przeglądzie",
    )
    assert not ks.is_bot_blocked("any-bot")


def test_expiry_is_recorded_before_timer_is_replaced() -> None:
    clock = FixedClock(f.NOW)
    ks = KillSwitch(clock, id_factory=f.sequential_ids)
    hour = timedelta(hours=1)
    ks.pause_bot("b", initiator=Initiator.RISK_ENGINE, trigger="dzień 1", expires_at=f.NOW + hour)
    ks.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT,
        initiator=Initiator.RISK_ENGINE,
        trigger="dzień 1",
        expires_at=f.NOW + hour,
    )
    clock.advance(2 * hour)
    # Nowe pauzy przychodzą, zanim ktokolwiek zapisał wygaśnięcie poprzednich.
    until = clock.now() + hour
    ks.pause_bot("b", initiator=Initiator.RISK_ENGINE, trigger="dzień 2", expires_at=until)
    ks.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT,
        initiator=Initiator.RISK_ENGINE,
        trigger="dzień 2",
        expires_at=until,
    )
    levels = [(e.scope, e.level) for e in ks.events]
    assert levels == [
        ("bot", KillSwitchLevel.PAUSE_BOT),
        ("account", KillSwitchLevel.PAUSE_ACCOUNT),
        ("bot", KillSwitchLevel.NONE),
        ("account", KillSwitchLevel.NONE),
        ("bot", KillSwitchLevel.PAUSE_BOT),
        ("account", KillSwitchLevel.PAUSE_ACCOUNT),
    ]
    # Sprzątanie zwraca zapisane wcześniej wygaśnięcia dokładnie raz.
    assert [e.scope for e in ks.expire_timed_pauses()] == ["bot", "account"]
    assert ks.expire_timed_pauses() == []
    assert ks.is_bot_paused("b")


def test_release_records_pending_account_expiry() -> None:
    clock = FixedClock(f.NOW)
    ks = KillSwitch(clock, id_factory=f.sequential_ids)
    ks.engage_account(
        KillSwitchLevel.PAUSE_ACCOUNT,
        initiator=Initiator.RISK_ENGINE,
        trigger="dzień",
        expires_at=f.NOW + timedelta(hours=1),
    )
    ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="dd")
    clock.advance(timedelta(hours=2))
    ks.release_account(
        KillSwitchLevel.NONE,
        initiator=Initiator.USER_CONSOLE,
        reauthenticated=True,
        reason="po przeglądzie",
    )
    expiry, release = ks.events[-2:]
    assert expiry.initiator is Initiator.RISK_ENGINE
    assert expiry.level is KillSwitchLevel.FLATTEN
    assert release.previous_level is KillSwitchLevel.FLATTEN
    assert release.level is KillSwitchLevel.NONE


# --- Odtwarzanie z dziennika -------------------------------------------------------

BOTS = ("bot-1", "bot-2")
_actions = st.one_of(
    st.tuples(st.just("pause"), st.sampled_from(BOTS), st.sampled_from([None, 1, 5, 24])),
    st.tuples(st.just("resume"), st.sampled_from(BOTS), st.none()),
    st.tuples(
        st.just("engage"),
        st.sampled_from([KillSwitchLevel.PAUSE_ACCOUNT, KillSwitchLevel.FLATTEN]),
        st.sampled_from([None, 1, 5, 24]),
    ),
    st.tuples(
        st.just("release"),
        st.sampled_from([KillSwitchLevel.NONE, KillSwitchLevel.PAUSE_ACCOUNT]),
        st.none(),
    ),
    st.tuples(st.just("expire"), st.none(), st.none()),
    st.tuples(st.just("wait"), st.integers(1, 12), st.none()),
)


@given(st.lists(_actions, max_size=25))
def test_restored_switch_behaves_like_the_original(actions: list[tuple[str, Any, Any]]) -> None:
    clock = FixedClock(f.NOW)
    saved: list[KillSwitchEvent] = []
    ks = KillSwitch(clock, f.sequential_ids, saved.append)
    console: dict[str, Any] = {"initiator": Initiator.USER_CONSOLE, "reauthenticated": True}
    for action, target, hours in actions:
        until = None if hours is None else clock.now() + timedelta(hours=hours)
        with contextlib.suppress(KillSwitchError):  # np. zdjęcie blokady, której nie ma
            if action == "pause":
                ks.pause_bot(target, initiator=Initiator.WATCHDOG, trigger="t", expires_at=until)
            elif action == "resume":
                ks.resume_bot(target, reason="r", **console)
            elif action == "engage":
                ks.engage_account(
                    target, initiator=Initiator.WATCHDOG, trigger="t", expires_at=until
                )
            elif action == "release":
                ks.release_account(target, reason="r", **console)
            elif action == "expire":
                ks.expire_timed_pauses()
            else:
                clock.advance(timedelta(hours=target))
    assert saved == list(ks.events)
    restored = KillSwitch.restore(saved, clock, f.sequential_ids)
    assert restored.events == ks.events
    for _ in range(30):  # także po wygaśnięciu pauz czasowych
        assert restored.account_level is ks.account_level
        assert restored.paused_bots == ks.paused_bots
        clock.advance(timedelta(hours=1))


def test_block_works_even_if_the_ledger_fails_but_release_does_not() -> None:
    def broken(_: KillSwitchEvent) -> None:
        msg = "dysk pełny"
        raise OSError(msg)

    ks = KillSwitch(FixedClock(f.NOW), f.sequential_ids, broken)
    with pytest.raises(OSError, match="dysk"):
        ks.engage_account(KillSwitchLevel.FLATTEN, initiator=Initiator.WATCHDOG, trigger="t")
    with pytest.raises(OSError, match="dysk"):
        ks.pause_bot("bot-1", initiator=Initiator.WATCHDOG, trigger="t")
    console: dict[str, Any] = {"initiator": Initiator.USER_CONSOLE, "reauthenticated": True}
    with pytest.raises(OSError, match="dysk"):
        ks.release_account(KillSwitchLevel.NONE, reason="r", **console)
    with pytest.raises(OSError, match="dysk"):
        ks.resume_bot("bot-1", reason="r", **console)
    assert ks.account_level is KillSwitchLevel.FLATTEN
    assert ks.is_bot_paused("bot-1")
