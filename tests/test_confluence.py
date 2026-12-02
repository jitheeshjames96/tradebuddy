"""End-to-end confluence tests across all 5 Indian indices + nearest-zone/target regression."""

import pandas as pd

from analysis.confluence import evaluate_confluence
from analysis.cvd import CVDAnalysis, compute_cvd
from analysis.market_structure import MarketStructureResult, analyze_market_structure
from analysis.option_chain import OptionChainMetrics, analyze_option_chain
from analysis.smc_blocks import OrderBlock, SMCAnalysis, analyze_smc_blocks
from analysis.support_resistance import SRAnalysis, analyze_support_resistance
from config import INDICES
from data.demo_data import generate_demo_ohlcv, generate_demo_option_chain


def test_end_to_end_all_indices_demo():
    for idx_key in INDICES:
        ltf_res = generate_demo_ohlcv(idx_key, timeframe="5m")
        htf_res = generate_demo_ohlcv(idx_key, timeframe="1h")
        daily_res = generate_demo_ohlcv(idx_key, timeframe="1d")
        spot = float(ltf_res.df["close"].iloc[-1])
        oc_res = generate_demo_option_chain(idx_key, spot_price=spot)

        ltf_struct = analyze_market_structure(ltf_res.df)
        htf_struct = analyze_market_structure(htf_res.df)
        sr = analyze_support_resistance(ltf_res.df, swings=ltf_struct.swings, daily_df=daily_res.df)
        smc = analyze_smc_blocks(ltf_res.df, structure_events=ltf_struct.events)
        cvd = compute_cvd(ltf_res.df)
        oc_m = analyze_option_chain(oc_res)
        conf = evaluate_confluence(spot, ltf_struct, htf_struct, sr, smc, cvd, oc_m)

        assert -100 <= conf.score <= 100
        assert len(conf.checklist) >= 5
        assert conf.option_plan != ""
        assert "Chart Structure & Zones" in conf.plain_english
        assert "Option Chain & PCR" in conf.plain_english


def test_1m_timeframe_supported():
    res_1m = generate_demo_ohlcv("NIFTY", timeframe="1m", bars=120)
    assert len(res_1m.df) == 120
    struct_1m = analyze_market_structure(res_1m.df)
    assert struct_1m.trend in ("BULLISH", "BEARISH", "NEUTRAL")


def test_nearest_entry_zone_target_and_div_gating():
    ts = pd.Timestamp("2026-12-02 10:45+05:30")
    spot = 25563.0
    ltf_s = MarketStructureResult(trend="BEARISH")
    htf_s = MarketStructureResult(trend="BEARISH")
    sr = SRAnalysis(spot=spot)
    # Near Bearish OB (25582-25623) vs distant Bearish OB (25943-25964) listed later
    smc = SMCAnalysis(
        order_blocks=[
            OrderBlock("BEARISH", 5, ts, 25582.0, 25623.0, 25602.5, status="FRESH"),
            OrderBlock("BEARISH", 15, ts, 25943.6, 25964.65, 25954.1, status="FRESH"),
        ]
    )
    cvd = CVDAnalysis(
        series=pd.DataFrame(),
        latest_delta=-5000.0,
        latest_cvd=-100000.0,
        cvd_trend="BEARISH",
        divergence="BULLISH_DIV",
        volume_available=True,
    )
    oc_m = OptionChainMetrics(
        spot_price=spot,
        atm_strike=25550.0,
        expiry="08-Dec-2026",
        total_ce_oi=2500000,
        total_pe_oi=1700000,
        total_ce_chg_oi=100000,
        total_pe_chg_oi=120000,
        pcr_oi=0.71,
        pcr_chg_oi=1.2,
        pcr_volume=0.9,
        near_atm_pcr_oi=1.35,
        max_pain=25800.0,
        atm_straddle_price=300.0,
        ce_iv_atm=13.0,
        pe_iv_atm=13.5,
        iv_skew=0.5,
        put_oi_walls=[(25000.0, 150000), (25500.0, 120000)],
        call_oi_walls=[(26000.0, 180000)],
    )
    conf = evaluate_confluence(spot, ltf_s, htf_s, sr, smc, cvd, oc_m, zone_tolerance_pct=0.15)
    # Must pick nearest zone 25582-25623 (NOT 25943-25964) and nearest Put wall target 25500 (NOT 25000)
    assert "25582.00" in conf.key_entry_zone
    assert conf.target_level == 25500.0
    assert conf.trade_plan is not None
    assert conf.trade_plan.action == "WAIT (PULLBACK)"
    assert conf.trade_plan.risk_reward is not None and conf.trade_plan.risk_reward >= 1.2
    # Must block immediate trigger because BULLISH_DIV conflicts with Bearish setup
    assert conf.trigger_ready is False
    assert "BULLISH_DIV" in conf.trigger_status_note


def test_counter_htf_blocked_without_choch():
    ts = pd.Timestamp("2026-12-02 10:45+05:30")
    spot = 25600.0
    ltf_s = MarketStructureResult(trend="BULLISH")
    htf_s = MarketStructureResult(trend="BEARISH")
    sr = SRAnalysis(spot=spot)
    smc = SMCAnalysis(
        order_blocks=[OrderBlock("BULLISH", 5, ts, 25590.0, 25610.0, 25600.0, status="FRESH")]
    )
    cvd = CVDAnalysis(series=pd.DataFrame(), latest_delta=1000.0, latest_cvd=5000.0, cvd_trend="BULLISH", divergence="NONE")
    conf = evaluate_confluence(spot, ltf_s, htf_s, sr, smc, cvd, None, zone_tolerance_pct=0.15)
    assert conf.trigger_ready is False
    assert "HTF" in conf.trigger_status_note
