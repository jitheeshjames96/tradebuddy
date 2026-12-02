"""Interactive TradingView-style Plotly charts with zero session gaps, crosshairs, and drawing tools."""

from typing import Dict, List, Optional

import numpy as np
import pandas as pd
import plotly.graph_objects as go
from plotly.subplots import make_subplots

from analysis.cvd import CVDAnalysis
from analysis.market_structure import MarketStructureResult
from analysis.option_chain import OptionChainMetrics
from analysis.smc_blocks import SMCAnalysis
from analysis.support_resistance import SRAnalysis
from data.base import OptionChainData

PLOTLY_CHART_CONFIG = {
    "scrollZoom": True,
    "displaylogo": False,
    "modeBarButtonsToAdd": [
        "drawline",
        "drawrect",
        "drawopenpath",
        "eraseshape",
    ],
}


def _slice_session_window(df: pd.DataFrame, window_mode: str) -> int:
    """Return starting bar index in df for the requested visible session window."""
    if df.empty or window_mode == "All Loaded Bars":
        return 0
    if window_mode == "Last 120 Bars":
        return max(0, len(df) - 120)

    unique_dates = pd.Series(df.index.date).unique()
    sessions = {
        "Today Only": 1,
        "Last 2 Sessions": 2,
        "Last 5 Sessions": 5,
    }.get(window_mode, 2)

    if len(unique_dates) <= sessions:
        return 0

    cutoff_date = unique_dates[-sessions]
    mask = df.index.date >= cutoff_date
    positions = np.flatnonzero(mask)
    return int(positions[0]) if len(positions) > 0 else 0


