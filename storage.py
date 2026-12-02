"""Dual-backend persistent storage: Cloud PostgreSQL (Supabase/Neon via DATABASE_URL) or local SQLite."""

import os
import sqlite3
from datetime import date, datetime
from pathlib import Path
from typing import Any, Dict, Optional
from urllib.parse import quote, unquote
from zoneinfo import ZoneInfo

import pandas as pd

from analysis.risk_manager import estimate_fno_charges
from config import INDICES, IST_TIMEZONE, get_effective_lot_size

DEFAULT_DB_PATH = Path(__file__).resolve().parent / "trading_data.db"


def _now_ist() -> datetime:
    """Return current wall-clock time in IST (Asia/Kolkata) as naive datetime for consistent cloud/local DB logs."""
    return datetime.now(ZoneInfo(IST_TIMEZONE)).replace(tzinfo=None)


def _resolve_database_url(override: Optional[str] = None) -> str:
    if override is not None:
        return override.strip()
    env_url = os.getenv("DATABASE_URL", "").strip()
    if env_url:
        return env_url
    try:
        import streamlit as st

        if "DATABASE_URL" in st.secrets:
            return str(st.secrets["DATABASE_URL"]).strip()
    except Exception:
        pass
    return ""


def _normalize_pg_url(url: str) -> str:
    """Safely encode special characters (like '@') in password and ensure SSL + timeout."""
    if not url or "://" not in url:
        return url

    scheme, rest = url.split("://", 1)
    if "/" in rest:
        authority, tail = rest.split("/", 1)
        tail = f"/{tail}"
    elif "?" in rest:
        authority, tail = rest.split("?", 1)
        tail = f"?{tail}"
    else:
        authority, tail = rest, ""

    if "@" in authority:
        userinfo, hostport = authority.rsplit("@", 1)
        if ":" in userinfo:
            user, raw_pass = userinfo.split(":", 1)
            encoded_pass = quote(unquote(raw_pass), safe="")
            authority = f"{user}:{encoded_pass}@{hostport}"

    url = f"{scheme}://{authority}{tail}"
    sep = "&" if "?" in url else "?"
    if "sslmode=" not in url and ("supabase" in url or "neon" in url or "render" in url):
        url = f"{url}{sep}sslmode=require"
        sep = "&"
    if "connect_timeout=" not in url:
        url = f"{url}{sep}connect_timeout=8"
    return url


