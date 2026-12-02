# Standard Operating Procedure (SOP) — TradeBuddy

**System:** TradeBuddy — Indian Indices Options Setup (`NIFTY`, `BANKNIFTY`, `FINNIFTY`, `MIDCPNIFTY`, `SENSEX`)  
**Production URL:** `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app`  
**Repository:** `https://github.com/jitheeshjames96/tradebuddy` (`main`)

---

## 1. Purpose & Scope

This SOP defines the repeatable daily workflow for:
1. Reviewing automated pre-market & post-close global cues (`GIFT Nifty`, `US Index Futures`, `VIX`, `Crude`, `USD/INR`).
2. Operating the live dashboard during NSE/BSE market hours (`09:15`–`15:30 IST`) with disciplined entry gating.
3. Validating setups via **Paper Trading** inside TradeBuddy and controlled **1-lot live execution on Groww**.
4. Administering user access (`Google OIDC`), monitoring usage (`👑 Admin Insights`), managing Postgres persistence (`Supabase`), and handling incidents.

---

## 2. Daily Trading Schedule (IST)

| Window (IST) | Owner | Procedure |
| --- | --- | --- |
| **07:45** | GitHub Actions (`premarket_brief.yml`) | Automatically fetches `GIFT Nifty`, `ES=F`, `NQ=F`, `YM=F`, `^VIX`, `BZ=F`, `INR=X`, `^N225`, `^HSI` + NIFTY PDH/PDL/PWH/PWL/OI Walls and sends the Pre-Market Brief to Telegram before `08:00 AM`. |
| **08:45 – 09:15** | Trader | Sign in via Google on TradeBuddy → open `🌍 Pre-Market & US Futures` and `🧭 All-Index Scanner` → note gap size vs PDH/PDL and major Call/Put OI Walls. |
| **09:15 – 09:30** | Market Open | Let the `09:15 IST` Opening Range (**ORB**) form. Avoid impulsive first-candle entries unless price sweeps PDH/PDL with confirmed CHoCH. |
| **09:30 – 15:15** | Active Intraday Execution | Run `5m` Execution TF + `15m`/`1h` HTF Bias TF (`Tab 1`). Enter **only** when `Action` shows `BUY CE` or `BUY PE` (never chase `WAIT (PULLBACK)`). |
| **15:15 – 15:30** | Closeout | Review open entries in `📒 Trade Journal & OI History`; close intraday positions before market close (`15:30 IST`). |
| **15:45** | GitHub Actions | Sends Post-Close + initial US Futures / GIFT Nifty overnight watch brief to Telegram. |
| **19:30** | GitHub Actions | Sends US Market Open update (`ES=F`, `NQ=F`, `YM=F`, `^VIX`, `BZ=F`, `GIFT Nifty`) to Telegram. |

---

## 3. Intraday Setup Validation Checklist (Tab 1 & Tab 2)

Before logging a paper trade or placing a real order, confirm all **5 checkpoints**:

1. **Confluence Bias & Score (`-100` to `+100`)**:
   - Look for `|score| >= 45` (`STRONG BULLISH` / `STRONG BEARISH`), backed by alignment across LTF Market Structure (`±20`), HTF Bias (`±15`), SMC Zones (`±25`), Key S/R (`±10`), CVD (`±15`), and Option Chain PCR (`±15`).
2. **Entry Window Gate (`Action` Banner)**:
   - `BUY CE` / `BUY PE`: Spot is inside the nearest unmitigated `FVG` / `OB` / `Breaker` / Key S/R entry zone, HTF bias aligns (unless `CHoCH` reversal), confirming candle pressure is present, `R:R >= 1.5`, there is **no opposing CVD divergence**, and no active trade/signal already locks that index.
   - `WAIT (PULLBACK)`: Directional bias exists, but price is outside zone tolerance, HTF/candle opposes, `R:R < 1.5`, or opposing absorption divergence is flagged. **Do not enter manually.**
   - `NO TRADE`: Neutral score (`|score| < 18`); stand aside.
