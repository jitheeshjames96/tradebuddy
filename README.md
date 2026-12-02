# TradeBuddy — Indian Indices Options Setup (SMC + OI + PCR + CVD)

A production-ready Python + Streamlit analytical command center built for Indian index options (**NIFTY 50, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX**), combining Smart Money Concepts (SMC), live NSE Option Chain analytics, Cumulative Volume Delta (CVD), risk/position sizing, paper/live trade journaling, Google OIDC authentication with admin analytics, and automated pre-market/post-close Telegram briefs.

- **GitHub Repository:** `https://github.com/jitheeshjames96/tradebuddy`
- **Hosted App URL:** `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app`
- **Operational Playbook:** See [SOP.md](./SOP.md) for the complete Standard Operating Procedure covering daily trading workflows, paper testing, Groww execution, Telegram automation, Google Auth/Admin management, and troubleshooting.

---

## Key Capabilities

### 1. Multi-Timeframe Charting & SMC Engine (`1m`, `5m`, `15m`, `1h`, `1d`)
- **Market Structure** ([analysis/market_structure.py](./analysis/market_structure.py)): Swing highs/lows (`HH`, `HL`, `LH`, `LL`), **BOS** (Break of Structure), **CHoCH** (Change of Character), Equal Highs/Lows (**EQH/EQL**) liquidity pools, and wick **Liquidity Sweeps**.
- **Key Support & Resistance** ([analysis/support_resistance.py](./analysis/support_resistance.py)): **PDH / PDL / PDC**, **PWH / PWL**, **09:15 IST Opening Range (ORB)**, **Floor Pivots** (`PP`, `R1`–`R2`, `S1`–`S2`), and **Swing Clusters**.
- **ICT / Smart Money Zones** ([analysis/smc_blocks.py](./analysis/smc_blocks.py)):
  - **Fair Value Gaps (FVG)** & **Inversion FVGs (IFVG)** with live mitigation states (`UNMITIGATED`, `PARTIAL`, `FILLED`, `INVERTED`).
  - **Order Blocks (OB)** (`FRESH`, `TESTED`, `BROKEN`).
  - **Breaker Blocks (BB)** (automatically promoted when a broken Order Block flips polarity).
- **Cumulative Volume Delta (CVD)** ([analysis/cvd.py](./analysis/cvd.py)): Intra-bar buying/selling pressure proxy, optional `09:15 IST` daily session reset, CVD EMA trend, and **Bullish/Bearish Price–CVD Divergences**. When spot index volume is unavailable on Yahoo Finance, TradeBuddy automatically substitutes the liquid NSE ETF proxy (`NIFTYBEES.NS`, `BANKBEES.NS`, `MID150BEES.NS`, `SENSEXIETF.NS`) and flags this explicitly in the UI.

### 2. Live Option Chain, Market Breadth & OI Walls
- **NSE v3 Option Chain** ([data/nse_option_chain.py](./data/nse_option_chain.py), [analysis/option_chain.py](./analysis/option_chain.py)): Total OI **PCR**, Near-ATM (`±5` strikes) **PCR**, Change-in-OI **PCR**, **Max Pain**, **ATM Straddle** premium, **IV Skew**, and top **Call/Put OI Walls**.
- **NSE All-Indices & Movers** ([data/nse_market_data.py](./data/nse_market_data.py), [analysis/movers.py](./analysis/movers.py)): **India VIX**, **Advances / Declines** breadth, **GIFT Nifty** live quote, NSE top gainers/losers, F&O OI spurts, and index constituent breadth across all 5 indices.
- **Modular Broker Adapters** ([data/broker_adapter.py](./data/broker_adapter.py)): Supports `free` (`NSE v3 + Yahoo`), `dhan` (DhanHQ v2), `kite` (Zerodha Kite Connect), and `Demo / Offline` fallback.

### 3. Unified Confluence Scorer & Trigger Gating
- Weighted `-100` to `+100` scorecard ([analysis/confluence.py](./analysis/confluence.py)) across 6 pillars:
  1. **LTF Market Structure** (`±20`)
  2. **HTF Bias** (`±15`)
  3. **SMC Zones — FVG / OB / Breaker proximity** (`±25` max)
  4. **Key S/R proximity** (`±10`)
  5. **CVD Flow & Divergence** (`±15`)
  6. **Option Chain PCR & OI positioning** (`±15`)
