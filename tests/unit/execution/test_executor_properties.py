"""Własności wykonania przy losowych cenach, awariach sieci i padach procesu."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass
from datetime import timedelta
from decimal import Decimal

from hypothesis import given, settings
from hypothesis import strategies as st

from aurex_bots.execution import OrderKind
from tests.unit.execution.helpers import INSTRUMENT, CrashError, Outcome, Rig, closing, entry


@dataclass(frozen=True)
class Step:
    """Jeden ruch: polecenie hosta, nowa cena i awarie giełdy."""

    command: str
    price: int
    size: str
    seconds: int
    #: O ile limit jest korzystniejszy (na plus) albo gorszy od rynku.
    margin: int
    submit: Outcome
    plan: tuple[Outcome, ...]
    lag: int
    deliver: bool


outcomes = st.sampled_from([Outcome.OK] * 6 + [o for o in Outcome if o is not Outcome.OK])
steps = st.builds(
    Step,
    command=st.sampled_from(["enter", "exit", "cancel", "restart", "wait", "wait", "wait"]),
    price=st.integers(90_000, 110_000),
    size=st.sampled_from(["10", "0.012", "0.004", "0.00005", "0"]),
    seconds=st.sampled_from([1, 1, 1, 30, 90]),
    margin=st.sampled_from([500, 500, -500]),
    submit=st.sampled_from([Outcome.OK, Outcome.OK, *Outcome]),
    plan=st.lists(outcomes, max_size=12).map(tuple),
    lag=st.sampled_from([0, 0, 0, 1, 2]),
    deliver=st.booleans(),
)


def perform(rig: Rig, step: Step, number: int) -> None:
    executor = rig.executor
    position = executor.position_quantity()
    if step.command == "enter" and position == 0:
        limit, stop = step.price + step.margin, step.price - 3000
        executor.submit(
            entry(f"dec-{number}", price=str(limit), stop=str(stop), created_at=rig.clock.now())
        )
    elif step.command == "exit" and position >= INSTRUMENT.min_quantity:
        # Jak host: najpierw wycofuje niewykonane, potem zamyka całą znaną pozycję.
        executor.cancel_unfilled()
        size = executor.position_quantity()
        if size >= INSTRUMENT.min_quantity:
            limit = step.price - step.margin
            executor.submit(
                closing(f"dec-{number}", str(size), str(limit), created_at=rig.clock.now())
            )
    elif step.command == "cancel":
        executor.cancel_unfilled()
    elif step.command == "restart":
        rig.new_executor()


def check_always(rig: Rig) -> None:
    """Prawdziwe w każdej chwili, także w środku awarii."""
    state = rig.paper.state()
    fills = rig.paper.fills(after=0)
    known = {o.client_order_id: o for o in rig.store.orders()}
    # Na giełdzie nie ma niczego, czego wcześniej nie zapisaliśmy u siebie.
    assert {x.client_order_id for x in fills} <= known.keys()
    assert {o.client_order_id for o in state.open_orders} <= known.keys()
    # Z jednej decyzji wykonuje się najwyżej to, na co zgodził się risk.
    per_order = Counter[str]()
    for x in fills:
        per_order[x.client_order_id] += x.quantity  # type: ignore[assignment]
    assert all(quantity <= known[i].order.quantity for i, quantity in per_order.items())
    decisions = Counter(o.order.decision_id for o in known.values() if o.kind is OrderKind.ENTRY)
    assert all(count == 1 for count in decisions.values())
    # Nasz zapis nigdy nie wyprzedza giełdy.
    assert [x.fill_id for x in rig.store.fills()] == [
        x.fill_id for x in fills[: rig.store.fill_count()]
    ]


def check_settled(rig: Rig) -> None:
    """Prawdziwe, gdy sieć działa i minął czas na wycofanie zleceń."""
    assert rig.executor.mismatch_since() is None, rig.executor.mismatches
    state = rig.paper.state()
    assert rig.executor.position_quantity() == state.position
    assert {o.client_order_id for o in state.open_orders} == {
        o.client_order_id for o in rig.store.open_orders()
    }
    assert not rig.store.open_orders(OrderKind.EXIT)
    # Resztka poniżej minimum giełdy ma stop-loss tylko wtedy, gdy został z większej pozycji.
    unprotected = state.position - rig.protected()
    assert unprotected == 0 or 0 < unprotected == state.position < INSTRUMENT.min_quantity


def check_can_close(rig: Rig) -> None:
    """Po wszystkich awariach pozycję nadal da się normalnie zamknąć."""
    rig.executor.cancel_unfilled()
    size = rig.executor.position_quantity()
    if size < INSTRUMENT.min_quantity:
        return
    rig.executor.submit(closing("dec-last", str(size), "200000", created_at=rig.clock.now()))
    rig.tick(Decimal(200_000))
    assert rig.position == 0
    assert rig.paper.state().open_orders == ()


@settings(max_examples=300, deadline=None)
@given(st.lists(steps, min_size=1, max_size=25))
def test_any_failure_ends_with_one_order_and_full_protection(script: list[Step]) -> None:
    rig = Rig()
    for number, step in enumerate(script):
        rig.venue.plan = list(step.plan)
        rig.venue.next_submit = step.submit
        rig.venue.lag = step.lag
        try:
            perform(rig, step, number)
            rig.quote(Decimal(step.price), step.size, after=timedelta(seconds=step.seconds))
            if step.deliver:
                rig.venue.deliver_delayed()
            rig.executor.sync()
        except CrashError:
            rig.new_executor()
        check_always(rig)

    # Sieć wraca, spóźnione zlecenia docierają, a wyjścia mają czas się wycofać.
    rig.venue.plan = []
    rig.venue.next_submit = Outcome.OK
    rig.venue.lag = 0
    rig.venue.deliver_delayed()
    rig.clock.advance(timedelta(minutes=2))
    for _ in range(3):
        rig.executor.sync()
    check_always(rig)
    check_settled(rig)
    check_can_close(rig)
    rig.close()
