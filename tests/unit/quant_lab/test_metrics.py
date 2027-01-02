from __future__ import annotations

import math

import numpy as np
import pytest

from aurex_bots.quant_lab import metrics as m


def test_returns_and_drawdown() -> None:
    assert m.returns_from_equity([100, 110, 99]) == pytest.approx([0.1, -0.1])
    assert m.max_drawdown([100, 120, 90, 130, 117]) == pytest.approx(0.25)
    assert m.max_drawdown([1, 2, 3]) == 0


@pytest.mark.parametrize("equity", [[100], [100, 0]])
def test_returns_reject_bad_equity(equity: list[float]) -> None:
    with pytest.raises(ValueError, match="kapitału"):
        m.returns_from_equity(equity)


def test_sharpe_by_hand() -> None:
    returns = np.array([0.01, 0.03])
    # średnia 0,02, odchylenie próby 0,01·√2
    assert m.sharpe(returns) == pytest.approx(math.sqrt(2))
    assert m.annualised_sharpe(returns) == pytest.approx(math.sqrt(2 * 365))
    assert m.sharpe(np.zeros(5)) == 0


def test_deflated_sharpe_matches_published_example() -> None:
    """Przykład z pracy Baileya i Lópeza de Prado (2014): 100 prób, Sharpe roczny 2,5."""
    benchmark = m.expected_max_sharpe(100, 0.5 / 250)
    assert benchmark == pytest.approx(0.1132, abs=1e-4)
    probability = m.probabilistic_sharpe(
        2.5 / math.sqrt(250), benchmark, observations=1250, skew=-3, kurtosis=10
    )
    assert probability == pytest.approx(0.9004, abs=1e-4)


def test_deflated_sharpe_penalises_number_of_trials() -> None:
    rng = np.random.default_rng(7)
    trials = [rng.normal(0.0005, 0.01, 2000) for _ in range(9)]
    best = max(trials, key=m.sharpe)
    alone = m.probabilistic_sharpe(m.sharpe(best), 0, observations=2000, skew=0, kurtosis=3)
    assert m.deflated_sharpe(best, trials) < alone
    assert m.deflated_sharpe(np.zeros(10), [np.zeros(10), np.zeros(10)]) == 0


def test_probabilistic_sharpe_guards() -> None:
    with pytest.raises(ValueError, match="obserwacji"):
        m.probabilistic_sharpe(1, 0, observations=1, skew=0, kurtosis=3)
    with pytest.raises(ValueError, match="skrajny"):
        m.probabilistic_sharpe(1, 0, observations=10, skew=5, kurtosis=3)
    assert m.expected_max_sharpe(1, 1.0) == 0


def test_overfitting_probability_low_for_real_edge() -> None:
    rng = np.random.default_rng(1)
    noise = [rng.normal(0, 0.01, 1600) for _ in range(8)]
    edge = rng.normal(0.003, 0.01, 1600)
    assert m.overfitting_probability([*noise, edge], blocks=8) == 0


def test_overfitting_probability_high_when_winner_only_fits_one_half() -> None:
    """Każdy wariant zarabia w innych blokach i traci w pozostałych."""
    rng = np.random.default_rng(2)
    trials = []
    for good in range(8):
        returns = rng.normal(-0.001, 0.001, 800)
        returns[good * 100 : (good + 1) * 100] += 0.02
        trials.append(returns)
    assert m.overfitting_probability(trials, blocks=8) == 1


def test_overfitting_probability_counts_ties_as_middle() -> None:
    same = np.random.default_rng(3).normal(0, 1, 64)
    assert m.overfitting_probability([same, same, same], blocks=4) == 1  # mediana = nie lepszy
    assert m.overfitting_probability([np.zeros(64), np.zeros(64)], blocks=4) == 1


@pytest.mark.parametrize(
    ("trials", "blocks", "match"),
    [(2, 3, "parzysta"), (1, 4, "dwóch wariantów"), (2, 64, "Za mało")],
)
def test_overfitting_probability_guards(trials: int, blocks: int, match: str) -> None:
    with pytest.raises(ValueError, match=match):
        m.overfitting_probability([np.zeros(64)] * trials, blocks=blocks)


def test_bootstrap_interval_is_reproducible_and_covers_mean() -> None:
    values = [1.0, -1.0, 2.0, 0.5, -0.5, 3.0]
    low, high = m.bootstrap_mean_interval(values, samples=5000, seed=1)
    assert low < np.mean(values) < high
    assert (low, high) == m.bootstrap_mean_interval(values, samples=5000, seed=1)
    with pytest.raises(ValueError, match="co najmniej dwóch"):
        m.bootstrap_mean_interval([1.0], samples=10, seed=1)


def test_earlier_trials_make_the_deflated_sharpe_stricter() -> None:
    rng = np.random.default_rng(7)
    trials = [rng.normal(0.0005 * n, 0.01, 1000) for n in range(4)]
    alone = m.deflated_sharpe(trials[3], trials)
    assert m.deflated_sharpe(trials[3], trials, earlier_trials=0) == alone
    assert m.deflated_sharpe(trials[3], trials, earlier_trials=9) < alone


def test_similar_trials_do_not_lower_the_hurdle() -> None:
    returns = np.random.default_rng(7).normal(0.0006, 0.01, 2000)
    alike = [returns, returns * 1.01]
    loose = m.deflated_sharpe(returns, alike, earlier_trials=98)
    strict = m.deflated_sharpe(returns, alike, earlier_trials=98, min_variance=1 / 1999)
    assert strict < loose - 0.2
    # Próby bardziej rozrzucone niż przypadek mają próg z własnego rozrzutu.
    spread = [returns, -returns]
    assert m.deflated_sharpe(returns, spread, min_variance=1e-9) == m.deflated_sharpe(
        returns, spread
    )


def test_cluster_bootstrap_sees_dependence_inside_a_month() -> None:
    # Te same 40 wyników: raz jako niezależne, raz jako 4 miesiące po 10 jednakowych.
    clusters = [[1.0] * 10, [-1.0] * 10, [2.0] * 10, [0.0] * 10]
    values = [v for c in clusters for v in c]
    low, high = m.bootstrap_cluster_mean_interval(clusters, samples=5000, seed=1)
    narrow = m.bootstrap_mean_interval(values, samples=5000, seed=1)
    assert low < 0.5 < high
    assert high - low > 2 * (narrow[1] - narrow[0])
    assert (low, high) == m.bootstrap_cluster_mean_interval(clusters, samples=5000, seed=1)


def test_cluster_bootstrap_weights_months_by_their_size() -> None:
    low, high = m.bootstrap_cluster_mean_interval([[1.0], [0.0] * 9], samples=2000, seed=1)
    # Możliwe losowania: 1, 1/10 i 0; średnia liczona po transakcjach, nie po miesiącach.
    assert (low, high) == (0.0, 1.0)
    for bad in ([[1.0]], [[1.0], []]):
        with pytest.raises(ValueError, match="dwóch niepustych"):
            m.bootstrap_cluster_mean_interval(bad, samples=10, seed=1)