def create_master_chart(
    df: pd.DataFrame,
    title: str,
    structure: MarketStructureResult,
    sr: SRAnalysis,
    smc: SMCAnalysis,
    cvd: CVDAnalysis,
    oc_metrics: Optional[OptionChainMetrics] = None,
    show_options: Optional[Dict[str, bool]] = None,
    window_mode: str = "Last 2 Sessions",
) -> go.Figure:
    """Build gapless 2-row interactive chart: Price + ICT/SMC/S&R on Row 1, CVD + Delta on Row 2."""
    opts = show_options or {
        "swings": True,
        "structure_events": True,
        "fvg": True,
        "order_blocks": True,
        "breaker_blocks": True,
        "sr_levels": True,
        "oi_walls": True,
    }

    start_idx = _slice_session_window(df, window_mode)
    view_df = df.iloc[start_idx:].copy()
    n_bars = len(view_df)
    x_idx = np.arange(n_bars)
    ts_labels = [ts.strftime("%d %b %H:%M") for ts in view_df.index]
    ts_to_local = {ts: i for i, ts in enumerate(view_df.index)}

    def _to_local_x(ts: pd.Timestamp, fallback: int = 0) -> int:
        if ts in ts_to_local:
            return ts_to_local[ts]
        pos = int(view_df.index.searchsorted(ts))
        return max(fallback, min(n_bars - 1, pos))

    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.04,
        row_heights=[0.74, 0.26],
        subplot_titles=(title, "Cumulative Volume Delta (CVD) & Bar Delta"),
    )

    # Row 1: Candlesticks on gapless bar-index axis
    fig.add_trace(
        go.Candlestick(
            x=x_idx,
            open=view_df["open"],
            high=view_df["high"],
            low=view_df["low"],
            close=view_df["close"],
            name="Price",
            text=ts_labels,
            increasing_line_color="#26a69a",
            decreasing_line_color="#ef5350",
            increasing_fillcolor="#26a69a",
            decreasing_fillcolor="#ef5350",
        ),
        row=1,
        col=1,
    )

    # Invisible scatter for clean timestamp hover header across unified crosshair
    fig.add_trace(
        go.Scatter(
            x=x_idx,
            y=view_df["close"],
            mode="lines",
            line=dict(width=0),
            opacity=0,
            showlegend=False,
            customdata=ts_labels,
            hovertemplate="<b>%{customdata}</b><br>Close: %{y:.2f}<extra></extra>",
        ),
        row=1,
        col=1,
    )

    # Subtle vertical dividers at start of each new trading day
    dates = view_df.index.date
    for i in range(1, n_bars):
        if dates[i] != dates[i - 1]:
            fig.add_vline(
                x=i - 0.5,
                line_color="rgba(148, 163, 184, 0.22)",
                line_width=1,
                line_dash="dot",
            )

    x_end = max(0, n_bars - 1)
    vis_low = float(view_df["low"].min())
    vis_high = float(view_df["high"].max())
    cur_spot = float(view_df["close"].iloc[-1])
    vis_rng = max(vis_high - vis_low, cur_spot * 0.002)
    vis_pad = max(vis_rng * 0.20, vis_high * 0.003)

    zone_hover_x: List[float] = []
    zone_hover_y: List[float] = []
    zone_hover_text: List[str] = []

    def _dist_to_spot(lo: float, hi: float) -> float:
        if lo <= cur_spot <= hi:
            return 0.0
        return min(abs(cur_spot - lo), abs(cur_spot - hi))

    # Fair Value Gaps (FVG & IFVG) — show 3 nearest active/inverted zones to reduce clutter
    if opts.get("fvg", True):
        cand_fvgs = [
            f for f in smc.fvgs
            if f.status != "FILLED" and not (f.top < vis_low - vis_pad or f.bottom > vis_high + vis_pad)
        ]
        cand_fvgs.sort(key=lambda f: _dist_to_spot(f.bottom, f.top))
        for fvg in cand_fvgs[:3]:
            x0 = _to_local_x(fvg.timestamp, fallback=0)
            if fvg.status == "INVERTED":
                fill = "rgba(171, 71, 188, 0.16)"
                line_color = "rgba(186, 104, 200, 0.80)"
            elif fvg.direction == "BULLISH":
                fill = "rgba(38, 166, 154, 0.18)"
                line_color = "rgba(38, 166, 154, 0.80)"
            else:
                fill = "rgba(239, 83, 80, 0.18)"
                line_color = "rgba(239, 83, 80, 0.80)"

            fig.add_shape(
                type="rect",
                x0=x0,
                x1=x_end,
                y0=fvg.bottom,
                y1=fvg.top,
                fillcolor=fill,
                line=dict(color=line_color, width=1, dash="dot"),
                row=1,
                col=1,
            )
            zone_hover_x.append((x0 + x_end) / 2)
            zone_hover_y.append(fvg.ce)
            zone_hover_text.append(
                f"{fvg.direction} {'IFVG' if fvg.status == 'INVERTED' else 'FVG'} ({fvg.status})<br>"
                f"Range: {fvg.bottom:.2f} – {fvg.top:.2f}<br>50% CE: {fvg.ce:.2f}"
            )

    # Order Blocks (Fresh / Tested) — show 3 nearest active OBs
    if opts.get("order_blocks", True):
        cand_obs = [
            ob for ob in smc.active_order_blocks
            if not (ob.top < vis_low - vis_pad or ob.bottom > vis_high + vis_pad)
        ]
        cand_obs.sort(key=lambda ob: _dist_to_spot(ob.bottom, ob.top))
        for ob in cand_obs[:3]:
            x0 = _to_local_x(ob.timestamp, fallback=0)
            fill = "rgba(41, 182, 246, 0.15)" if ob.direction == "BULLISH" else "rgba(255, 167, 38, 0.14)"
            border = "#29b6f6" if ob.direction == "BULLISH" else "#ffa726"
            fig.add_shape(
                type="rect",
                x0=x0,
                x1=x_end,
                y0=ob.bottom,
                y1=ob.top,
                fillcolor=fill,
                line=dict(color=border, width=1.2, dash="dash"),
                row=1,
                col=1,
            )
            fig.add_annotation(
                x=x_end,
                y=ob.midpoint,
                text=f"{'Bull' if ob.direction == 'BULLISH' else 'Bear'} OB",
                showarrow=False,
                xanchor="left",
                font=dict(size=10, color=border),
                row=1,
                col=1,
            )
            zone_hover_x.append((x0 + x_end) / 2)
            zone_hover_y.append(ob.midpoint)
            zone_hover_text.append(
                f"{ob.direction} Order Block ({ob.status})<br>"
                f"Zone: {ob.bottom:.2f} – {ob.top:.2f}<br>Trigger: {ob.reason}"
            )

    # Breaker Blocks (Active / Tested) — show 2 nearest active Breakers
    if opts.get("breaker_blocks", True):
        cand_bbs = [
            bb for bb in smc.active_breaker_blocks
            if not (bb.top < vis_low - vis_pad or bb.bottom > vis_high + vis_pad)
        ]
        cand_bbs.sort(key=lambda bb: _dist_to_spot(bb.bottom, bb.top))
        for bb in cand_bbs[:2]:
            x0 = _to_local_x(bb.broken_timestamp, fallback=0)
            fill = "rgba(186, 104, 200, 0.18)" if bb.direction == "BULLISH" else "rgba(255, 213, 79, 0.16)"
            border = "#ce93d8" if bb.direction == "BULLISH" else "#ffd54f"
            fig.add_shape(
                type="rect",
                x0=x0,
                x1=x_end,
                y0=bb.bottom,
                y1=bb.top,
                fillcolor=fill,
                line=dict(color=border, width=1.5),
                row=1,
                col=1,
            )
            fig.add_annotation(
                x=x_end,
                y=bb.midpoint,
                text=f"{'Bull' if bb.direction == 'BULLISH' else 'Bear'} BB",
                showarrow=False,
                xanchor="left",
                font=dict(size=10, color=border),
                row=1,
                col=1,
            )
            zone_hover_x.append((x0 + x_end) / 2)
            zone_hover_y.append(bb.midpoint)
            zone_hover_text.append(
                f"{bb.direction} Breaker Block ({bb.status})<br>"
                f"Zone: {bb.bottom:.2f} – {bb.top:.2f}"
            )

    if zone_hover_x:
        fig.add_trace(
            go.Scatter(
                x=zone_hover_x,
                y=zone_hover_y,
                mode="markers",
                marker=dict(size=9, opacity=0.05, color="#ffffff"),
                text=zone_hover_text,
                hovertemplate="%{text}<extra></extra>",
                name="SMC Zone Info",
            ),
            row=1,
            col=1,
        )

    # Swing Points within visible window
    if opts.get("swings", True) and structure.swings:
        vis_swings = [s for s in structure.swings if s.index >= start_idx]
        high_swings = [s for s in vis_swings if s.kind == "HIGH"]
        low_swings = [s for s in vis_swings if s.kind == "LOW"]
        if high_swings:
            fig.add_trace(
                go.Scatter(
                    x=[s.index - start_idx for s in high_swings],
                    y=[s.price for s in high_swings],
                    mode="markers+text",
                    text=[s.label for s in high_swings],
                    textposition="top center",
                    marker=dict(size=7, color="#ef9a9a", symbol="triangle-down"),
                    textfont=dict(size=9, color="#ef9a9a"),
                    name="Swing Highs",
                ),
                row=1,
                col=1,
            )
        if low_swings:
            fig.add_trace(
                go.Scatter(
                    x=[s.index - start_idx for s in low_swings],
                    y=[s.price for s in low_swings],
                    mode="markers+text",
                    text=[s.label for s in low_swings],
                    textposition="bottom center",
                    marker=dict(size=7, color="#80cbc4", symbol="triangle-up"),
                    textfont=dict(size=9, color="#80cbc4"),
                    name="Swing Lows",
                ),
                row=1,
                col=1,
            )

    # BOS / CHoCH break lines inside visible window
    if opts.get("structure_events", True):
        for ev in structure.events:
            if ev.index < start_idx:
                continue
            x0 = max(0, _to_local_x(ev.broken_timestamp, fallback=0))
            x1 = ev.index - start_idx
            color = "#00e676" if ev.direction == "BULLISH" else "#ff5252"
            fig.add_shape(
                type="line",
                x0=x0,
                x1=x1,
                y0=ev.broken_level,
                y1=ev.broken_level,
                line=dict(color=color, width=1.6, dash="dot"),
                row=1,
                col=1,
            )
            fig.add_annotation(
                x=(x0 + x1) / 2,
                y=ev.broken_level,
                text=f"{ev.event_type} ({ev.broken_level:.1f})",
                showarrow=False,
                yshift=10 if ev.direction == "BULLISH" else -10,
                font=dict(size=9, color=color),
                row=1,
                col=1,
            )

    # Key S/R Levels (only draw if within visible price window + padding so candles stay zoomed in)
    if opts.get("sr_levels", True):
        key_map = [
            ("PDH", sr.pdh, "#ff8a65", "dash"),
            ("PDL", sr.pdl, "#4db6ac", "dash"),
            ("PWH", sr.pwh, "#e57373", "longdash"),
            ("PWL", sr.pwl, "#81c784", "longdash"),
            ("ORH", sr.orh, "#ffd54f", "dot"),
            ("ORL", sr.orl, "#90caf9", "dot"),
        ]
        for label, price, color, dash in key_map:
            if price is not None and (vis_low - vis_pad) <= price <= (vis_high + vis_pad):
                fig.add_hline(
                    y=price,
                    line_color=color,
                    line_width=1.1,
                    line_dash=dash,
                    annotation_text=f"{label} {price:.1f}",
                    annotation_position="top left",
                    annotation_font=dict(size=10, color=color),
                    row=1,
                    col=1,
                )

    # Top OI Walls from Option Chain
    if opts.get("oi_walls", True) and oc_metrics is not None:
        if oc_metrics.call_oi_walls:
            top_ce_strike, top_ce_oi = oc_metrics.call_oi_walls[0]
            if (vis_low - vis_pad) <= top_ce_strike <= (vis_high + vis_pad):
                fig.add_hline(
                    y=top_ce_strike,
                    line_color="#ff1744",
                    line_width=1.6,
                    line_dash="dashdot",
                    annotation_text=f"CE OI Wall {top_ce_strike:.0f} ({top_ce_oi/1e5:.1f}L)",
                    annotation_position="bottom left",
                    annotation_font=dict(size=10, color="#ff8a80"),
                    row=1,
                    col=1,
                )
        if oc_metrics.put_oi_walls:
            top_pe_strike, top_pe_oi = oc_metrics.put_oi_walls[0]
            if (vis_low - vis_pad) <= top_pe_strike <= (vis_high + vis_pad):
                fig.add_hline(
                    y=top_pe_strike,
                    line_color="#00e676",
                    line_width=1.6,
                    line_dash="dashdot",
                    annotation_text=f"PE OI Wall {top_pe_strike:.0f} ({top_pe_oi/1e5:.1f}L)",
                    annotation_position="top left",
                    annotation_font=dict(size=10, color="#b9f6ca"),
                    row=1,
                    col=1,
                )

    # Row 2: CVD & Delta on matching gapless axis
    if not cvd.series.empty:
        view_cvd = cvd.series.iloc[start_idx:]
        delta_colors = ["#26a69a" if d >= 0 else "#ef5350" for d in view_cvd["delta"]]
        fig.add_trace(
            go.Bar(
                x=x_idx,
                y=view_cvd["delta"],
                marker_color=delta_colors,
                opacity=0.45,
                customdata=ts_labels,
                hovertemplate="%{customdata}<br>Bar Delta: %{y:,.0f}<extra></extra>",
                name="Bar Delta",
            ),
            row=2,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_idx,
                y=view_cvd["cvd"],
                mode="lines",
                line=dict(color="#29b6f6", width=2),
                customdata=ts_labels,
                hovertemplate="%{customdata}<br>CVD: %{y:,.0f}<extra></extra>",
                name="CVD",
            ),
            row=2,
            col=1,
        )
        fig.add_trace(
            go.Scatter(
                x=x_idx,
                y=view_cvd["cvd_ema"],
                mode="lines",
                line=dict(color="#ffa726", width=1.3, dash="dot"),
                customdata=ts_labels,
                hovertemplate="%{customdata}<br>CVD EMA: %{y:,.0f}<extra></extra>",
                name="CVD EMA",
            ),
            row=2,
            col=1,
        )

    # Crisp tick labels along gapless x-axis
    tick_step = max(1, n_bars // 10)
    tick_vals = list(range(0, n_bars, tick_step))
    tick_text = [ts_labels[i] for i in tick_vals]

    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        height=620,
        dragmode="pan",
        margin=dict(l=12, r=80, t=48, b=20),
        xaxis_rangeslider_visible=False,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="right", x=1),
        hovermode="x unified",
        newshape=dict(line_color="#ffd54f", line_width=1.5),
    )

    spike_cfg = dict(
        showspikes=True,
        spikemode="across",
        spikesnap="cursor",
        spikecolor="rgba(255,255,255,0.35)",
        spikethickness=1,
        spikedash="dot",
    )
    fig.update_xaxes(
        tickmode="array",
        tickvals=tick_vals,
        ticktext=tick_text,
        gridcolor="rgba(148, 163, 184, 0.12)",
        range=[-0.5, x_end + max(3, int(n_bars * 0.05))],
        **spike_cfg,
    )
    fig.update_yaxes(
        side="right",
        gridcolor="rgba(148, 163, 184, 0.12)",
        **spike_cfg,
    )
    fig.update_yaxes(
        range=[vis_low - vis_rng * 0.08, vis_high + vis_rng * 0.08],
        row=1,
        col=1,
    )
    return fig


