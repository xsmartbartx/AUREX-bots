from aurex_bots.core.types import make_instrument_id, new_id, split_instrument_id


def test_instrument_id_round_trip() -> None:
    iid = make_instrument_id("BTCUSDT-PERP", "OKX")
    assert iid == "BTCUSDT-PERP.OKX"
    assert split_instrument_id(iid) == ("BTCUSDT-PERP", "OKX")


def test_new_id_is_prefixed_and_unique() -> None:
    first, second = new_id("dec"), new_id("dec")
    assert first.startswith("dec-")
    assert first != second
