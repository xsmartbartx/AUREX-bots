"""Arytmetyka kwot: tylko ``Decimal``, nigdy ``float``.

Ceny, ilości i kwoty przechodzą przez :func:`to_decimal`, który odrzuca ``float``,
bo binarna reprezentacja zmiennoprzecinkowa zmienia wartości (0.1 + 0.2 != 0.3).
Zaokrąglenia do kroku ceny i ilości są zawsze jawne co do kierunku.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation, localcontext

from aurex_bots.core.errors import PrecisionError, ValidationError

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)
#: Precyzja obliczeń dokładnych (z zapasem ponad 28 cyfr domyślnego kontekstu).
_EXACT_PRECISION = 80


def to_decimal(value: object) -> Decimal:
    """Konwertuje ``Decimal``, ``int`` lub ``str`` na skończony ``Decimal``.

    ``float`` i ``bool`` są odrzucane, podobnie jak NaN i nieskończoność.
    """
    if isinstance(value, bool):
        msg = "Wartość logiczna nie jest kwotą"
        raise PrecisionError(msg)
    if isinstance(value, float):
        msg = f"Kwoty nie mogą być typu float (otrzymano {value!r}); użyj str lub Decimal"
        raise PrecisionError(msg)
    if isinstance(value, Decimal):
        result = value
    elif isinstance(value, int | str):
        try:
            result = Decimal(value)
        except InvalidOperation as exc:
            msg = f"Niepoprawna kwota: {value!r}"
            raise ValidationError(msg) from exc
    else:
        msg = f"Nieobsługiwany typ kwoty: {type(value).__name__}"
        raise PrecisionError(msg)
    if not result.is_finite():
        msg = f"Kwota musi być skończona: {value!r}"
        raise ValidationError(msg)
    return result


def _check_step(step: Decimal) -> None:
    if step <= ZERO:
        msg = f"Krok zaokrąglenia musi być dodatni: {step}"
        raise ValidationError(msg)


def _exact_units(value: Decimal, step: Decimal) -> tuple[Decimal, bool]:
    """Część całkowita ``value / step`` (obcięta do zera) i czy jest reszta, bez zaokrągleń.

    Dzielenie całkowite i reszta w ``Decimal`` są dokładne, więc wynik nie przeskoczy
    granicy kroku, jak mogłoby się stać przy zwykłym dzieleniu z precyzją 28 cyfr.
    """
    with localcontext() as ctx:
        ctx.prec = _EXACT_PRECISION
        units = value // step
        remainder = value - units * step
    return units, remainder != ZERO


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Największa wielokrotność ``step`` nie większa niż ``value``."""
    _check_step(step)
    units, inexact = _exact_units(value, step)
    if inexact and value < ZERO:
        units -= 1
    with localcontext() as ctx:
        ctx.prec = _EXACT_PRECISION
        return (units * step).quantize(step)


def ceil_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Najmniejsza wielokrotność ``step`` nie mniejsza niż ``value``."""
    _check_step(step)
    units, inexact = _exact_units(value, step)
    if inexact and value > ZERO:
        units += 1
    with localcontext() as ctx:
        ctx.prec = _EXACT_PRECISION
        return (units * step).quantize(step)


def is_multiple_of(value: Decimal, step: Decimal) -> bool:
    """Czy ``value`` jest całkowitą wielokrotnością ``step``."""
    _check_step(step)
    return (value % step) == ZERO


def pct_of(amount: Decimal, pct: Decimal) -> Decimal:
    """``pct`` procent z ``amount`` (np. pct_of(1000, 2) == 20)."""
    return amount * pct / HUNDRED


def pct_change(current: Decimal, reference: Decimal) -> Decimal:
    """Zmiana procentowa ``current`` względem ``reference``; 0 gdy referencja <= 0."""
    if reference <= ZERO:
        return ZERO
    return (current - reference) / reference * HUNDRED
