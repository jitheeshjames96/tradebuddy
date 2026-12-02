"""Unit tests for constituent stock movers across all 5 Indian indices."""

from analysis.movers import fetch_index_movers
from config import INDICES


def test_movers_all_indices_demo():
    for idx_key in INDICES:
        res = fetch_index_movers(idx_key, demo_mode=True)
        assert res.index_key == idx_key
        assert not res.all_movers.empty
        assert res.advancing + res.declining <= len(res.all_movers)
        assert len(res.bullish_movers) <= 5
        assert len(res.bearish_movers) <= 5


def test_midcpnifty_uses_midcap_select_ticker():
    assert INDICES["MIDCPNIFTY"].yahoo_symbol == "NIFTY_MID_SELECT.NS"