def create_oi_chart(oc: OptionChainData, metrics: OptionChainMetrics) -> go.Figure:
    """Create Strike-wise Call vs Put Open Interest bar chart centered near ATM."""
    df = oc.chain.copy()
    atm_idx = int((df["strike"] - metrics.atm_strike).abs().idxmin())
    lo = max(0, atm_idx - 10)
    hi = min(len(df), atm_idx + 11)
    view = df.iloc[lo:hi]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=view["strike"].astype(str),
            y=view["ce_oi"],
            name="Call OI (Resistance)",
            marker_color="#ef5350",
        )
    )
    fig.add_trace(
        go.Bar(
            x=view["strike"].astype(str),
            y=view["pe_oi"],
            name="Put OI (Support)",
            marker_color="#26a69a",
        )
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        barmode="group",
        height=380,
        title=f"{oc.symbol} Open Interest Distribution (ATM: {metrics.atm_strike:.0f} | Max Pain: {metrics.max_pain:.0f})",
        xaxis_title="Strike",
        yaxis_title="Open Interest",
        margin=dict(l=12, r=12, t=42, b=20),
    )
    return fig


def create_chg_oi_chart(oc: OptionChainData, metrics: OptionChainMetrics) -> go.Figure:
    """Create Strike-wise Change in OI chart to spot intraday Call/Put writing."""
    df = oc.chain.copy()
    atm_idx = int((df["strike"] - metrics.atm_strike).abs().idxmin())
    lo = max(0, atm_idx - 10)
    hi = min(len(df), atm_idx + 11)
    view = df.iloc[lo:hi]

    fig = go.Figure()
    fig.add_trace(
        go.Bar(
            x=view["strike"].astype(str),
            y=view["ce_chg_oi"],
            name="Call Chg OI",
            marker_color="#ff7043",
        )
    )
    fig.add_trace(
        go.Bar(
            x=view["strike"].astype(str),
            y=view["pe_chg_oi"],
            name="Put Chg OI",
            marker_color="#66bb6a",
        )
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        barmode="group",
        height=380,
        title=f"{oc.symbol} Intraday Change in OI (PE Chg: {metrics.total_pe_chg_oi:+,} | CE Chg: {metrics.total_ce_chg_oi:+,})",
        xaxis_title="Strike",
        yaxis_title="Change in OI",
        margin=dict(l=12, r=12, t=42, b=20),
    )
    return fig