3. **CVD Proxy Verification**:
   - Spot indices report zero volume on Yahoo Finance, so TradeBuddy uses NSE ETF proxies (`NIFTYBEES.NS`, `BANKBEES.NS`, `MID150BEES.NS`, `SENSEXIETF.NS`) within the same intraday session to prevent cross-day reset false divergences.
4. **Option Chain & Revised Lot Sizes (`Tab 2`)**:
   - Verify strike-level Call vs Put OI walls do not sit immediately ahead of `Target 1`, and confirm **lot size** matches SEBI/exchange rules (`NIFTY: 65`, `BANKNIFTY: 30`, `FINNIFTY: 60`, `MIDCPNIFTY: 120`, `SENSEX: 20` / `25` Jan 2027+).
5. **Progressive Trailing SL & Risk Guardrails**:
   - Active `PAPER_OPEN` trades automatically protect capital in 4 monotonic stages: `50%` SL risk cut halfway to T1 → `Breakeven` shield at `75%` T1 → `+25%` profit lock on T1 → `T1` lock halfway from T1 to T2, with Hard SL / Target 2 / `15:20 IST` EOD auto-close and 5-minute P&L Telegram updates. If the daily drawdown halt banner (`🛑 DAILY RISK GUARDRAIL`) appears, stop trading for the day.

### Tab Refresh Behavior
- **Tab 1 (`🕯️ Chart & Setup Confluence`)**: Only this tab auto-refreshes on your selected timer (`15s` / `30s` / `60s` / `3m`) or via sidebar **🔄 Refresh Chart & Plan Only**.
- **Tabs 2–8**: Refresh independently using each tab's dedicated button so backtests, journal edits, and admin audits are never interrupted by chart ticks.

---

## 4. Paper Trading & Groww Validation SOP

### Phase A — Paper Trading Inside TradeBuddy (Minimum 20–30 Trades)
1. On **Tab 1**, wait for `BUY CE` or `BUY PE` (`|score| >= 50`, no active lock on that index).
2. Click **📝 Log Current Setup as Paper Trade**.
3. Open **Tab 4 (`📒 Trade Journal & OI History`)** and use its independent refresh to monitor:
   - Live Underlying Spot
   - Live Option LTP (pulled from NSE Option Chain)
   - Estimated Indian F&O round-trip charges (Brokerage, STT, NSE txn, SEBI, Stamp Duty, GST)
   - Live Unrealized Net P&L (`₹`)
4. Exit promptly via **⚡ Close @ Live LTP** when `Target 1` hits (book full or trail to `Target 2`) or when spot crosses `Hard Spot SL`.
5. Review **Profit Factor (`> 1.3`)**, **Win Rate**, and journal notes before risking real capital. Also validate rules across historical bars in **Tab 3 (`🧪 Walk-Forward Backtester`)**.

### Phase B — Enabling Live DhanHQ Account Execution (Admin-Only UI Switch)
1. **Default Safety**: TradeBuddy runs strictly in **Paper Trading Mode** until an authorized Admin explicitly toggles **🔴 Enable Live Trading (DhanHQ Account)** in the sidebar.
2. **Daily 24h Dhan Token Renewal**:
   - Standard DhanHQ JWT access tokens expire every **24 hours**. Update `DHAN_CLIENT_ID` and `DHAN_ACCESS_TOKEN` in **Streamlit Secrets**, or paste today's fresh token inside **Sidebar → 🔑 Renew 24h Dhan Token (Optional Session Override)** and click **Apply**.
   - Verify status reads **`🟢 Dhan Live Connected`** with live **Available Margin (`₹`)** before arming orders.