class TradingStorage:
    """Thread-safe persistent store supporting PostgreSQL (cloud) and SQLite (local)."""

    def __init__(
        self,
        db_path: Optional[Path] = None,
        database_url: Optional[str] = None,
    ) -> None:
        raw_url = _resolve_database_url(database_url)
        self.database_url = _normalize_pg_url(raw_url)
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))
        self.pg_error: str = ""
        self.db_path = Path(db_path or DEFAULT_DB_PATH)
        if self.is_postgres:
            try:
                self._init_schema()
                return
            except Exception as exc:
                hint = ""
                if ".supabase.co" in self.database_url and "pooler." not in self.database_url:
                    hint = (
                        " Hint: Supabase Direct URL (`db.*.supabase.co`) is IPv6-only and unreachable from Streamlit Cloud. "
                        "In Supabase → Connect, copy the **Session Pooler** or **Transaction Pooler** URI (`*.pooler.supabase.com`, IPv4) instead!"
                    )
                self.pg_error = f"PostgreSQL connection failed ({exc}). Falling back to SQLite.{hint}"
                self.is_postgres = False

        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    @property
    def backend_name(self) -> str:
        return "PostgreSQL (Cloud Persistent)" if self.is_postgres else "SQLite (Local)"

    def _connect(self) -> Any:
        if self.is_postgres:
            import psycopg
            from psycopg.rows import dict_row

            return psycopg.connect(
                self.database_url,
                row_factory=dict_row,
                prepare_threshold=None,
            )
        conn = sqlite3.connect(str(self.db_path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _ph(self, query: str) -> str:
        """Adapt ? placeholders to %s when running on PostgreSQL."""
        return query.replace("?", "%s") if self.is_postgres else query

    def _init_schema(self) -> None:
        id_col = "SERIAL PRIMARY KEY" if self.is_postgres else "INTEGER PRIMARY KEY AUTOINCREMENT"
        real_col = "DOUBLE PRECISION" if self.is_postgres else "REAL"
        with self._connect() as conn:
            with conn.cursor() if self.is_postgres else _DummyCtx(conn) as cur:
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS trade_journal (
                        id {id_col},
                        created_at TEXT NOT NULL,
                        trade_date TEXT NOT NULL,
                        bar_key TEXT UNIQUE,
                        index_key TEXT NOT NULL,
                        timeframe TEXT NOT NULL,
                        direction TEXT NOT NULL,
                        bias TEXT NOT NULL,
                        score INTEGER NOT NULL,
                        action TEXT DEFAULT '',
                        spot_entry {real_col} NOT NULL,
                        entry_zone TEXT,
                        stop_loss {real_col},
                        target {real_col},
                        target_2 {real_col},
                        risk_reward {real_col},
                        lots INTEGER DEFAULT 1,
                        lot_size INTEGER DEFAULT 0,
                        expiry TEXT DEFAULT '',
                        option_contract TEXT,
                        option_entry_price {real_col} DEFAULT 0,
                        option_exit_price {real_col} DEFAULT 0,
                        status TEXT NOT NULL DEFAULT 'SIGNAL',
                        pnl_inr {real_col} DEFAULT 0,
                        notes TEXT DEFAULT '',
                        execution_mode TEXT DEFAULT 'PAPER',
                        broker_order_id TEXT DEFAULT '',
                        security_id TEXT DEFAULT '',
                        exchange_segment TEXT DEFAULT '',
                        t1_hit INTEGER DEFAULT 0,
                        last_update_at TEXT DEFAULT '',
                        last_notified_spot {real_col} DEFAULT 0,
                        last_notified_ltp {real_col} DEFAULT 0,
                        closed_at TEXT DEFAULT ''
                    )
                    """
                )
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS oi_snapshots (
                        id {id_col},
                        captured_at TEXT NOT NULL,
                        trade_date TEXT NOT NULL,
                        index_key TEXT NOT NULL,
                        expiry TEXT NOT NULL,
                        spot_price {real_col} NOT NULL,
                        pcr_oi {real_col} NOT NULL,
                        near_atm_pcr {real_col} NOT NULL,
                        max_pain {real_col} NOT NULL,
                        total_ce_oi BIGINT NOT NULL,
                        total_pe_oi BIGINT NOT NULL,
                        total_ce_chg_oi BIGINT NOT NULL,
                        total_pe_chg_oi BIGINT NOT NULL
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS user_sessions (
                        session_id TEXT PRIMARY KEY,
                        user_email TEXT NOT NULL,
                        user_name TEXT NOT NULL,
                        auth_provider TEXT NOT NULL,
                        session_date TEXT NOT NULL,
                        first_seen_at TEXT NOT NULL,
                        last_seen_at TEXT NOT NULL,
                        page_views INTEGER DEFAULT 1,
                        actions_count INTEGER DEFAULT 0,
                        last_index TEXT DEFAULT 'NIFTY',
                        last_timeframe TEXT DEFAULT '5m'
                    )
                    """
                )
                cur.execute(
                    f"""
                    CREATE TABLE IF NOT EXISTS user_activity_logs (
                        id {id_col},
                        occurred_at TEXT NOT NULL,
                        session_id TEXT NOT NULL,
                        user_email TEXT NOT NULL,
                        event_type TEXT NOT NULL,
                        detail TEXT DEFAULT ''
                    )
                    """
                )
                cur.execute(
                    """
                    CREATE TABLE IF NOT EXISTS telegram_notifications (
                        dedup_key TEXT PRIMARY KEY,
                        category TEXT NOT NULL,
                        last_sent_at TEXT NOT NULL,
                        payload_hash TEXT DEFAULT ''
                    )
                    """
                )

                # Safe schema migration for existing databases
                extra_cols = [
                    ("action", "TEXT DEFAULT ''"),
                    ("target_2", f"{real_col}"),
                    ("risk_reward", f"{real_col}"),
                    ("lot_size", "INTEGER DEFAULT 0"),
                    ("expiry", "TEXT DEFAULT ''"),
                    ("execution_mode", "TEXT DEFAULT 'PAPER'"),
                    ("broker_order_id", "TEXT DEFAULT ''"),
                    ("security_id", "TEXT DEFAULT ''"),
                    ("exchange_segment", "TEXT DEFAULT ''"),
                    ("t1_hit", "INTEGER DEFAULT 0"),
                    ("last_update_at", "TEXT DEFAULT ''"),
                    ("last_notified_spot", f"{real_col} DEFAULT 0"),
                    ("last_notified_ltp", f"{real_col} DEFAULT 0"),
                    ("closed_at", "TEXT DEFAULT ''"),
                ]
                if self.is_postgres:
                    for col_name, col_def in extra_cols:
                        cur.execute(f"ALTER TABLE trade_journal ADD COLUMN IF NOT EXISTS {col_name} {col_def}")
                else:
                    existing_cols = {
                        row["name"] for row in cur.execute("PRAGMA table_info(trade_journal)").fetchall()
                    }
                    for col_name, col_def in extra_cols:
                        if col_name not in existing_cols:
                            cur.execute(f"ALTER TABLE trade_journal ADD COLUMN {col_name} {col_def}")
            conn.commit()

    def record_signal(
        self,
        bar_key: str,
        index_key: str,
        timeframe: str,
        bias: str,
        score: int,
        spot_entry: float,
        entry_zone: str,
        stop_loss: Optional[float],
        target: Optional[float],
        lots: int = 1,
        option_contract: str = "",
        option_entry_price: float = 0.0,
        status: str = "SIGNAL",
        notes: str = "",
        action: str = "",
        target_2: Optional[float] = None,
        risk_reward: Optional[float] = None,
        expiry: str = "",
        lot_size: Optional[int] = None,
        execution_mode: str = "PAPER",
        broker_order_id: str = "",
        security_id: str = "",
        exchange_segment: str = "",
    ) -> bool:
        """Insert a signal or paper/live trade once per unique bar_key. Returns True if inserted."""
        now = _now_ist()
        direction = "BULLISH" if score >= 0 else "BEARISH"
        act = action or ("BUY CE" if score >= 0 else "BUY PE")
        eff_lot = int(lot_size) if (lot_size and lot_size > 0) else get_effective_lot_size(index_key, expiry)
        params = (
            now.strftime("%Y-%m-%d %H:%M:%S"),
            now.strftime("%Y-%m-%d"),
            bar_key,
            index_key,
            timeframe,
            direction,
            bias,
            int(score),
            act,
            round(float(spot_entry), 2),
            entry_zone,
            round(float(stop_loss), 2) if stop_loss is not None else None,
            round(float(target), 2) if target is not None else None,
            round(float(target_2), 2) if target_2 is not None else None,
            round(float(risk_reward), 2) if risk_reward is not None else None,
            int(lots),
            eff_lot,
            str(expiry or ""),
            option_contract,
            round(float(option_entry_price), 2),
            status,
            notes,
            str(execution_mode or "PAPER"),
            str(broker_order_id or ""),
            str(security_id or ""),
            str(exchange_segment or ""),
        )
        if self.is_postgres:
            sql = """
                INSERT INTO trade_journal (
                    created_at, trade_date, bar_key, index_key, timeframe,
                    direction, bias, score, action, spot_entry, entry_zone,
                    stop_loss, target, target_2, risk_reward, lots, lot_size, expiry,
                    option_contract, option_entry_price, status, notes,
                    execution_mode, broker_order_id, security_id, exchange_segment
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT (bar_key) DO NOTHING
            """
        else:
            sql = """
                INSERT OR IGNORE INTO trade_journal (
                    created_at, trade_date, bar_key, index_key, timeframe,
                    direction, bias, score, action, spot_entry, entry_zone,
                    stop_loss, target, target_2, risk_reward, lots, lot_size, expiry,
                    option_contract, option_entry_price, status, notes,
                    execution_mode, broker_order_id, security_id, exchange_segment
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
        with self._connect() as conn:
            cur = conn.cursor() if self.is_postgres else conn.execute(sql, params)
            if self.is_postgres:
                cur.execute(sql, params)
            inserted = cur.rowcount > 0
            conn.commit()
            return inserted

    def update_trade_outcome(
        self,
        trade_id: int,
        status: str,
        pnl_inr: float,
        option_exit_price: float = 0.0,
        notes: str = "",
    ) -> None:
        """Update status and realized/paper P&L of a journal entry."""
        closed_at = (
            _now_ist().strftime("%Y-%m-%d %H:%M:%S")
            if status in ("TARGET_HIT", "SL_HIT", "CLOSED")
            else ""
        )
        sql = self._ph(
            """
            UPDATE trade_journal
            SET status = ?, pnl_inr = ?, option_exit_price = ?, notes = ?, closed_at = ?
            WHERE id = ?
            """
        )
        params = (
            status,
            round(float(pnl_inr), 2),
            round(float(option_exit_price), 2),
            notes,
            closed_at,
            int(trade_id),
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
            else:
                conn.execute(sql, params)
            conn.commit()

    def get_trade_by_bar_key(self, bar_key: str) -> Optional[Dict[str, Any]]:
        """Fetch a single trade_journal row by unique bar_key."""
        sql = self._ph("SELECT * FROM trade_journal WHERE bar_key = ? LIMIT 1")
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, (bar_key,))
                    row = cur.fetchone()
                return dict(row) if row else None
            row = conn.execute(sql, (bar_key,)).fetchone()
            return dict(row) if row else None

    def get_open_paper_trades(self) -> pd.DataFrame:
        """Return all active PAPER_OPEN / LIVE_OPEN trades ordered oldest-first."""
        sql = "SELECT * FROM trade_journal WHERE status IN ('PAPER_OPEN', 'LIVE_OPEN') ORDER BY id ASC"
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql)
                    rows = cur.fetchall()
                return pd.DataFrame(rows)
            return pd.read_sql_query(sql, conn)

    def get_open_signals(self) -> pd.DataFrame:
        """Return active unresolved SIGNAL rows."""
        sql = "SELECT * FROM trade_journal WHERE status = 'SIGNAL' ORDER BY id ASC"
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql)
                    rows = cur.fetchall()
                return pd.DataFrame(rows)
            return pd.read_sql_query(sql, conn)

    def has_active_setup_or_trade(
        self,
        index_key: str,
        direction: Optional[str] = None,
        signal_cooldown_minutes: int = 60,
        now_dt: Optional[datetime] = None,
    ) -> Optional[str]:
        """Enforce max 1 active setup/trade per index: returns 'ACTIVE_TRADE' or 'ACTIVE_SIGNAL' if locked."""
        now = now_dt or _now_ist()
        sql_open = self._ph(
            "SELECT id FROM trade_journal WHERE status IN ('PAPER_OPEN', 'LIVE_OPEN') AND index_key = ? LIMIT 1"
        )
        sql_sig = self._ph(
            """
            SELECT created_at, direction FROM trade_journal
            WHERE status = 'SIGNAL' AND index_key = ?
            ORDER BY id DESC LIMIT 5
            """
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql_open, (index_key,))
                    if cur.fetchone() is not None:
                        return "ACTIVE_TRADE"
                    cur.execute(sql_sig, (index_key,))
                    sig_rows = cur.fetchall()
            else:
                if conn.execute(sql_open, (index_key,)).fetchone() is not None:
                    return "ACTIVE_TRADE"
                sig_rows = conn.execute(sql_sig, (index_key,)).fetchall()

        for srow in sig_rows:
            s_dir = str(srow["direction"] or "")
            if direction and s_dir != direction:
                continue
            try:
                created_dt = datetime.strptime(str(srow["created_at"]), "%Y-%m-%d %H:%M:%S")
                if (now - created_dt).total_seconds() < signal_cooldown_minutes * 60:
                    return "ACTIVE_SIGNAL"
            except Exception:
                continue
        return None

    def has_recent_open_paper_trade(
        self,
        index_key: str,
        option_contract: str,
        max_age_seconds: int = 90,
        now_dt: Optional[datetime] = None,
    ) -> bool:
        """Prevent accidental duplicate paper entries for the same contract inside cooldown."""
        now = now_dt or _now_ist()
        sql = self._ph(
            """
            SELECT created_at FROM trade_journal
            WHERE status IN ('PAPER_OPEN', 'LIVE_OPEN') AND index_key = ? AND option_contract = ?
            ORDER BY id DESC LIMIT 1
            """
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, (index_key, option_contract))
                    row = cur.fetchone()
            else:
                row = conn.execute(sql, (index_key, option_contract)).fetchone()
        if not row:
            return False
        try:
            created_dt = datetime.strptime(str(row["created_at"]), "%Y-%m-%d %H:%M:%S")
            return (now - created_dt).total_seconds() < max_age_seconds
        except Exception:
            return False

    def trail_trade_stop_loss(
        self,
        trade_id: int,
        new_stop_loss: float,
        notes: str,
        mark_t1_hit: bool = True,
    ) -> None:
        """Update Stop Loss (e.g., to Breakeven after Target 1) and record milestone."""
        sql = self._ph(
            """
            UPDATE trade_journal
            SET stop_loss = ?, t1_hit = ?, notes = ?
            WHERE id = ?
            """
        )
        params = (round(float(new_stop_loss), 2), 1 if mark_t1_hit else 0, notes, int(trade_id))
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
            else:
                conn.execute(sql, params)
            conn.commit()

    def mark_trade_update_sent(
        self,
        trade_id: int,
        spot: float,
        opt_ltp: float,
        sent_at: Optional[datetime] = None,
    ) -> None:
        """Record timestamp & price of the latest 5-minute Telegram trade progress update."""
        ts = (sent_at or _now_ist()).strftime("%Y-%m-%d %H:%M:%S")
        sql = self._ph(
            """
            UPDATE trade_journal
            SET last_update_at = ?, last_notified_spot = ?, last_notified_ltp = ?
            WHERE id = ?
            """
        )
        params = (ts, round(float(spot), 2), round(float(opt_ltp), 2), int(trade_id))
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, params)
            else:
                conn.execute(sql, params)
            conn.commit()

    def claim_notification(
        self,
        dedup_key: str,
        category: str,
        min_interval_seconds: int = 0,
        payload_hash: str = "",
        now_dt: Optional[datetime] = None,
    ) -> bool:
        """Atomically reserve a persistent Telegram notification slot to eliminate duplicates.

        If min_interval_seconds <= 0, dedup_key can only be claimed once ever.
        If min_interval_seconds > 0, returns False while cooldown is active (or payload matches inside cooldown).
        """
        now = now_dt or _now_ist()
        now_str = now.strftime("%Y-%m-%d %H:%M:%S")
        sel_sql = self._ph("SELECT last_sent_at, payload_hash FROM telegram_notifications WHERE dedup_key = ?")
        upsert_sql = self._ph(
            """
            INSERT INTO telegram_notifications (dedup_key, category, last_sent_at, payload_hash)
            VALUES (?, ?, ?, ?)
            ON CONFLICT(dedup_key) DO UPDATE SET
                category = EXCLUDED.category,
                last_sent_at = EXCLUDED.last_sent_at,
                payload_hash = EXCLUDED.payload_hash
            """
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sel_sql, (dedup_key,))
                    existing = cur.fetchone()
                    if existing is not None:
                        if min_interval_seconds <= 0:
                            return False
                        try:
                            prev_dt = datetime.strptime(str(existing["last_sent_at"]), "%Y-%m-%d %H:%M:%S")
                            if (now - prev_dt).total_seconds() < min_interval_seconds:
                                return False
                        except Exception:
                            pass
                    cur.execute(upsert_sql, (dedup_key, category, now_str, payload_hash))
            else:
                existing = conn.execute(sel_sql, (dedup_key,)).fetchone()
                if existing is not None:
                    if min_interval_seconds <= 0:
                        return False
                    try:
                        prev_dt = datetime.strptime(str(existing["last_sent_at"]), "%Y-%m-%d %H:%M:%S")
                        if (now - prev_dt).total_seconds() < min_interval_seconds:
                            return False
                    except Exception:
                        pass
                conn.execute(upsert_sql, (dedup_key, category, now_str, payload_hash))
            conn.commit()
            return True

    def get_journal(self, limit: int = 100) -> pd.DataFrame:
        """Return recent journal rows as DataFrame."""
        sql = self._ph("SELECT * FROM trade_journal ORDER BY id DESC LIMIT ?")
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, (int(limit),))
                    rows = cur.fetchall()
                return pd.DataFrame(rows)
            return pd.read_sql_query(sql, conn, params=(int(limit),))

    def get_daily_pnl(self, target_date: Optional[str] = None) -> float:
        """Sum P&L for today (or specified YYYY-MM-DD) for daily loss guardrail."""
        day = target_date or _now_ist().strftime("%Y-%m-%d")
        sql = self._ph("SELECT COALESCE(SUM(pnl_inr), 0.0) AS total FROM trade_journal WHERE trade_date = ?")
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, (day,))
                    row = cur.fetchone()
            else:
                row = conn.execute(sql, (day,)).fetchone()
            return float(row["total"]) if row else 0.0

    def get_journal_stats(self) -> Dict[str, float]:
        """Compute summary statistics over closed/resolved journal trades."""
        df = self.get_journal(limit=500)
        if df.empty:
            return {"total_signals": 0, "closed_trades": 0, "win_rate": 0.0, "total_pnl": 0.0, "profit_factor": 0.0}

        closed = df[df["status"].isin(["TARGET_HIT", "SL_HIT", "CLOSED"])]
        if closed.empty:
            return {
                "total_signals": len(df),
                "closed_trades": 0,
                "win_rate": 0.0,
                "total_pnl": 0.0,
                "profit_factor": 0.0,
            }

        wins = closed[closed["pnl_inr"] > 0]["pnl_inr"].sum()
        losses = abs(closed[closed["pnl_inr"] < 0]["pnl_inr"].sum())
        win_count = int((closed["pnl_inr"] > 0).sum())
        pf = round(float(wins / losses), 2) if losses > 0 else (99.0 if wins > 0 else 0.0)
        return {
            "total_signals": int(len(df)),
            "closed_trades": int(len(closed)),
            "win_rate": round(win_count / len(closed) * 100.0, 1),
            "total_pnl": round(float(closed["pnl_inr"].sum()), 2),
            "profit_factor": pf,
        }

    def save_oi_snapshot(
        self,
        index_key: str,
        expiry: str,
        spot_price: float,
        pcr_oi: float,
        near_atm_pcr: float,
        max_pain: float,
        total_ce_oi: int,
        total_pe_oi: int,
        total_ce_chg_oi: int,
        total_pe_chg_oi: int,
        min_interval_seconds: int = 120,
    ) -> bool:
        """Persist an intraday OI/PCR snapshot if enough time elapsed since last snapshot."""
        now = _now_ist()
        check_sql = self._ph(
            """
            SELECT captured_at FROM oi_snapshots
            WHERE index_key = ? AND expiry = ?
            ORDER BY id DESC LIMIT 1
            """
        )
        ins_sql = self._ph(
            """
            INSERT INTO oi_snapshots (
                captured_at, trade_date, index_key, expiry, spot_price,
                pcr_oi, near_atm_pcr, max_pain,
                total_ce_oi, total_pe_oi, total_ce_chg_oi, total_pe_chg_oi
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """
        )
        ins_params = (
            now.strftime("%Y-%m-%d %H:%M:%S"),
            now.strftime("%Y-%m-%d"),
            index_key,
            expiry,
            round(float(spot_price), 2),
            round(float(pcr_oi), 2),
            round(float(near_atm_pcr), 2),
            round(float(max_pain), 2),
            int(total_ce_oi),
            int(total_pe_oi),
            int(total_ce_chg_oi),
            int(total_pe_chg_oi),
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(check_sql, (index_key, expiry))
                    last = cur.fetchone()
                    if last is not None:
                        last_dt = datetime.strptime(last["captured_at"], "%Y-%m-%d %H:%M:%S")
                        if (now - last_dt).total_seconds() < min_interval_seconds:
                            return False
                    cur.execute(ins_sql, ins_params)
            else:
                last = conn.execute(check_sql, (index_key, expiry)).fetchone()
                if last is not None:
                    last_dt = datetime.strptime(last["captured_at"], "%Y-%m-%d %H:%M:%S")
                    if (now - last_dt).total_seconds() < min_interval_seconds:
                        return False
                conn.execute(ins_sql, ins_params)
            conn.commit()
            return True

    def get_oi_history(self, index_key: str, limit: int = 200) -> pd.DataFrame:
        """Return historical saved OI/PCR snapshots for an index."""
        sql = self._ph(
            """
            SELECT * FROM oi_snapshots
            WHERE index_key = ?
            ORDER BY id DESC LIMIT ?
            """
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(sql, (index_key, int(limit)))
                    rows = cur.fetchall()
                df = pd.DataFrame(rows)
            else:
                df = pd.read_sql_query(sql, conn, params=(index_key, int(limit)))
        if not df.empty:
            df = df.iloc[::-1].reset_index(drop=True)
        return df

    def record_user_activity(
        self,
        session_id: str,
        user_email: str,
        user_name: str,
        auth_provider: str,
        event_type: str,
        detail: str = "",
        last_index: str = "NIFTY",
        last_timeframe: str = "5m",
        log_event: bool = True,
    ) -> None:
        """Upsert user session metrics and optionally append an audit event."""
        now_dt = _now_ist()
        now_str = now_dt.strftime("%Y-%m-%d %H:%M:%S")
        today_str = now_dt.strftime("%Y-%m-%d")
        pv_inc = 1 if event_type in ("LOGIN", "PAGE_VIEW") else 0
        act_inc = 1 if event_type not in ("LOGIN", "PAGE_VIEW", "HEARTBEAT") else 0

        upsert_sql = self._ph(
            """
            INSERT INTO user_sessions (
                session_id, user_email, user_name, auth_provider, session_date,
                first_seen_at, last_seen_at, page_views, actions_count, last_index, last_timeframe
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(session_id) DO UPDATE SET
                user_email = EXCLUDED.user_email,
                user_name = EXCLUDED.user_name,
                last_seen_at = EXCLUDED.last_seen_at,
                page_views = user_sessions.page_views + EXCLUDED.page_views,
                actions_count = user_sessions.actions_count + EXCLUDED.actions_count,
                last_index = EXCLUDED.last_index,
                last_timeframe = EXCLUDED.last_timeframe
            """
        )
        upsert_params = (
            session_id,
            user_email.lower(),
            user_name,
            auth_provider,
            today_str,
            now_str,
            now_str,
            pv_inc,
            act_inc,
            last_index,
            last_timeframe,
        )
        log_sql = self._ph(
            """
            INSERT INTO user_activity_logs (occurred_at, session_id, user_email, event_type, detail)
            VALUES (?, ?, ?, ?, ?)
            """
        )
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute(upsert_sql, upsert_params)
                    if log_event:
                        cur.execute(log_sql, (now_str, session_id, user_email.lower(), event_type, detail))
            else:
                conn.execute(upsert_sql, upsert_params)
                if log_event:
                    conn.execute(log_sql, (now_str, session_id, user_email.lower(), event_type, detail))
            conn.commit()

    def get_admin_insights(self, limit: int = 200) -> Dict[str, Any]:
        """Return user analytics, session history, DAU counts, audit logs, and P&L/trade performance."""
        today_str = _now_ist().strftime("%Y-%m-%d")
        with self._connect() as conn:
            if self.is_postgres:
                with conn.cursor() as cur:
                    cur.execute("SELECT * FROM user_sessions ORDER BY last_seen_at DESC LIMIT %s", (int(limit),))
                    sess_df = pd.DataFrame(cur.fetchall())
                    cur.execute("SELECT * FROM user_activity_logs ORDER BY id DESC LIMIT %s", (int(limit),))
                    act_df = pd.DataFrame(cur.fetchall())
                    cur.execute("SELECT * FROM trade_journal ORDER BY id ASC LIMIT 1000")
                    trades_df = pd.DataFrame(cur.fetchall())
            else:
                sess_df = pd.read_sql_query(
                    "SELECT * FROM user_sessions ORDER BY last_seen_at DESC LIMIT ?", conn, params=(int(limit),)
                )
                act_df = pd.read_sql_query(
                    "SELECT * FROM user_activity_logs ORDER BY id DESC LIMIT ?", conn, params=(int(limit),)
                )
                trades_df = pd.read_sql_query(
                    "SELECT * FROM trade_journal ORDER BY id ASC LIMIT 1000", conn
                )

        # Trading & P&L Performance Analytics
        pnl_summary: Dict[str, Any] = {
            "total_records": int(len(trades_df)),
            "open_paper_trades": 0,
            "active_signals": 0,
            "closed_trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": 0.0,
            "profit_factor": 0.0,
            "total_pnl": 0.0,
            "today_pnl": 0.0,
            "avg_pnl": 0.0,
            "best_trade": 0.0,
            "worst_trade": 0.0,
            "max_drawdown": 0.0,
        }
        equity_curve = pd.DataFrame()
        pnl_by_index = pd.DataFrame()
        pnl_by_status = pd.DataFrame()
        if not trades_df.empty:
            trades_df["pnl_inr"] = pd.to_numeric(trades_df["pnl_inr"], errors="coerce").fillna(0.0)
            pnl_summary["open_paper_trades"] = int(trades_df["status"].isin(["PAPER_OPEN", "LIVE_OPEN"]).sum())
            pnl_summary["active_signals"] = int((trades_df["status"] == "SIGNAL").sum())
            pnl_by_status = (
                trades_df.groupby("status", as_index=False)
                .agg(count=("id", "count"), total_pnl=("pnl_inr", "sum"))
                .sort_values("count", ascending=False)
                .reset_index(drop=True)
            )
            pnl_by_status["total_pnl"] = pnl_by_status["total_pnl"].round(2)

            closed_df = trades_df[trades_df["status"].isin(["TARGET_HIT", "SL_HIT", "CLOSED"])].copy()
            if not closed_df.empty:
                closed_df["cum_pnl"] = closed_df["pnl_inr"].cumsum().round(2)
                closed_df["peak"] = closed_df["cum_pnl"].cummax()
                closed_df["drawdown"] = (closed_df["cum_pnl"] - closed_df["peak"]).round(2)

                gross_wins = float(closed_df[closed_df["pnl_inr"] > 0]["pnl_inr"].sum())
                gross_losses = abs(float(closed_df[closed_df["pnl_inr"] < 0]["pnl_inr"].sum()))
                win_cnt = int((closed_df["pnl_inr"] > 0).sum())
                loss_cnt = int((closed_df["pnl_inr"] < 0).sum())
                n_closed = len(closed_df)
                today_closed = closed_df[closed_df["trade_date"] == today_str]

                pnl_summary.update(
                    {
                        "closed_trades": n_closed,
                        "wins": win_cnt,
                        "losses": loss_cnt,
                        "win_rate": round(win_cnt / n_closed * 100.0, 1),
                        "profit_factor": round(gross_wins / gross_losses, 2)
                        if gross_losses > 0
                        else (99.0 if gross_wins > 0 else 0.0),
                        "total_pnl": round(float(closed_df["pnl_inr"].sum()), 2),
                        "today_pnl": round(float(today_closed["pnl_inr"].sum()), 2),
                        "avg_pnl": round(float(closed_df["pnl_inr"].mean()), 2),
                        "best_trade": round(float(closed_df["pnl_inr"].max()), 2),
                        "worst_trade": round(float(closed_df["pnl_inr"].min()), 2),
                        "max_drawdown": round(float(abs(closed_df["drawdown"].min())), 2),
                    }
                )
                eq_cols = [
                    c for c in ["id", "trade_date", "closed_at", "index_key", "option_contract", "status", "pnl_inr", "cum_pnl", "drawdown"]
                    if c in closed_df.columns
                ]
                equity_curve = closed_df[eq_cols].reset_index(drop=True)

                closed_df["is_win"] = (closed_df["pnl_inr"] > 0).astype(int)
                pnl_by_index = (
                    closed_df.groupby("index_key", as_index=False)
                    .agg(
                        trades=("id", "count"),
                        wins=("is_win", "sum"),
                        total_pnl=("pnl_inr", "sum"),
                        avg_pnl=("pnl_inr", "mean"),
                    )
                    .sort_values("total_pnl", ascending=False)
                    .reset_index(drop=True)
                )
                pnl_by_index["win_rate"] = (pnl_by_index["wins"] / pnl_by_index["trades"] * 100.0).round(1)
                pnl_by_index["total_pnl"] = pnl_by_index["total_pnl"].round(2)
                pnl_by_index["avg_pnl"] = pnl_by_index["avg_pnl"].round(2)

        if sess_df.empty:
            return {
                "total_unique_users": 0,
                "active_sessions_today": 0,
                "total_sessions": 0,
                "total_events": int(len(act_df)),
                "users_summary": pd.DataFrame(),
                "recent_sessions": sess_df,
                "recent_activity": act_df,
                "daily_active_users": pd.DataFrame(),
                "pnl_summary": pnl_summary,
                "equity_curve": equity_curve,
                "pnl_by_index": pnl_by_index,
                "pnl_by_status": pnl_by_status,
            }

        users_summary = (
            sess_df.groupby(["user_email", "user_name", "auth_provider"], as_index=False)
            .agg(
                sessions=("session_id", "count"),
                page_views=("page_views", "sum"),
                actions=("actions_count", "sum"),
                first_seen=("first_seen_at", "min"),
                last_seen=("last_seen_at", "max"),
                last_index=("last_index", "first"),
            )
            .sort_values("last_seen", ascending=False)
            .reset_index(drop=True)
        )
        dau_df = (
            sess_df.groupby("session_date", as_index=False)
            .agg(unique_users=("user_email", "nunique"), sessions=("session_id", "count"))
            .sort_values("session_date")
            .reset_index(drop=True)
        )
        return {
            "total_unique_users": int(sess_df["user_email"].nunique()),
            "active_sessions_today": int((sess_df["session_date"] == today_str).sum()),
            "total_sessions": int(len(sess_df)),
            "total_events": int(len(act_df)),
            "users_summary": users_summary,
            "recent_sessions": sess_df,
            "recent_activity": act_df,
            "daily_active_users": dau_df,
            "pnl_summary": pnl_summary,
            "equity_curve": equity_curve,
            "pnl_by_index": pnl_by_index,
            "pnl_by_status": pnl_by_status,
        }


def _lookup_live_option_ltp(contract: str, oc_chain: Optional[pd.DataFrame]) -> Optional[float]:
    """Parse contract like 'NIFTY 25550 PE' and return current LTP from option chain."""
    if not contract or oc_chain is None or oc_chain.empty:
        return None
    parts = contract.strip().split()
    if len(parts) < 3:
        return None
    try:
        strike = float(parts[1])
        opt_type = parts[2].upper()
    except ValueError:
        return None

    matched = oc_chain[oc_chain["strike"] == strike]
    if matched.empty:
        return None
    col = "ce_ltp" if opt_type == "CE" else "pe_ltp" if opt_type == "PE" else ""
    if not col or col not in matched.columns:
        return None
    val = float(matched.iloc[0][col] or 0.0)
    return val if val > 0 else None


def enrich_journal_with_live_prices(
    journal_df: pd.DataFrame,
    spot_map: Dict[str, float],
    chain_map: Dict[Any, pd.DataFrame],
) -> pd.DataFrame:
    """Attach live Spot, live Option LTP, Premium Change, Charges, and Net P&L to journal rows."""
    if journal_df.empty:
        return journal_df

    df = journal_df.copy()
    live_spots = []
    live_ltps = []
    prem_chg_pts_list = []
    prem_chg_pct_list = []
    lot_sizes = []
    qtys = []
    charges_list = []
    live_pnls = []

    for _, row in df.iterrows():
        idx_k = str(row.get("index_key", ""))
        expiry = str(row.get("expiry") or "")
        status = str(row.get("status", ""))
        lots = int(row.get("lots") or 1)
        stored_lot = int(row.get("lot_size") or 0) if pd.notna(row.get("lot_size")) else 0
        eff_lot = stored_lot if stored_lot > 0 else get_effective_lot_size(idx_k, expiry or None)
        qty = lots * eff_lot
        lot_sizes.append(eff_lot)
        qtys.append(qty)

        entry_px = float(row.get("option_entry_price") or 0.0)
        exit_px = float(row.get("option_exit_price") or 0.0)
        cur_spot = spot_map.get(idx_k)
        live_spots.append(round(cur_spot, 2) if cur_spot is not None else None)

        chain = chain_map.get((idx_k, expiry)) if (expiry and (idx_k, expiry) in chain_map) else chain_map.get(idx_k)
        live_ltp = _lookup_live_option_ltp(str(row.get("option_contract", "")), chain)
        if status in ("SIGNAL", "PAPER_OPEN", "LIVE_OPEN"):
            mark_px = live_ltp if live_ltp is not None else entry_px
            chg_pts = round(live_ltp - entry_px, 2) if (entry_px > 0 and live_ltp is not None) else 0.0
            chg_pct = round(chg_pts / entry_px * 100.0, 2) if (entry_px > 0 and live_ltp is not None) else 0.0
            chg = estimate_fno_charges(entry_px, mark_px, qty) if entry_px > 0 else 0.0
            unrealized = (chg_pts * qty - chg) if (entry_px > 0 and live_ltp is not None) else 0.0
            live_ltps.append(round(live_ltp, 2) if live_ltp is not None else None)
            prem_chg_pts_list.append(chg_pts)
            prem_chg_pct_list.append(chg_pct)
            charges_list.append(round(chg, 2))
            live_pnls.append(round(unrealized, 2))
        else:
            ref_exit = exit_px if exit_px > 0 else (live_ltp or 0.0)
            chg_pts = round(ref_exit - entry_px, 2) if (entry_px > 0 and ref_exit > 0) else 0.0
            chg_pct = round(chg_pts / entry_px * 100.0, 2) if (entry_px > 0 and ref_exit > 0) else 0.0
            chg = estimate_fno_charges(entry_px, exit_px, qty) if (entry_px > 0 and exit_px > 0) else 0.0
            live_ltps.append(round(live_ltp, 2) if live_ltp is not None else None)
            prem_chg_pts_list.append(chg_pts)
            prem_chg_pct_list.append(chg_pct)
            charges_list.append(round(chg, 2))
            live_pnls.append(round(float(row.get("pnl_inr") or 0.0), 2))

    df["lot_size"] = lot_sizes
    df["qty"] = qtys
    df["live_spot"] = live_spots
    df["live_opt_ltp"] = live_ltps
    df["prem_chg_pts"] = prem_chg_pts_list
    df["prem_chg_pct"] = prem_chg_pct_list
    df["est_charges"] = charges_list
    df["live_net_pnl"] = live_pnls
    return df


class _DummyCtx:
    """Compatibility wrapper so SQLite connection works inside `with conn.cursor() ...` style."""

    def __init__(self, conn: sqlite3.Connection) -> None:
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        return self.conn

    def __exit__(self, exc_type, exc, tb) -> None:
        return None
