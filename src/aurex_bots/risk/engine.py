"""Silnik ryzyka: jedyna brama na rynek (ADR-B06).

Każda intencja strategii przechodzi przez :meth:`RiskEngine.evaluate`. Wynikiem
jest :class:`~aurex_bots.core.models.RiskDecision`: akceptacja, przycięcie albo
odrzucenie, z listą sprawdzonych limitów i powodem. Silnik jest czystą funkcją
migawki stanu: nie wykonuje I/O, nie pamięta stanu między wywołaniami i nie
zależy od strategii.

Zasady:

- Otwarcie pozycji musi przejść wszystkie bramki, a jego wielkość wynika z ryzyka
  na transakcję (odległość do stop-lossa plus prowizje), przyciętego limitami
  ekspozycji, dźwigni i nominału zlecenia.
- Zamknięcie lub zmniejszenie pozycji zmniejsza ryzyko, więc nie blokuje go kill
  switch ani limity strat. Wymaga tylko świeżych danych i ceny w paśmie.
- Silnik nie zmienia stanu kill switcha. Zgłasza żądania (``kill_switch_triggers``),
  które wykonuje właściciel stanu, np. :class:`~aurex_bots.risk.kill_switch.KillSwitch`.
- Limity strat sprawdza też :meth:`RiskEngine.monitor`, między intencjami.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from aurex_bots.core.clock import Clock
from aurex_bots.core.enums import (
    BotMode,
    Direction,
    InstrumentStatus,
    InstrumentType,
    IntentAction,
    KillSwitchLevel,
    Lifecycle,
    OrderSide,
    RiskOutcome,
)
from aurex_bots.core.errors import ConfigurationError
from aurex_bots.core.models import (
    BotConfig,
    Instrument,
    KillSwitchTrigger,
    PositionIntent,
    RiskCheck,
    RiskDecision,
)
from aurex_bots.core.money import HUNDRED, ZERO, pct_change, pct_of
from aurex_bots.core.types import new_id
from aurex_bots.risk.policy import (
    EffectiveLimits,
    RiskPolicy,
    check_bot_against_policy,
    effective_limits,
)
from aurex_bots.risk.state import AccountRiskState, BotRiskState, MarketSnapshot

_TRADABLE = frozenset({Lifecycle.BACKTEST, Lifecycle.PAPER, Lifecycle.PILOT, Lifecycle.LIVE})
_ORDER_RATE_WINDOW = timedelta(minutes=1)
_MAX_CLOCK_SKEW_SECONDS = 1
BOT_DRAWDOWN = "obsunięcie bota"
ACCOUNT_DRAWDOWN = "obsunięcie konta"
#: Powody blokad, których nie wolno zdjąć bez osobnej zgody na spadek od szczytu.
DRAWDOWN_REASONS = frozenset({BOT_DRAWDOWN, ACCOUNT_DRAWDOWN})


@dataclass
class _Checks:
    checks: list[RiskCheck] = field(default_factory=list)
    reasons: list[str] = field(default_factory=list)
    triggers: list[KillSwitchTrigger] = field(default_factory=list)

    def check(
        self,
        name: str,
        passed: bool,
        detail: str = "",
        trigger: KillSwitchTrigger | None = None,
    ) -> bool:
        self.checks.append(RiskCheck(name=name, passed=passed, detail=detail))
        if not passed:
            self.reasons.append(f"{name}: {detail}" if detail else name)
            if trigger is not None:
                self.triggers.append(trigger)
        return passed

    @property
    def failed(self) -> bool:
        return bool(self.reasons)


@dataclass(frozen=True)
class _Context:
    intent: PositionIntent
    bot: BotConfig
    instrument: Instrument
    market: MarketSnapshot
    account: AccountRiskState
    bot_state: BotRiskState
    limits: EffectiveLimits
    now: datetime


def max_quantity(budget: Decimal, per_unit: Decimal, instrument: Instrument) -> Decimal:
    """Największa ilość (wielokrotność kroku), dla której ``ilość * per_unit <= budget``."""
    if budget <= ZERO or per_unit <= ZERO:
        return ZERO
    quantity = instrument.floor_quantity(budget / per_unit)
    # Dzielenie Decimal zaokrągla w 28. cyfrze; korekta gwarantuje nierówność.
    while quantity > ZERO and quantity * per_unit > budget:
        quantity -= instrument.size_increment
    return max(quantity, ZERO)


class RiskEngine:
    def __init__(
        self,
        policy: RiskPolicy,
        clock: Clock,
        id_factory: Callable[[str], str] = new_id,
    ) -> None:
        self._policy = policy
        self._clock = clock
        self._new_id = id_factory

    @property
    def policy(self) -> RiskPolicy:
        return self._policy

    def evaluate(
        self,
        intent: PositionIntent,
        *,
        bot: BotConfig,
        instrument: Instrument,
        market: MarketSnapshot,
        account: AccountRiskState,
        bot_state: BotRiskState,
    ) -> RiskDecision:
        now = self._clock.now()
        checks = _Checks()
        limits = self._policy.limits

        same_ids = (
            intent.bot_id == bot.bot_id == bot_state.bot_id
            and bot.account == account.account_id
            and intent.instrument_id == instrument.instrument_id == market.instrument_id
        )
        checks.check(
            "consistency", same_ids, "intencja, bot, konto, instrument i rynek się nie zgadzają"
        )
        checks.check(
            "instrument_allowed",
            intent.instrument_id in bot.instrument_ids,
            f"{intent.instrument_id} nie jest na liście instrumentów bota",
        )
        if intent.action is IntentAction.OPEN:
            # Zamknięcie zmniejsza ryzyko, więc nie blokuje go nawet bot z limitami
            # luźniejszymi niż obecna polityka (np. po jej zaostrzeniu).
            violations = check_bot_against_policy(bot, limits)
            checks.check("bot_within_policy", not violations, "; ".join(violations))

        age = (now - market.ts).total_seconds()
        fresh = market.stream_healthy and age >= -_MAX_CLOCK_SKEW_SECONDS
        fresh = fresh and age <= limits.max_data_age_seconds
        checks.check(
            "data_freshness",
            fresh,
            f"dane sprzed {age:.1f} s, strumień {'OK' if market.stream_healthy else 'bez pulsu'}",
        )
        if checks.failed:
            # Straty i obsunięcia zależą od stanu konta i czasu, a nie od rynku, więc ich
            # żądania kill switcha powstają także wtedy, gdy intencji nie da się ocenić
            # (np. przy nieświeżych danych).
            if same_ids:
                bot_limits = effective_limits(bot.risk, limits)
                self._check_losses(bot_state, account, bot_limits, checks, now=now)
            return self._reject(intent, checks, now)

        ctx = _Context(
            intent=intent,
            bot=bot,
            instrument=instrument,
            market=market,
            account=account,
            bot_state=bot_state,
            limits=effective_limits(bot.risk, limits),
            now=now,
        )
        if intent.action is IntentAction.CLOSE:
            return self._evaluate_close(ctx, checks)
        return self._evaluate_open(ctx, checks)

    def monitor(
        self, *, bot: BotConfig, account: AccountRiskState, bot_state: BotRiskState
    ) -> tuple[KillSwitchTrigger, ...]:
        """Sprawdza limity strat, obsunięcia i zgodność z giełdą bez czekania na intencję.

        Otwarta pozycja może przekroczyć limit, a zapis rozejść się z giełdą, między
        decyzjami strategii. Runtime wywołuje więc tę metodę przy każdej nowej cenie, a nie
        tylko przed zleceniem.
        """
        if bot.bot_id != bot_state.bot_id or bot.account != account.account_id:
            msg = f"Stan nie należy do bota {bot.bot_id} i jego konta"
            raise ConfigurationError(msg)
        now = self._clock.now()
        checks = _Checks()
        limits = effective_limits(bot.risk, self._policy.limits)
        self._check_reconciliation(account, checks, now=now)
        self._check_losses(bot_state, account, limits, checks, now=now)
        return tuple(checks.triggers)

    # --- Otwarcie ------------------------------------------------------------

    def _evaluate_open(self, ctx: _Context, checks: _Checks) -> RiskDecision:
        intent, account, bot_state = ctx.intent, ctx.account, ctx.bot_state
        policy_limits = self._policy.limits

        checks.check(
            "lifecycle",
            ctx.bot.lifecycle in _TRADABLE,
            f"etap {ctx.bot.lifecycle} nie pozwala otwierać pozycji",
        )
        checks.check("mode", ctx.bot.mode is not BotMode.L0, "tryb L0 to tylko alerty")
        checks.check(
            "kill_switch",
            account.kill_level is KillSwitchLevel.NONE and not bot_state.paused,
            f"konto: {account.kill_level.name}, bot wstrzymany: {bot_state.paused}",
        )
        self._check_reconciliation(account, checks, now=ctx.now)
        self._check_order_rate(ctx, checks)
        self._check_losses(bot_state, account, ctx.limits, checks, now=ctx.now)
        checks.check(
            "instrument_status",
            ctx.instrument.status is InstrumentStatus.ACTIVE,
            f"instrument ma status {ctx.instrument.status}",
        )
        checks.check(
            "short_allowed",
            intent.direction is Direction.LONG or ctx.instrument.type is not InstrumentType.SPOT,
            "na rynku spot nie ma pozycji krótkich",
        )

        sign = 1 if intent.direction is Direction.LONG else -1
        current = account.position_quantity(intent.instrument_id)
        checks.check(
            "no_opposite_position",
            current * sign >= ZERO,
            "otwarta pozycja przeciwna; najpierw intencja CLOSE",
        )

        side = intent.order_side
        price = self._limit_price(ctx, side)
        self._check_price_band(ctx, checks, price)
        stop = self._rounded_stop(ctx)
        valid_stop = stop is not None and (stop < price if sign > 0 else stop > price)
        checks.check("stop_loss_side", valid_stop, f"stop {stop} względem ceny {price}")
        self._check_self_trade(ctx, checks, side, price)
        if checks.failed or stop is None:
            return self._reject(intent, checks, ctx.now)

        # Wielkość pozycji z ryzyka na transakcję.
        instrument = ctx.instrument
        mult = instrument.multiplier
        per_unit_risk = abs(price - stop) * mult + (price + stop) * mult * instrument.taker_fee_rate
        budget = (
            pct_of(max(bot_state.equity, ZERO), ctx.limits.risk_per_trade_pct) * intent.confidence
        )
        quantity = max_quantity(budget, per_unit_risk, instrument)
        checks.check("risk_budget", quantity > ZERO, f"budżet {budget:.2f}, ilość {quantity}")

        # Nominał liczony po wyższej z cen: granicznej i ask. Pozycja wyceniana później
        # po cenie rynkowej nie przekroczy więc limitu także dla sprzedaży po bid.
        unit_notional = max(price, ctx.market.ask) * mult
        exposure_cap = pct_of(account.equity, policy_limits.max_instrument_exposure_pct)
        caps = {
            "instrument_exposure": exposure_cap - account.exposure((intent.instrument_id,)),
            "effective_leverage": ctx.limits.max_effective_leverage * account.equity
            - account.gross_exposure,
            "max_order_notional": policy_limits.max_order_notional,
        }
        group = self._policy.group_of(intent.instrument_id)
        if len(group) > 1:
            caps["correlated_exposure"] = exposure_cap - account.exposure(group)

        reduced = False
        for name, headroom in caps.items():
            cap_quantity = max_quantity(headroom, unit_notional, instrument)
            if cap_quantity >= quantity:
                checks.check(name, True, f"zapas {headroom:.2f}")
            elif cap_quantity > ZERO:
                quantity = cap_quantity
                reduced = True
                checks.check(name, True, f"przycięto do {cap_quantity}")
            else:
                quantity = ZERO
                checks.check(name, False, f"brak zapasu limitu ({headroom:.2f})")

        if quantity > ZERO:
            big_enough = quantity >= instrument.min_quantity and (
                instrument.notional(quantity, price) >= instrument.min_notional
            )
            checks.check(
                "minimum_size",
                big_enough,
                f"ilość {quantity} poniżej minimum giełdy "
                f"({instrument.min_quantity} szt., {instrument.min_notional} nominału)",
            )
        if checks.failed:
            return self._reject(intent, checks, ctx.now)

        return RiskDecision(
            decision_id=self._new_id("dec"),
            intent_id=intent.intent_id,
            bot_id=intent.bot_id,
            instrument_id=intent.instrument_id,
            outcome=RiskOutcome.REDUCED if reduced else RiskOutcome.ACCEPTED,
            side=side,
            quantity=quantity,
            limit_price=price,
            stop_loss=stop,
            reduce_only=False,
            checks=tuple(checks.checks),
            policy_version=self._policy.version,
            decided_at=ctx.now,
        )

    # --- Zamknięcie ------------------------------------------------------------

    def _evaluate_close(self, ctx: _Context, checks: _Checks) -> RiskDecision:
        intent = ctx.intent
        current = ctx.account.position_quantity(intent.instrument_id)
        sign = 1 if intent.direction is Direction.LONG else -1
        has_position = current * sign > ZERO
        checks.check("position_exists", has_position, f"brak pozycji {intent.direction}")

        # copy_abs, bo abs() zaokrągla do 28 cyfr i mogłoby dać więcej, niż mamy.
        available = current.copy_abs()
        requested = intent.quantity if intent.quantity is not None else available
        quantity = ctx.instrument.floor_quantity(min(requested, available))
        checks.check(
            "minimum_size",
            quantity >= ctx.instrument.min_quantity,
            f"ilość {quantity} poniżej minimum giełdy {ctx.instrument.min_quantity}",
        )

        side = intent.order_side
        price = self._limit_price(ctx, side)
        self._check_price_band(ctx, checks, price)
        self._check_self_trade(ctx, checks, side, price)
        if checks.failed:
            return self._reject(intent, checks, ctx.now)

        return RiskDecision(
            decision_id=self._new_id("dec"),
            intent_id=intent.intent_id,
            bot_id=intent.bot_id,
            instrument_id=intent.instrument_id,
            outcome=RiskOutcome.ACCEPTED,
            side=side,
            quantity=quantity,
            limit_price=price,
            reduce_only=True,
            checks=tuple(checks.checks),
            policy_version=self._policy.version,
            decided_at=ctx.now,
        )

    # --- Bramki ------------------------------------------------------------------

    def _check_reconciliation(
        self, account: AccountRiskState, checks: _Checks, *, now: datetime
    ) -> None:
        since = account.reconciliation_mismatch_since
        tolerance = self._policy.limits.reconciliation_tolerance_seconds
        lasting = since is not None and (now - since).total_seconds() > tolerance
        checks.check(
            "reconciliation",
            not lasting,
            f"rozbieżność z giełdą dłużej niż {tolerance} s",
            KillSwitchTrigger(
                level=KillSwitchLevel.PAUSE_ACCOUNT, scope="account", reason="rekonsyliacja"
            ),
        )

    def _check_order_rate(self, ctx: _Context, checks: _Checks) -> None:
        window_start = ctx.now - _ORDER_RATE_WINDOW
        recent = sum(1 for t in ctx.bot_state.recent_order_times if t > window_start)
        limit = ctx.limits.max_orders_per_minute
        checks.check(
            "order_rate",
            recent < limit,
            f"{recent} zleceń w ostatniej minucie (limit {limit})",
            KillSwitchTrigger(
                level=KillSwitchLevel.PAUSE_BOT, scope="bot", reason="limit częstotliwości"
            ),
        )

    def _check_losses(
        self,
        bot: BotRiskState,
        account: AccountRiskState,
        limits: EffectiveLimits,
        checks: _Checks,
        *,
        now: datetime,
    ) -> None:
        policy_limits = self._policy.limits

        # Pauza po dziennej stracie trwa do północy UTC, nawet gdy wynik się odbije:
        # silnik zgłasza pauzę z czasem wygaśnięcia, a KillSwitch ją przechowuje.
        midnight = next_utc_midnight(now)
        bot_day = pct_change(bot.equity, bot.day_start_equity)
        checks.check(
            "bot_daily_loss",
            bot_day > -limits.bot_daily_loss_pct,
            f"wynik dnia bota {bot_day:.2f}% (limit -{limits.bot_daily_loss_pct}%)",
            KillSwitchTrigger(
                level=KillSwitchLevel.PAUSE_BOT,
                scope="bot",
                reason="dzienna strata bota",
                expires_at=midnight,
            ),
        )
        account_day = pct_change(account.equity, account.day_start_equity)
        checks.check(
            "account_daily_loss",
            account_day > -policy_limits.account_daily_loss_pct,
            f"wynik dnia konta {account_day:.2f}% (limit -{policy_limits.account_daily_loss_pct}%)",
            KillSwitchTrigger(
                level=KillSwitchLevel.PAUSE_ACCOUNT,
                scope="account",
                reason="dzienna strata konta",
                expires_at=midnight,
            ),
        )
        bot_dd = _drawdown_pct(bot.equity, bot.peak_equity)
        checks.check(
            "bot_drawdown",
            bot_dd < limits.bot_max_drawdown_pct,
            f"obsunięcie bota {bot_dd:.2f}% (limit {limits.bot_max_drawdown_pct}%)",
            KillSwitchTrigger(level=KillSwitchLevel.PAUSE_BOT, scope="bot", reason=BOT_DRAWDOWN),
        )
        self._check_account_drawdown(account, checks)

    def _check_account_drawdown(self, account: AccountRiskState, checks: _Checks) -> None:
        limit = self._policy.limits.account_max_drawdown_pct
        account_dd = _drawdown_pct(account.equity, account.peak_equity)
        checks.check(
            "account_drawdown",
            account_dd < limit,
            f"obsunięcie konta {account_dd:.2f}% (limit {limit}%)",
            KillSwitchTrigger(
                level=KillSwitchLevel.FLATTEN, scope="account", reason=ACCOUNT_DRAWDOWN
            ),
        )

    def _limit_price(self, ctx: _Context, side: OrderSide) -> Decimal:
        """Cena graniczna zaokrąglona w stronę środka rynku (kupno w dół, sprzedaż w górę)."""
        market, intent = ctx.market, ctx.intent
        buy = side is OrderSide.BUY
        if intent.action is IntentAction.CLOSE:
            # Zamknięcie: zlecenie z limitem na krawędzi pasma, czyli praktycznie
            # natychmiastowe, ale nigdy gorsze niż pasmo ceny.
            band = self._policy.limits.price_band_pct / HUNDRED
            raw = market.mid * (1 + band) if buy else market.mid * (1 - band)
        elif intent.entry_price is not None:
            raw = intent.entry_price
        else:
            raw = market.ask if buy else market.bid
        return ctx.instrument.round_price(raw, up=not buy)

    def _check_price_band(self, ctx: _Context, checks: _Checks, price: Decimal) -> None:
        mid = ctx.market.mid
        band = self._policy.limits.price_band_pct
        deviation = abs(price - mid) / mid * HUNDRED
        checks.check(
            "price_band",
            deviation <= band,
            f"cena {price} odbiega od środka rynku {mid} o {deviation:.3f}% (limit {band}%)",
        )

    def _rounded_stop(self, ctx: _Context) -> Decimal | None:
        """Stop zaokrąglony w stronę ceny wejścia (mniejsza odległość, mniejsze ryzyko)."""
        stop = ctx.intent.stop_loss
        if stop is None:
            return None
        long = ctx.intent.direction is Direction.LONG
        return ctx.instrument.round_price(stop, up=long)

    def _check_self_trade(
        self, ctx: _Context, checks: _Checks, side: OrderSide, price: Decimal
    ) -> None:
        """Zlecenie nie może skrzyżować się z naszym własnym zleceniem (MAR/MiCA)."""
        crossing = [
            order
            for order in ctx.account.open_orders
            if order.instrument_id == ctx.intent.instrument_id
            and order.side is not side
            and (order.price <= price if side is OrderSide.BUY else order.price >= price)
        ]
        checks.check(
            "self_trade_prevention",
            not crossing,
            f"krzyżuje się z {len(crossing)} własnym zleceniem (bot {crossing[0].bot_id})"
            if crossing
            else "",
        )

    # --- Wynik ---------------------------------------------------------------

    def _reject(self, intent: PositionIntent, checks: _Checks, now: datetime) -> RiskDecision:
        return RiskDecision(
            decision_id=self._new_id("dec"),
            intent_id=intent.intent_id,
            bot_id=intent.bot_id,
            instrument_id=intent.instrument_id,
            outcome=RiskOutcome.REJECTED,
            quantity=ZERO,
            checks=tuple(checks.checks),
            reasons=tuple(checks.reasons),
            kill_switch_triggers=tuple(checks.triggers),
            policy_version=self._policy.version,
            decided_at=now,
        )


def next_utc_midnight(now: datetime) -> datetime:
    """Najbliższa północ UTC po ``now``."""
    day = now.astimezone(UTC).date() + timedelta(days=1)
    return datetime(day.year, day.month, day.day, tzinfo=UTC)


def _drawdown_pct(equity: Decimal, peak: Decimal) -> Decimal:
    if peak <= ZERO:
        return ZERO
    return max((peak - equity) / peak * HUNDRED, ZERO)
