from __future__ import annotations

from collections.abc import Iterator

import pytest

from tests.unit.execution.helpers import OPENED


@pytest.fixture(autouse=True)
def _close_databases() -> Iterator[None]:
    yield
    for opened in OPENED:
        opened.close()
    OPENED.clear()
