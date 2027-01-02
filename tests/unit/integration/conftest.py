from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from aurex_bots.core import load_fee_schedule

ROOT = Path(__file__).resolve().parents[3]
FIXTURES = ROOT / "tests" / "fixtures" / "kraken"
FEES = load_fee_schedule(ROOT / "config" / "fees" / "kraken-spot.yaml")


def load(name: str) -> Any:
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


@pytest.fixture
def fixtures_dir() -> Path:
    return FIXTURES
