"""Position sizing, Indian F&O transaction cost estimator, and daily risk guardrails."""

from dataclasses import dataclass
from typing import Optional

from config import get_effective_lot_size


@dataclass
class RiskPlan:
    """Computed lot sizing, option risk, and transaction cost summary."""

    index_key: str
    lot_size: int
    recommended_lots: int
    quantity: int
    max_risk_inr: float
    spot_sl_points: float
    est_option_sl_points: float
    est_capital_required_inr: float
    est_roundtrip_charges_inr: float
    daily_pnl_inr: float
    daily_loss_limit_inr: float
    trading_halted: bool
    halt_reason: str = ""


def estimate_fno_charges(
    buy_price: float,
    sell_price: float,
    quantity: int,
    brokerage_per_order: float = 20.0,
) -> float:
    """Estimate round-trip Indian index option charges (Brokerage, STT, Exchange, SEBI, GST, Stamp)."""
    if quantity <= 0 or buy_price <= 0:
        return 0.0

    buy_val = buy_price * quantity
    sell_val = max(0.0, sell_price) * quantity
    turnover = buy_val + sell_val

    brokerage = brokerage_per_order * 2.0
    stt = sell_val * 0.001  # ~0.1% on option sell premium
    exchange_txn = turnover * 0.0003503  # NSE options txn charge
    sebi_fee = turnover * 0.000001
    stamp_duty = buy_val * 0.00003
    gst = 0.18 * (brokerage + exchange_txn + sebi_fee)
    return round(brokerage + stt + exchange_txn + sebi_fee + stamp_duty + gst, 2)


def compute_risk_plan(
    index_key: str,
    capital_inr: float,
    risk_per_trade_pct: float,
    daily_max_loss_pct: float,
    daily_pnl_inr: float,
    spot: float,
    invalidation_level: Optional[float],
    option_ltp: float,
    assumed_delta: float = 0.50,
    min_option_sl_pts: float = 12.0,
    expiry: Optional[str] = None,
) -> RiskPlan:
    """Calculate safe lot count and check daily drawdown guardrail."""
    lot_size = get_effective_lot_size(index_key, expiry=expiry)

    max_risk_inr = round(capital_inr * (risk_per_trade_pct / 100.0), 2)
    daily_loss_limit_inr = round(capital_inr * (daily_max_loss_pct / 100.0), 2)

    if invalidation_level is not None and spot > 0:
        spot_sl_pts = max(10.0, abs(spot - invalidation_level))
    else:
        spot_sl_pts = max(15.0, spot * 0.0025)

    est_option_sl = round(max(min_option_sl_pts, spot_sl_pts * assumed_delta), 2)
    risk_per_lot = est_option_sl * lot_size

    raw_lots = int(max_risk_inr // risk_per_lot) if risk_per_lot > 0 else 1
    recommended_lots = max(1, raw_lots)

    # Cap lots so option buying deployment stays within available capital
    if option_ltp > 0:
        max_affordable_lots = max(1, int(capital_inr // (option_ltp * lot_size)))
        recommended_lots = min(recommended_lots, max_affordable_lots)

    qty = recommended_lots * lot_size
    est_capital = round(max(0.0, option_ltp) * qty, 2)
    charges = estimate_fno_charges(option_ltp, option_ltp, qty)

    halted = daily_pnl_inr <= -daily_loss_limit_inr
    halt_reason = (
        f"Daily loss limit hit ({daily_pnl_inr:,.0f} <= -{daily_loss_limit_inr:,.0f}). "
        "Guardrail recommends stopping new trades for today."
        if halted
        else ""
    )

    return RiskPlan(
        index_key=index_key,
        lot_size=lot_size,
        recommended_lots=recommended_lots,
        quantity=qty,
        max_risk_inr=max_risk_inr,
        spot_sl_points=round(spot_sl_pts, 2),
        est_option_sl_points=est_option_sl,
        est_capital_required_inr=est_capital,
        est_roundtrip_charges_inr=charges,
        daily_pnl_inr=round(daily_pnl_inr, 2),
        daily_loss_limit_inr=daily_loss_limit_inr,
        trading_halted=halted,
        halt_reason=halt_reason,
    )
