"""Ta sama komenda co w obrazie, z innym zegarem. Atrapę podstawia sieć (compose.yaml), nie kod."""

from __future__ import annotations

import os
import sys
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from aurex_bots.cli.context import Context
from aurex_bots.cli.main import main

SHIFT = timedelta(seconds=float(os.environ["TRIAL_SHIFT"]))
CERTIFICATE = Path(os.environ["SSL_CERT_FILE"])


class ShiftedClock:
    def now(self) -> datetime:
        return datetime.now(UTC) + SHIFT


if __name__ == "__main__":
    # Certyfikat powstaje razem z atrapą. Hasło konsoli ustawia się wcześniej i bez sieci.
    while sys.argv[1] != "console" and not CERTIFICATE.exists():
        time.sleep(0.5)
    sys.exit(main(sys.argv[1:], Context(clock=ShiftedClock())))
