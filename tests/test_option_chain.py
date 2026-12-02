"""Unit tests for Option Chain PCR, Max Pain, and OI Wall analytics."""

import pandas as pd

from analysis.option_chain import analyze_option_chain, compute_max_pain
from data.base import OptionChainData
from data.nse_option_chain import NSEOptionChainProvider


def test_option_chain_pcr_and_max_pain():
    chain = pd.DataFrame(
        [
            {"strike": 24000.0, "ce_oi": 100000, "ce_chg_oi": 10000, "ce_vol": 50000, "ce_iv": 13.0, "ce_ltp": 250.0,
             "pe_oi": 300000, "pe_chg_oi": 80000, "pe_vol": 90000, "pe_iv": 14.0, "pe_ltp": 35.0},
            {"strike": 24100.0, "ce_oi": 150000, "ce_chg_oi": 20000, "ce_vol": 70000, "ce_iv": 12.8, "ce_ltp": 170.0,
             "pe_oi": 280000, "pe_chg_oi": 70000, "pe_vol": 85000, "pe_iv": 13.5, "pe_ltp": 65.0},
            {"strike": 24200.0, "ce_oi": 220000, "ce_chg_oi": 30000, "ce_vol": 110000, "ce_iv": 12.5, "ce_ltp": 110.0,
             "pe_oi": 240000, "pe_chg_oi": 50000, "pe_vol": 100000, "pe_iv": 13.1, "pe_ltp": 105.0},
            {"strike": 24300.0, "ce_oi": 350000, "ce_chg_oi": 60000, "ce_vol": 130000, "ce_iv": 12.9, "ce_ltp": 60.0,
             "pe_oi": 120000, "pe_chg_oi": 10000, "pe_vol": 45000, "pe_iv": 13.6, "pe_ltp": 175.0},
        ]
    )
    oc = OptionChainData(
        symbol="NIFTY",
        spot_price=24195.0,
        expiry="05-Dec-2026",
        available_expiries=["05-Dec-2026"],
        chain=chain,
        source="demo",
    )
    metrics = analyze_option_chain(oc)
    assert metrics.atm_strike == 24200.0
    assert metrics.pcr_oi == round(940000 / 820000, 2)
    assert metrics.call_oi_walls[0] == (24300.0, 350000)
    assert metrics.put_oi_walls[0] == (24000.0, 300000)
    assert metrics.max_pain == compute_max_pain(chain)
    assert metrics.atm_straddle_price == 215.0


def test_parse_nse_v3_payload():
    provider = NSEOptionChainProvider()
    payload = {
        "records": {
            "underlyingValue": 25600.7,
            "expiryDates": ["08-Dec-2026", "15-Dec-2026"],
            "data": [
                {
                    "strikePrice": 25600,
                    "expiryDates": "08-Dec-2026",
                    "CE": {"openInterest": 120000, "changeinOpenInterest": 15000, "totalTradedVolume": 45000, "impliedVolatility": 13.5, "lastPrice": 115.0},
                    "PE": {"openInterest": 180000, "changeinOpenInterest": 25000, "totalTradedVolume": 60000, "impliedVolatility": 14.1, "lastPrice": 110.0},
                }
            ],
        }
    }
    oc = provider._parse_nse_payload("NIFTY", payload, expiry="08-Dec-2026")
    assert oc.source == "nse_live"
    assert oc.spot_price == 25600.7
    assert len(oc.chain) == 1
    assert oc.chain.iloc[0]["pe_oi"] == 180000
