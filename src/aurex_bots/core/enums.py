"""Słowniki domeny. Wartości są stabilne, bo trafiają do bazy, logów i API."""

from __future__ import annotations

from enum import IntEnum, StrEnum


class InstrumentType(StrEnum):
    SPOT = "spot"
    PERPETUAL = "perpetual"
    FUTURE = "future"
    EQUITY = "equity"
    ETF = "etf"


class InstrumentStatus(StrEnum):
    ACTIVE = "active"
    HALTED = "halted"
    DELISTED = "delisted"


class Direction(StrEnum):
    """Kierunek pozycji."""

    LONG = "long"
    SHORT = "short"


class OrderSide(StrEnum):
    BUY = "buy"
    SELL = "sell"


class Liquidity(StrEnum):
    """Strona płynności wykonania: taker zdejmuje zlecenia z arkusza, maker je dodaje."""

    TAKER = "taker"
    MAKER = "maker"


class IntentAction(StrEnum):
    """Czy intencja otwiera/powiększa pozycję, czy ją zmniejsza/zamyka."""

    OPEN = "open"
    CLOSE = "close"


class OrderType(StrEnum):
    LIMIT = "limit"
    STOP_MARKET = "stop_market"


class TimeInForce(StrEnum):
    GTC = "gtc"
    IOC = "ioc"


class OrderStatus(StrEnum):
    PENDING_APPROVAL = "pending_approval"  # tryb L1: czeka na decyzję właściciela
    SUBMITTED = "submitted"
    ACCEPTED = "accepted"
    PARTIALLY_FILLED = "partially_filled"
    FILLED = "filled"
    CANCELED = "canceled"
    REJECTED = "rejected"
    EXPIRED = "expired"


class BotMode(StrEnum):
    """Poziom automatyzacji."""

    L0 = "L0"  # tylko alerty
    L1 = "L1"  # bot proponuje, właściciel zatwierdza każde zlecenie
    L2 = "L2"  # automat w limitach
    L3 = "L3"  # portfel botów z alokatorem kapitału


class Lifecycle(StrEnum):
    """Etap cyklu życia bota (bramki B1-B4)."""

    DRAFT = "draft"
    BACKTEST = "backtest"
    PAPER = "paper"
    PILOT = "pilot"
    LIVE = "live"
    PAUSED = "paused"
    RETIRED = "retired"


class SourceStatus(StrEnum):
    """Status źródła sygnałów."""

    QUARANTINE = "quarantine"
    OBSERVED = "observed"
    APPROVED = "approved"
    SUSPENDED = "suspended"


class ParseStatus(StrEnum):
    VALID = "valid"
    AMBIGUOUS = "ambiguous"
    INVALID = "invalid"


class RiskOutcome(StrEnum):
    ACCEPTED = "accepted"
    REDUCED = "reduced"
    REJECTED = "rejected"


class KillSwitchLevel(IntEnum):
    """Trzy poziomy kill switcha; wyższy poziom zawiera niższe."""

    NONE = 0
    PAUSE_BOT = 1  # bot nie otwiera nowych pozycji
    PAUSE_ACCOUNT = 2  # wszystkie boty wstrzymane, otwarte zlecenia anulowane
    FLATTEN = 3  # wszystkie pozycje zamknięte, handel zablokowany


class Initiator(StrEnum):
    """Kto uruchamia akcję na kill switchu."""

    USER_CONSOLE = "user_console"
    USER_AUREX_WIDGET = "user_aurex_widget"
    USER_TELEGRAM = "user_telegram"
    RISK_ENGINE = "risk_engine"
    WATCHDOG = "watchdog"


class Severity(StrEnum):
    """Poziomy logów ze schematu repozytorium."""

    INFO = "INFO"
    WARN = "WARN"
    ERROR = "ERROR"
    SECURITY = "SECURITY"
