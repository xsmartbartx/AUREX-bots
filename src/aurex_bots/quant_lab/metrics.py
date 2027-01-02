"""Miary wyniku i testy, czy wynik nie jest dziełem przypadku.

Statystyka działa na ``float``: tu nie ma kwot do zaksięgowania, tylko oszacowania.
Zwroty są dzienne. Rynek krypto działa codziennie, stąd domyślnie 365 dni w roku; giełda akcji
w USA ma ich średnio 252.
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from statistics import NormalDist

import numpy as np
from numpy.typing import NDArray

DAYS_PER_YEAR = 365
SESSIONS_PER_YEAR = 252
_EULER_GAMMA = 0.5772156649015329
_NORMAL = NormalDist()
FloatArray = NDArray[np.float64]


def returns_from_equity(equity: Sequence[float]) -> FloatArray:
    values = np.asarray(equity, dtype=np.float64)
    if len(values) < 2 or np.any(values <= 0):
        msg = "Potrzeba co najmniej dwóch dodatnich wartości kapitału"
        raise ValueError(msg)
    return values[1:] / values[:-1] - 1


def sharpe(returns: FloatArray) -> float:
    """Sharpe na jeden okres, bez stopy wolnej od ryzyka. Zero, gdy nic się nie działo."""
    deviation = float(np.std(returns, ddof=1))
    return float(np.mean(returns)) / deviation if deviation > 0 else 0.0


def annualised_sharpe(returns: FloatArray, *, days_per_year: int = DAYS_PER_YEAR) -> float:
    return sharpe(returns) * math.sqrt(days_per_year)


def max_drawdown(equity: Sequence[float]) -> float:
    """Największy spadek od szczytu jako ułamek dodatni (0,25 = 25%)."""
    values = np.asarray(equity, dtype=np.float64)
    return float(np.max(1 - values / np.maximum.accumulate(values)))


def expected_max_sharpe(trials: int, sharpe_variance: float) -> float:
    """Najwyższy Sharpe, jakiego należy się spodziewać po ``trials`` próbach bez przewagi."""
    if trials < 2:
        return 0.0
    first = _NORMAL.inv_cdf(1 - 1 / trials)
    second = _NORMAL.inv_cdf(1 - 1 / (trials * math.e))
    return math.sqrt(sharpe_variance) * ((1 - _EULER_GAMMA) * first + _EULER_GAMMA * second)


def probabilistic_sharpe(
    observed: float, benchmark: float, *, observations: int, skew: float, kurtosis: float
) -> float:
    """Prawdopodobieństwo, że prawdziwy Sharpe przekracza ``benchmark``.

    Sharpe na jeden okres; ``kurtosis`` zwykła (rozkład normalny ma 3).
    """
    if observations < 2:
        msg = "Potrzeba co najmniej dwóch obserwacji"
        raise ValueError(msg)
    variance = 1 - skew * observed + (kurtosis - 1) / 4 * observed**2
    if variance <= 0:
        msg = "Rozkład zwrotów jest zbyt skrajny dla tego przybliżenia"
        raise ValueError(msg)
    return _NORMAL.cdf((observed - benchmark) * math.sqrt(observations - 1) / math.sqrt(variance))


def deflated_sharpe(
    returns: FloatArray,
    trial_returns: Sequence[FloatArray],
    *,
    earlier_trials: int = 0,
    min_variance: float = 0.0,
) -> float:
    """Deflated Sharpe Ratio (Bailey, López de Prado 2014).

    ``trial_returns`` to zwroty wszystkich prób, także ocenianej. ``earlier_trials`` to próby z
    poprzednich badań: podnoszą liczbę szans na przypadkowy sukces, a rozrzut wyników bierzemy
    z prób obecnych. Bardzo podobne próby mają mały rozrzut, który zaniża próg; ``min_variance``
    to najmniejsza dopuszczalna wariancja, np. ``1 / (T - 1)`` z samego przypadku.
    """
    deviation = float(np.std(returns))
    if deviation == 0:
        return 0.0
    centred = (returns - np.mean(returns)) / deviation
    variance = max(min_variance, float(np.var([sharpe(r) for r in trial_returns], ddof=1)))
    return probabilistic_sharpe(
        sharpe(returns),
        expected_max_sharpe(len(trial_returns) + earlier_trials, variance),
        observations=len(returns),
        skew=float(np.mean(centred**3)),
        kurtosis=float(np.mean(centred**4)),
    )


def overfitting_probability(trial_returns: Sequence[FloatArray], *, blocks: int = 16) -> float:
    """PBO metodą CSCV (Bailey i in. 2015).

    Okres dzielimy na ``blocks`` części. Dla każdego podziału na dwie połowy wybieramy
    wariant najlepszy w pierwszej i sprawdzamy, czy w drugiej jest w gorszej połowie stawki.
    """
    if blocks < 2 or blocks % 2:
        msg = "Liczba bloków musi być parzysta i dodatnia"
        raise ValueError(msg)
    if len(trial_returns) < 2:
        msg = "PBO wymaga co najmniej dwóch wariantów"
        raise ValueError(msg)
    matrix = np.stack(trial_returns)
    size = matrix.shape[1] // blocks
    if size < 2:
        msg = "Za mało obserwacji na tyle bloków"
        raise ValueError(msg)
    # Nadmiarowe dni odcinamy z początku: najnowsze dane są ważniejsze.
    parts = matrix[:, -size * blocks :].reshape(len(trial_returns), blocks, size)
    sums = parts.sum(axis=2)
    squares = (parts**2).sum(axis=2)
    half = blocks // 2
    count = half * size

    def sharpes(chosen: tuple[int, ...]) -> FloatArray:
        index = list(chosen)
        mean = sums[:, index].sum(axis=1) / count
        variance = np.maximum(squares[:, index].sum(axis=1) / count - mean**2, 0)
        deviation = np.sqrt(variance)
        # Ta sama wartość progowa co zero: wariant bez transakcji ma tylko szum zaokrągleń.
        safe = np.where(deviation > 1e-12, deviation, 1.0)
        return np.asarray(np.where(deviation > 1e-12, mean / safe, 0.0), dtype=np.float64)

    everything = set(range(blocks))
    failures = 0
    total = 0
    for chosen in itertools.combinations(range(blocks), half):
        outside = sharpes(tuple(sorted(everything - set(chosen))))
        best = int(np.argmax(sharpes(chosen)))
        below = int(np.sum(outside < outside[best]))
        ties = int(np.sum(outside == outside[best])) - 1
        rank = 1 + below + ties / 2
        failures += rank / (len(trial_returns) + 1) <= 0.5
        total += 1
    return failures / total


def bootstrap_mean_interval(
    values: Sequence[float], *, samples: int, seed: int, confidence: float = 0.95
) -> tuple[float, float]:
    """Przedział ufności średniej z losowania ze zwracaniem (percentyle)."""
    data = np.asarray(values, dtype=np.float64)
    if len(data) < 2:
        msg = "Przedział ufności wymaga co najmniej dwóch wartości"
        raise ValueError(msg)
    generator = np.random.default_rng(seed)
    draws = generator.integers(0, len(data), size=(samples, len(data)))
    means = data[draws].mean(axis=1)
    tail = (1 - confidence) / 2
    low, high = np.quantile(means, [tail, 1 - tail])
    return float(low), float(high)


def bootstrap_cluster_mean_interval(
    clusters: Sequence[Sequence[float]], *, samples: int, seed: int, confidence: float = 0.95
) -> tuple[float, float]:
    """Przedział ufności średniej z losowania całych grup obserwacji, a nie pojedynczych.

    Dla obserwacji zależnych wewnątrz grupy, np. transakcji otwartych w tym samym miesiącu na
    monetach, które rosną i spadają razem.
    """
    sizes = np.asarray([len(c) for c in clusters], dtype=np.float64)
    if len(clusters) < 2 or np.any(sizes == 0):
        msg = "Przedział ufności wymaga co najmniej dwóch niepustych grup"
        raise ValueError(msg)
    totals = np.asarray([math.fsum(c) for c in clusters], dtype=np.float64)
    generator = np.random.default_rng(seed)
    draws = generator.integers(0, len(clusters), size=(samples, len(clusters)))
    means = totals[draws].sum(axis=1) / sizes[draws].sum(axis=1)
    tail = (1 - confidence) / 2
    low, high = np.quantile(means, [tail, 1 - tail])
    return float(low), float(high)


__all__ = [
    "DAYS_PER_YEAR",
    "SESSIONS_PER_YEAR",
    "FloatArray",
    "annualised_sharpe",
    "bootstrap_cluster_mean_interval",
    "bootstrap_mean_interval",
    "deflated_sharpe",
    "expected_max_sharpe",
    "max_drawdown",
    "overfitting_probability",
    "probabilistic_sharpe",
    "returns_from_equity",
    "sharpe",
]