- **Execution Discipline Gating**: A strong directional score (`±50` default threshold) stays `WAIT (PULLBACK)` unless price is inside the valid entry window (`<= zone_tolerance_pct`), HTF bias aligns (unless LTF prints a `CHoCH` reversal), the closing candle shows confirmation pressure, there is no opposing CVD divergence, and Target 1 offers at least `1.5R`. Additionally, only **one active setup/trade per index** can trigger at a time until resolved.

### 4. Risk Management, Progressive Trailing SL, Backtesting & Trade Journal
- **Revised SEBI/NSE/BSE Lot Sizes & Risk Sizer** ([config.py](./config.py), [analysis/risk_manager.py](./analysis/risk_manager.py)): Enforces current market lot sizes (`NIFTY: 65`, `BANKNIFTY: 30`, `FINNIFTY: 60`, `MIDCPNIFTY: 120`, `SENSEX: 20` through Dec 2026 / `25` from Jan 2027 expiries via `get_effective_lot_size()`), **Indian F&O transaction cost estimates** (brokerage, STT, NSE txn, SEBI, stamp duty, GST), and daily max drawdown halt protection.
- **Automated Trade Lifecycle & Logical Trailing SL** ([analysis/trade_manager.py](./analysis/trade_manager.py)): Progressively protects capital (`50%` risk cut at `50%` T1 move, `Breakeven` shield at `75%` T1, `+25%` profit lock on Target 1 hit, full `T1` lock at `50%` T1→T2), auto-closes on SL / Target 2 / `15:20 IST` EOD, and sends deduplicated 5-minute Telegram updates with full Gross/Net P&L and charges.
- **Walk-Forward Backtester** ([analysis/backtester.py](./analysis/backtester.py)): Tests the SMC + S/R + CVD strategy bar-by-bar without lookahead bias.
- **Dual-Backend Storage** ([storage.py](./storage.py)): Uses **PostgreSQL** (`DATABASE_URL`, all timestamps standardized to **IST** `Asia/Kolkata`) with automatic fallback to local **SQLite** ([trading_data.db](./trading_data.db)). Persists 5 tables:
  - `trade_journal` (stores `expiry`, `lot_size`, `t1_hit`, `pnl_inr`, and live `prem_chg_pts` / `prem_chg_pct` enrichment)
  - `oi_snapshots`
  - `user_sessions`
  - `user_activity_logs`
  - `telegram_notifications` (DB-backed cross-session alert deduplication)

### 5. Pre-Market & Post-15:40 Global Briefs + Telegram Alerts
- **Global Cues Engine** ([analysis/premarket.py](./analysis/premarket.py), [premarket_job.py](./premarket_job.py)): Tracks **GIFT Nifty**, **S&P 500 (`ES=F`)**, **Nasdaq 100 (`NQ=F`)**, **Dow (`YM=F`)**, **US VIX (`^VIX`)**, **Brent Crude (`BZ=F`)**, **USD/INR (`INR=X`)**, **Nikkei 225 (`^N225`)**, and **Hang Seng (`^HSI`)**, paired with NIFTY PDH/PDL/PWH/PWL, Call/Put OI walls, and SMC key levels.
- **GitHub Actions Cron** ([.github/workflows/premarket_brief.yml](./.github/workflows/premarket_brief.yml)): Automatically sends briefs Monday–Friday at:
  - `07:45 IST` (`15 2 * * 1-5` UTC) — Pre-Market Brief before `08:00 AM`
  - `15:45 IST` (`15 10 * * 1-5` UTC) — Post-Close + US Futures & GIFT Nifty Watch
  - `19:30 IST` (`0 14 * * 1-5` UTC) — US Market Open Global Futures Update
- **Real-Time Alerts** ([alerts.py](./alerts.py)): In-app live banners, macOS notifications/chime (local), and Telegram Bot notifications.

### 6. Paper Trading Default + UI Live Trading Trigger (DhanHQ Account)
- **Safe Default (`Paper Trading Only`)**: All setups and manual trade logs default strictly to `PAPER_OPEN` simulations unless an authorized Admin explicitly enables **Live Trading (DhanHQ Account)** in the sidebar AND checks the real-money confirmation box.
- **DhanHQ v2 Integration** ([data/broker_adapter.py](./data/broker_adapter.py)): Verifies 24h access tokens (`/v2/profile` & `/v2/fundlimit`), provides a quick in-sidebar 24h session token renewal box, resolves option `securityId` via NSE/BSE instrument master (`NSE_FNO` / `BSE_FNO`), places `BUY` orders, and automatically places closing `SELL` orders when `LIVE_OPEN` trades hit Trailing/Hard SL, Target, or `15:20 IST` EOD.

