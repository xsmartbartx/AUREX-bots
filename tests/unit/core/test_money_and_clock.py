from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from fractions import Fraction

import pytest
from hypothesis import given
from hypothesis import strategies as st

from aurex_bots.core import FixedClock, PrecisionError, SystemClock, TimezoneError, ensure_utc
from aurex_bots.core.errors import ValidationError
from aurex_bots.core.money import (
    ceil_to_step,
    floor_to_step,
    is_multiple_of,
    pct_change,
    pct_of,
    to_decimal,
)


class TestToDecimal:
    @pytest.mark.parametrize(
        ("raw", "expected"),
        [("0.1", Decimal("0.1")), (3, Decimal(3)), (Decimal("2.50"), Decimal("2.50"))],
    )
    def test_accepts_exact_types(self, raw: object, expected: Decimal) -> None:
        assert to_decimal(raw) == expected

    @pytest.mark.parametrize("raw", [0.1, True, None, [1]])
    def test_rejects_lossy_or_unknown_types(self, raw: object) -> None:
        with pytest.raises(PrecisionError):
            to_decimal(raw)

    @pytest.mark.parametrize("raw", ["abc", "NaN", "Infinity"])
    def test_rejects_invalid_and_non_finite(self, raw: str) -> None:
        with pytest.raises(ValidationError):
            to_decimal(raw)


class TestRounding:
    def test_floor_and_ceil_to_step(self) -> None:
        step = Decimal("0.05")
        assert floor_to_step(Decimal("1.07"), step) == Decimal("1.05")
        assert ceil_to_step(Decimal("1.07"), step) == Decimal("1.10")
        assert floor_to_step(Decimal("1.05"), step) == Decimal("1.05")

    def test_rounding_is_exact_near_step_boundaries(self) -> None:
        step = Decimal("0.05")
        assert floor_to_step(Decimal("0.9999999999999999999999999999"), step) == Decimal("0.95")
        assert ceil_to_step(Decimal("1.0000000000000000000000000001"), step) == Decimal("1.05")
        assert ceil_to_step(Decimal("-1.01"), Decimal("0.1")) == Decimal("-1.0")

    def test_rounding_is_exact_beyond_context_precision(self) -> None:
        tiny = Decimal("1e-28")
        value = Decimal("1.00000000000000000000000000001")
        assert ceil_to_step(value, tiny) == Decimal("1.0000000000000000000000000001")
        assert floor_to_step(value, tiny) == Decimal(1)
        # Iloraz dłuższy niż 80 cyfr też jest dokładny.
        long_value = Decimal("1" + "0" * 60 + "." + "0" * 40 + "7")
        fine = Decimal("1e-40")
        assert floor_to_step(long_value, fine) == Decimal("1" + "0" * 60)
        assert ceil_to_step(long_value, fine) > long_value
        assert not is_multiple_of(long_value, fine)
        assert is_multiple_of(Decimal("1e40"), Decimal("0.01"))

    @given(
        value=st.decimals(
            allow_nan=False, allow_infinity=False, places=30, min_value=-(10**9), max_value=10**9
        ),
        step=st.sampled_from(["0.05", "0.00001", "1", "10", "1E+2", "1e-28", "0.250"]).map(Decimal),
    )
    def test_rounding_bounds_hold(self, value: Decimal, step: Decimal) -> None:
        low, high = floor_to_step(value, step), ceil_to_step(value, step)
        assert low <= value <= high
        assert is_multiple_of(low, step)
        assert is_multiple_of(high, step)
        exact = Fraction(high) - Fraction(low)
        assert exact == (0 if is_multiple_of(value, step) else Fraction(step))

    def test_floor_negative_goes_down(self) -> None:
        assert floor_to_step(Decimal("-1.01"), Decimal("0.1")) == Decimal("-1.1")

    def test_step_must_be_positive(self) -> None:
        with pytest.raises(ValidationError):
            floor_to_step(Decimal(1), Decimal(0))

    def test_is_multiple_of(self) -> None:
        assert is_multiple_of(Decimal("0.0003"), Decimal("0.0001"))
        assert not is_multiple_of(Decimal("0.00035"), Decimal("0.0001"))

    def test_percentages(self) -> None:
        assert pct_of(Decimal(1000), Decimal(2)) == Decimal(20)
        assert pct_change(Decimal(98), Decimal(100)) == Decimal(-2)
        assert pct_change(Decimal(5), Decimal(0)) == Decimal(0)


class TestClock:
    def test_ensure_utc_converts_offsets(self) -> None:
        warsaw = timezone(timedelta(hours=1))
        value = ensure_utc(datetime(2026, 12, 21, 13, 0, tzinfo=warsaw))
        assert value == datetime(2026, 12, 21, 12, 0, tzinfo=UTC)
        assert value.tzinfo is UTC

    def test_ensure_utc_rejects_naive(self) -> None:
        with pytest.raises(TimezoneError):
            ensure_utc(datetime(2026, 12, 21, 12, 0))  # noqa: DTZ001

    def test_fixed_clock_moves_only_forward(self) -> None:
        start = datetime(2026, 12, 21, tzinfo=UTC)
        clock = FixedClock(start)
        assert clock.advance(timedelta(seconds=5)) == start + timedelta(seconds=5)
        clock.set(start + timedelta(minutes=1))
        assert clock.now() == start + timedelta(minutes=1)
        with pytest.raises(ValueError, match="cofać"):
            clock.advance(timedelta(seconds=-1))
        with pytest.raises(ValueError, match="cofać"):
            clock.set(start)

    def test_system_clock_is_utc(self) -> None:
        assert SystemClock().now().tzinfo is UTC
