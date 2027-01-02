"""Arytmetyka kwot: tylko ``Decimal``, nigdy ``float``.

Ceny, ilości i kwoty przechodzą przez :func:`to_decimal`, który odrzuca ``float``,
bo binarna reprezentacja zmiennoprzecinkowa zmienia wartości (0.1 + 0.2 != 0.3).
Zaokrąglenia do kroku ceny i ilości są zawsze jawne co do kierunku.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation

from aurex_bots.core.errors import PrecisionError, ValidationError

ZERO = Decimal(0)
ONE = Decimal(1)
HUNDRED = Decimal(100)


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


def _scaled(value: Decimal, exponent: int) -> int:
    """``value`` jako liczba całkowita jednostek ``10 ** exponent`` (dokładnie)."""
    sign, digits, own = value.as_tuple()
    shift: int = 10 ** (int(own) - exponent)
    scaled = int("".join(map(str, digits))) * shift
    return -scaled if sign else scaled


def _divide(value: Decimal, step: Decimal) -> tuple[int, int]:
    """Dokładne ``divmod(value, step)`` na liczbach całkowitych Pythona.

    ``Decimal`` zaokrągla wyniki do precyzji kontekstu, więc przy długich liczbach
    mógłby przeskoczyć granicę kroku. Liczby całkowite nie mają tego ograniczenia.
    """
    exponent = min(int(value.as_tuple().exponent), int(step.as_tuple().exponent))
    return divmod(_scaled(value, exponent), _scaled(step, exponent))


def _multiple(units: int, step: Decimal) -> Decimal:
    """``units * step`` bez zaokrągleń, z wykładnikiem ``step``."""
    _, digits, exponent = step.as_tuple()
    total = units * int("".join(map(str, digits)))
    sign = 1 if total < 0 else 0
    return Decimal((sign, tuple(map(int, str(abs(total)))), int(exponent)))


def floor_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Największa wielokrotność ``step`` nie większa niż ``value``."""
    _check_step(step)
    units, _ = _divide(value, step)
    return _multiple(units, step)


def ceil_to_step(value: Decimal, step: Decimal) -> Decimal:
    """Najmniejsza wielokrotność ``step`` nie mniejsza niż ``value``."""
    _check_step(step)
    units, remainder = _divide(value, step)
    return _multiple(units + 1 if remainder else units, step)


def is_multiple_of(value: Decimal, step: Decimal) -> bool:
    """Czy ``value`` jest całkowitą wielokrotnością ``step``."""
    _check_step(step)
    return _divide(value, step)[1] == 0


def pct_of(amount: Decimal, pct: Decimal) -> Decimal:
    """``pct`` procent z ``amount`` (np. pct_of(1000, 2) == 20)."""
    return amount * pct / HUNDRED


def pct_change(current: Decimal, reference: Decimal) -> Decimal:
    """Zmiana procentowa ``current`` względem ``reference``; 0 gdy referencja <= 0."""
    if reference <= ZERO:
        return ZERO
    return (current - reference) / reference * HUNDRED
