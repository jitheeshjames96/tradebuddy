"""Unit tests for official NSE allIndices, gainers/losers, and OI spurts parsers."""

from data.nse_market_data import (
    parse_all_indices_payload,
    parse_oi_spurts_payload,
    parse_variation_rows,
)


def test_parse_all_indices_payload():
    payload = {
        "data": [
            {
                "index": "NIFTY 50",
                "last": 25604.75,
                "open": 25800.7,
                "high": 25813.85,
                "low": 25546.9,
                "previousClose": 25893.25,
                "percentChange": -1.11,
                "advances": 6,
                "declines": 44,
                "unchanged": 0,
            },
            {
                "index": "INDIA VIX",
                "last": 16.12,
                "percentChange": 2.18,
            },
        ]
    }
    ov = parse_all_indices_payload(payload)
    assert ov.india_vix == 16.12
    assert ov.india_vix_chg_pct == 2.18
    assert "NIFTY" in ov.indices
    assert ov.indices["NIFTY"].advances == 6
    assert ov.indices["NIFTY"].declines == 44


def test_parse_variation_and_oi_spurts():
    vdf = parse_variation_rows(
        [
            {
                "symbol": "ADANIPORTS",
                "open_price": 1869,
                "high_price": 1904.6,
                "low_price": 1868.9,
                "ltp": 1902.8,
                "perChange": 1.88,
                "trade_quantity": "14.25 L",
                "turnover": "269.74 Cr",
            }
        ]
    )
    assert vdf.iloc[0]["Stock"] == "ADANIPORTS"
    assert vdf.iloc[0]["Chg %"] == 1.88

    odf = parse_oi_spurts_payload(
        {"data": [{"symbol": "TCS", "latestOI": 50000, "prevOI": 30000, "changeInOI": 20000, "avgInOI": 66.67, "volume": 120000}]}
    )
    assert odf.iloc[0]["Symbol"] == "TCS"
    assert odf.iloc[0]["OI Spurt %"] == 66.67