### 7. Independent Tab Refreshes, Google OAuth & Admin Insights
- **Isolated Tab 1 Auto-Refresh**: Auto-refresh (`15s` / `30s` / `60s` / `3m` / `Off`) and `🔄 Refresh Chart & Plan Only` update only Tab 1 (`🕯️ Chart & Setup Confluence`); Tabs 2–8 refresh only on their own per-tab refresh buttons.
- **Google OIDC Gate & Role-Based Admin Panel** ([auth.py](./auth.py)): When `[auth]` and `AUTH_REQUIRED="true"` are set in Streamlit Secrets, all users must sign in via Google OAuth (`st.login()`). All sessions and events (`LOGIN`, `INDEX_CHANGE`, `LOGOUT`, etc.) are logged to the backend, and the `👑 Admin Insights` tab is rendered exclusively for emails listed in `ADMIN_EMAILS`.

---

## Dashboard Tabs Overview

| Tab | Purpose |
| --- | --- |
| `🕯️ Chart & Setup Confluence` | Auto-refreshing candlestick chart (zero-gap market hours), SMC/SR/OI overlays, CVD pane, plain-English summary, checklist, TradePlan, and 1-click Paper Trade logging |
| `⛓️ Option Chain, OI & PCR` | Strike-by-strike Call/Put OI bars, IV skew, Max Pain, ATM Straddle, Near-ATM PCR |
| `🧪 Walk-Forward Backtester` | Historical equity curve, win rate, profit factor, and simulated trade log |
| `📒 Trade Journal & OI History` | Live mark-to-market Option LTP & net P&L tracking for open paper/real trades, 1-click `⚡ Close @ Live LTP`, and intraday OI/PCR history |
| `🧭 All-Index Scanner` | Parallel bias/score/trigger scanner across `NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`, `SENSEX` + NSE movers & OI spurts |
| `🌍 Pre-Market & US Futures` | Live GIFT Nifty gap check, US index futures, macro cues, and Telegram brief preview/dispatch |
| `📘 Production, Auth & Cloud Guide` | In-app setup checklist for Supabase, Broker APIs, Google OAuth, and GitHub Actions |
| `👑 Admin Insights` *(Admin only)* | Trading & P&L performance dashboard (equity curve, win rate, profit factor, max drawdown, per-index/status breakdown) + unique users, DAU charts, sessions, and activity audit CSV |

---

## Repository Structure

```text
Trading/
├── app.py                      # Main Streamlit application (8 tabs, isolated Tab 1 refresh)
├── auth.py                     # Google OIDC gate + ADMIN_EMAILS role enforcement
├── config.py                   # Index specs (lot sizes, strikes, ETF proxies) & timeframes
├── storage.py                  # Dual-backend Postgres/SQLite storage + session/audit logs
├── alerts.py                   # Trigger evaluation, macOS alerts, Telegram sender
├── premarket_job.py            # CLI entrypoint for GitHub Actions & manual Telegram briefs
├── analysis/
│   ├── market_structure.py     # Swings, BOS, CHoCH, EQH/EQL, Liquidity Sweeps
│   ├── support_resistance.py   # PDH/PDL/PDC, PWH/PWL, ORB, Floor Pivots, Swing Clusters
│   ├── smc_blocks.py           # FVG, IFVG, Order Blocks, Breaker Blocks + mitigation
│   ├── cvd.py                  # Cumulative Volume Delta & Bull/Bear divergences
│   ├── option_chain.py         # PCR, Near-ATM PCR, Max Pain, OI Walls, Straddle
│   ├── confluence.py           # Weighted scoring (-100..+100), R:R & entry window gating
│   ├── risk_manager.py         # Lot sizing, Indian F&O charges estimator, daily drawdown halt
│   ├── backtester.py           # Walk-forward strategy backtester
│   ├── movers.py               # NSE gainers/losers & constituent breadth
│   ├── premarket.py            # GIFT Nifty, US Futures, VIX, Crude, Asian cues & brief builder
│   └── trade_manager.py        # Progressive Trailing SL, SL/T2/EOD auto-close & 5m Telegram updates
├── data/
│   ├── base.py                 # Common OHLCV & OptionChain dataclasses
│   ├── yahoo_provider.py       # Yahoo Finance intraday/daily data + ETF volume fallback
│   ├── nse_option_chain.py     # Live NSE v3 Option Chain session fetcher
│   ├── nse_market_data.py      # NSE allIndices, GIFT Nifty, variations & OI spurts
│   ├── broker_adapter.py       # DhanHQ v2 & Zerodha Kite adapters + config/secrets loader
│   └── demo_data.py            # Deterministic offline/weekend fallback dataset
├── ui/
│   └── charts.py               # Plotly chart builders (OHLCV + SMC/OI overlays + CVD)
├── tests/                      # Unit & integration test suite (33 tests)
├── .github/workflows/
│   └── premarket_brief.yml     # Mon–Fri automated Telegram briefs (07:45, 15:45, 19:30 IST)
├── .streamlit/
│   ├── config.toml             # Dark theme UI settings
│   └── secrets.toml.example    # Template for Streamlit Cloud Secrets
├── requirements.txt            # Dependencies (streamlit[auth], Authlib, httpx, psycopg, etc.)
├── pytest.ini                  # Pytest configuration
├── Dockerfile                  # Container image for Render / Spaces / VPS
├── render.yaml                 # Render deployment blueprint
└── run.sh                      # One-command macOS local launcher
```