3. **Arming & Order Placement**:
   - Select `Product` (`INTRADAY` / `MARGIN`) and `Order Type` (`MARKET` / `LIMIT`), then check **`☑️ Confirm REAL-MONEY orders on my Dhan account`**.
   - Click **`🔴 Execute LIVE Dhan Order`** on Tab 1. TradeBuddy records the Dhan `orderId`, `securityId`, and `exchangeSegment` (`LIVE_OPEN`) and automatically sends closing `SELL` orders on SL / Target / `15:20 IST` EOD or **⚡ Close @ Live LTP**.
   - *(Note: Dhan live order APIs require Static IP whitelisting in Dhan Web if executing from cloud servers; non-admin viewers stay locked to Paper Mode.)*

### Phase C — 1-Lot Live Mirroring on Groww
1. Start strictly with **1 lot** and keep TradeBuddy risk cap at `<= 1.0%` per trade.
2. Open the exact contract recommended in TradeBuddy's TradePlan (for example, `NIFTY 25550 PE`) on Groww Web/App.
3. Place the entry **only** while Tab 1 reads `BUY CE` or `BUY PE` inside the highlighted spot zone.
4. Set Groww price alerts / GTT orders matching TradeBuddy's **Hard Spot SL** and **Target 1** (`Target 2` for runners).
5. Record the executed price and exit in **Tab 4** for accurate daily drawdown tracking.

---

## 5. Pre-Market & Telegram Automation SOP

### How Automated Briefs Work
- Workflow file: [.github/workflows/premarket_brief.yml](./.github/workflows/premarket_brief.yml)
- Runner script: [premarket_job.py](./premarket_job.py)
- Recipients: Sends to `TELEGRAM_CHANNEL_ID` if set (`@channel_name` or `-100...`), otherwise `TELEGRAM_CHAT_ID`.

### One-Time & Verification Steps
1. Ensure `@BotFather` bot is added as **Administrator** (with Post Messages permission) if targeting a Telegram Channel.
2. Store secrets in **GitHub Repo → Settings → Secrets and variables → Actions**:
   - `TELEGRAM_BOT_TOKEN`
   - `TELEGRAM_CHAT_ID`
   - `TELEGRAM_CHANNEL_ID` *(optional, for broadcasting to a channel)*
3. Trigger an on-demand test anytime: **GitHub → Actions → Daily Pre-Market & Overnight Futures Brief → Run workflow**.
4. Verify workflow exit status (`success`) and confirm message arrival on Telegram. Note: GitHub-hosted cron schedules (`cron`) can experience minor queuing jitter of ~5–15 minutes during busy UTC windows.

---

## 6. Cloud Administration, Security & Access Control SOP

### A. Google OIDC Authentication & Role Control
1. Every visitor to `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app` hits [auth.py](./auth.py) `require_google_auth()`.
2. Required Streamlit Secrets keys (see [.streamlit/secrets.toml.example](./.streamlit/secrets.toml.example)):
   - `AUTH_REQUIRED = "true"` (fails closed if OAuth secrets are missing).
   - `ADMIN_EMAILS = "jitheeshjames96@gmail.com"` (comma-separated lowercase emails).
   - `[auth]` block with `redirect_uri`, `cookie_secret`, `client_id`, `client_secret`, and `server_metadata_url`.
3. Every sign-in (`LOGIN`), index/timeframe switch (`INDEX_CHANGE`), and sign-out (`LOGOUT`) writes to `user_sessions` and `user_activity_logs` in the configured database.

### B. Admin Insights Panel (`👑 Admin Insights`)
- Visible **strictly** to logged-in emails matching `ADMIN_EMAILS`.
- Provides:
  - **Trading & P&L Performance Dashboard**: Closed Net P&L (`₹`), Today P&L, Win Rate, Profit Factor, Expectancy / Avg Trade, Max Drawdown, Best/Worst Trade, Open Paper Trades, Cumulative Equity Curve chart, and breakdown tables by Index & Status.
  - **User & Session Analytics**: KPI totals, **Daily Active Users & Sessions** chart, **Registered Users Summary**, **Recent Sessions**, **User Activity Audit Log**, and **⬇️ Export Activity CSV**.