def create_equity_chart(equity_df: pd.DataFrame) -> go.Figure:
    """Plot cumulative backtest points and drawdown curve."""
    fig = make_subplots(
        rows=2,
        cols=1,
        shared_xaxes=True,
        vertical_spacing=0.06,
        row_heights=[0.7, 0.3],
        subplot_titles=("Walk-Forward Equity Curve (Net Index Points)", "Drawdown (Points)"),
    )
    fig.add_trace(
        go.Scatter(
            x=equity_df["timestamp"],
            y=equity_df["cum_points"],
            mode="lines+markers",
            line=dict(color="#26a69a", width=2),
            marker=dict(size=4),
            name="Cumulative Points",
        ),
        row=1,
        col=1,
    )
    fig.add_trace(
        go.Scatter(
            x=equity_df["timestamp"],
            y=equity_df["drawdown_points"],
            mode="lines",
            fill="tozeroy",
            line=dict(color="#ef5350", width=1.5),
            fillcolor="rgba(239, 83, 80, 0.22)",
            name="Drawdown",
        ),
        row=2,
        col=1,
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        height=440,
        margin=dict(l=12, r=12, t=42, b=20),
        hovermode="x unified",
    )
    return fig


def create_oi_history_chart(history_df: pd.DataFrame, index_key: str) -> go.Figure:
    """Plot saved intraday Spot vs Near-ATM PCR & Total PCR evolution."""
    fig = make_subplots(specs=[[{"secondary_y": True}]])
    fig.add_trace(
        go.Scatter(
            x=history_df["captured_at"],
            y=history_df["near_atm_pcr"],
            mode="lines+markers",
            name="Near-ATM PCR",
            line=dict(color="#26a69a", width=2),
        ),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=history_df["captured_at"],
            y=history_df["pcr_oi"],
            mode="lines",
            name="Total PCR",
            line=dict(color="#29b6f6", width=1.5, dash="dot"),
        ),
        secondary_y=False,
    )
    fig.add_trace(
        go.Scatter(
            x=history_df["captured_at"],
            y=history_df["spot_price"],
            mode="lines",
            name="Spot Price",
            line=dict(color="#ffd54f", width=1.8),
        ),
        secondary_y=True,
    )
    fig.update_layout(
        template="plotly_dark",
        paper_bgcolor="#0e1117",
        plot_bgcolor="#0e1117",
        height=360,
        title=f"{index_key} Saved Intraday PCR vs Spot History",
        margin=dict(l=12, r=12, t=42, b=20),
        hovermode="x unified",
    )
    fig.update_yaxes(title_text="PCR", secondary_y=False)
    fig.update_yaxes(title_text="Spot Price", secondary_y=True)
    return fig
