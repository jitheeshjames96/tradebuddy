# Indian Indices Options Trading Setup (SMC + OI + PCR + CVD)

A local Python + Streamlit analytical dashboard tailored for Indian index options (**NIFTY 50, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX**).

## Features Included
- **Market Structure**: Swing Highs/Lows (`HH`, `HL`, `LH`, `LL`), **BOS** (Break of Structure), **CHoCH** (Change of Character), **EQH/EQL** liquidity pools, and wick **Liquidity Sweeps**.
- **Key Support & Resistance**: **PDH / PDL / PDC**, **PWH / PWL**, **09:15 IST Opening Range (ORB)**, **Floor Pivots (PP, R1–R2, S1–S2)**, and **Swing Clusters**.
- **ICT / Smart Money Concepts**:
  - **Fair Value Gaps (FVG)** & **Inversion FVGs (IFVG)** with live mitigation tracking (`UNMITIGATED`, `PARTIAL`, `FILLED`, `INVERTED`).
  - **Order Blocks (OB)** (`FRESH`, `TESTED`, `BROKEN`).
  - **Breaker Blocks (BB)** (automatically promoted when an Order Block breaks and flips polarity).
- **CVD (Cumulative Volume Delta)**: Intra-bar pressure delta, daily IST session reset, CVD EMA trend, and **Bullish/Bearish Price–CVD Divergences** (automatically uses liquid NSE ETF volume proxies when Yahoo Finance spot indices report zero volume).
- **Option Chain, OI & PCR**: Live NSE Option Chain session fetcher computing **Total OI PCR**, **Near-ATM (±5 strikes) PCR**, **Change-in-OI PCR**, **Max Pain**, **ATM Straddle**, **IV Skew**, and **Top Call/Put OI Walls**.
- **Multi-Index Scanner & Confluence Scorer**: Unified `-100` to `+100` checklist + scanner across all 5 Indian indices, plus an offline/weekend **Demo Mode** fallback.
- **Modular Broker Adapters**: Ready-to-wire `DhanBrokerAdapter` and `KiteBrokerAdapter` in `data/broker_adapter.py`.

## Quick Start

```bash
cd ~/Desktop/Trading
./run.sh
```

Or manually:
```bash
cd ~/Desktop/Trading
source .venv/bin/activate
streamlit run app.py
```

## Running Tests

```bash
cd ~/Desktop/Trading
.venv/bin/pytest -v
```