### C. Persistent Database Management (`Supabase` / `PostgreSQL`)
- TradeBuddy supports PostgreSQL (`DATABASE_URL`) and falls back safely to local SQLite (`trading_data.db`) if Postgres is unreachable.
- **CRITICAL**: Always use Supabase **Session Pooler** or **Transaction Pooler** (`aws-0-<region>.pooler.supabase.com:6543/postgres`) rather than Direct Connection (`db.<project>.supabase.co`), because Streamlit Community Cloud runs over IPv4 and Supabase Direct endpoints resolve to IPv6.
- Passwords containing special characters such as `@` are automatically URL-encoded by `_normalize_pg_url` in [storage.py](./storage.py).

---

## 7. Release & Deployment SOP

Never commit `.env`, `.streamlit/secrets.toml`, `.venv/`, or `trading_data.db`. Whenever modifying code:

1. Sync changes and run the full automated check suite locally:
   ```bash
   cd ~/Desktop/Trading
   .venv/bin/pytest -v
   .venv/bin/python -c "from streamlit.testing.v1 import AppTest; at = AppTest.from_file('app.py', default_timeout=30); at.run(); print('Exceptions:', at.exception)"
   ```
2. Verify all `33` tests pass and `AppTest` prints `AppTest Exceptions: ElementList() | Tabs: 8`.
3. Push strictly from `/Users/jitheesh.pj/Desktop/Trading` to `https://github.com/jitheeshjames96/tradebuddy.git` (`main`):
   ```bash
   git -C ~/Desktop/Trading status
   git -C ~/Desktop/Trading add <files>
   git -C ~/Desktop/Trading commit -m "Describe change"
   git -C ~/Desktop/Trading push origin main
   ```
4. Streamlit Community Cloud auto-deploys from `main`. After dependency updates (`requirements.txt`), click **Manage app → Reboot app** if needed so `uv` installs new packages cleanly.

---

## 8. Troubleshooting Runbook

| Symptom | Root Cause | Resolution |
| --- | --- | --- |
| `Internal server error` on clicking **Sign in with Google** (`/-/+/auth/login`) | Missing `httpx` required by `Authlib` (`streamlit[auth]`) | Verify [requirements.txt](./requirements.txt) includes `streamlit[auth]>=1.38.0`, `Authlib>=1.3.2`, and `httpx>=0.27.0`, then reboot app on Streamlit Cloud. |
| Google `Error 400: redirect_uri_mismatch` | OAuth redirect URL mismatch | Add `https://jitheeshjames96-tradebuddy-app-hx01ly.streamlit.app/oauth2callback` to Google Cloud Console **Authorized redirect URIs** and verify `redirect_uri` under `[auth]` in Streamlit Secrets. |
| `👑 Admin Insights` tab not visible after login | Email mismatch in `ADMIN_EMAILS` | Check sidebar caption for exact logged-in email and ensure it is in `ADMIN_EMAILS` inside Streamlit Secrets. |
| App falls back to `SQLite` instead of `PostgreSQL` | `DATABASE_URL` missing or pointing to IPv6 `db.*.supabase.co` | Switch `DATABASE_URL` in Streamlit Secrets to Supabase **Session Pooler** (`*.pooler.supabase.com:6543`). |
| Live NSE Option Chain blocked / empty on Cloud | `nseindia.com` rate-limits datacenter IPs | Add `DHAN_CLIENT_ID` + `DHAN_ACCESS_TOKEN` (or Kite keys) in Secrets and switch **Data Feed Mode** to **Broker API (DhanHQ)** or **Broker API (Zerodha Kite)**. |
| `Telegram brief` skips sending or fails | Missing secrets or bot lacks channel rights | Verify `TELEGRAM_BOT_TOKEN` & `TELEGRAM_CHAT_ID`/`TELEGRAM_CHANNEL_ID` in GitHub Actions Secrets; ensure bot is Admin in channel. |

