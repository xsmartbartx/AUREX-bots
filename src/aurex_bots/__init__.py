"""AUREX Bots: boty tradingowe z niezależnym silnikiem ryzyka.

Warstwy (ADR-0001, ADR-B06):

- ``core``: modele domeny, kwoty dziesiętne, czas UTC, błędy. Nie zależy od niczego.
- ``risk``: deterministyczny silnik ryzyka i kill switch. Zależy tylko od ``core``.
- ``platform``: logowanie i inne usługi wspólne.
"""

__version__ = "0.1.0"
