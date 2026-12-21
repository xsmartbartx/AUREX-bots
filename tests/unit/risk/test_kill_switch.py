import pytest

from aurex_bots.core import FixedClock, Initiator, KillSwitchError, KillSwitchLevel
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