---

## Local Quick Start

```bash
cd ~/Desktop/Trading
./run.sh
```

Or manually:
```bash
cd ~/Desktop/Trading
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
cp .env.example .env   # Fill optional keys as needed
streamlit run app.py
```

---

## Cloud Deployment & Configuration

### 1. Streamlit Community Cloud (`share.streamlit.io`)
1. Connect GitHub repository `jitheeshjames96/tradebuddy`, branch `main`, main file `app.py`.
2. Copy [.streamlit/secrets.toml.example](./.streamlit/secrets.toml.example) into **App Settings → Secrets** and fill:
   - `DATABASE_URL`: Use **Supabase Session Pooler** or **Transaction Pooler** (`aws-0-<region>.pooler.supabase.com:6543/postgres`, IPv4) rather than Direct (`db.*.supabase.co`, IPv6-only on Supabase).
   - `ADMIN_EMAILS`: Comma-separated list of admin Google emails (e.g. `jitheeshjames96@gmail.com`).
   - `AUTH_REQUIRED = "true"` and `[auth]` (`redirect_uri`, `cookie_secret`, `client_id`, `client_secret`, `server_metadata_url`).
   - `TELEGRAM_BOT_TOKEN`, `TELEGRAM_CHAT_ID`, and optionally `TELEGRAM_CHANNEL_ID`.
   - Optional `DHAN_CLIENT_ID` + `DHAN_ACCESS_TOKEN` or `KITE_API_KEY` + `KITE_ACCESS_TOKEN` (recommended on cloud IPs because `nseindia.com` can rate-limit datacenter IPs, and Broker APIs also unlock live `SENSEX` chains).

### 2. Google OAuth Setup
1. In **Google Cloud Console → APIs & Services → Credentials → Create OAuth Client ID (Web application)**:
   - Authorized Redirect URI (Cloud): `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app/oauth2callback`
   - Authorized Redirect URI (Local): `http://localhost:8501/oauth2callback`
2. Put `client_id` and `client_secret` under `[auth]` in Streamlit Secrets.

### 3. GitHub Actions Telegram Brief Secrets
In `https://github.com/jitheeshjames96/tradebuddy` → **Settings → Secrets and variables → Actions**, add:
- `TELEGRAM_BOT_TOKEN`
- `TELEGRAM_CHAT_ID`
- `TELEGRAM_CHANNEL_ID` *(optional — `@channel_name` or `-100...` where the bot is an Admin)*

---

## Testing & Verification

Run all unit/integration tests and verify the Streamlit app boots cleanly:

```bash
cd ~/Desktop/Trading
.venv/bin/pytest -v
.venv/bin/python -c "from streamlit.testing.v1 import AppTest; at = AppTest.from_file('app.py', default_timeout=30); at.run(); print('Exceptions:', at.exception)"
```

Run a manual local dry-run of the pre-market Telegram brief:

```bash
cd ~/Desktop/Trading
.venv/bin/python premarket_job.py
```

---

## Disclaimer
This software is for analytical, educational, and decision-support purposes only. It does **not** execute automated live broker orders and does not constitute SEBI-registered investment advice. Always validate position sizing and stop-losses independently before placing F&O trades.
