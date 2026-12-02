"""Google OIDC Authentication Gate & Role-Based Admin Access Control."""

from dataclasses import dataclass
from typing import List, Set

import streamlit as st

from data.broker_adapter import get_config_value


@dataclass(frozen=True)
class AuthenticatedUser:
    """Normalized authenticated user identity."""

    email: str
    name: str
    picture: str
    provider: str  # "google" | "local_dev"
    is_admin: bool


def parse_admin_emails(raw: str) -> Set[str]:
    """Parse comma-separated admin email list into lowercase normalized set."""
    if not raw:
        return set()
    return {e.strip().lower() for e in raw.split(",") if e.strip()}


def is_google_oidc_configured() -> bool:
    """Return True when Streamlit [auth] OIDC secrets + Authlib are configured."""
    try:
        if "auth" not in st.secrets:
            return False
        auth_sec = st.secrets["auth"]
        # Supports either [auth] client_id or [auth.google] client_id
        if "client_id" in auth_sec and "client_secret" in auth_sec:
            return bool(auth_sec["client_id"] and auth_sec["client_secret"])
        if "google" in auth_sec:
            g = auth_sec["google"]
            return bool(g.get("client_id") and g.get("client_secret"))
        return False
    except Exception:
        return False


def get_oidc_provider_name() -> str | None:
    """Return 'google' if [auth.google] is configured, else None for default [auth]."""
    try:
        auth_sec = st.secrets.get("auth", {})
        if "google" in auth_sec:
            return "google"
    except Exception:
        pass
    return None


_AUTH_CSS = """
<style>
section[data-testid="stSidebar"],
button[data-testid="stSidebarCollapsedControl"] {
    display: none;
}

:root {
    --tb-surface: #0b111b;
    --tb-card-bg: #111927;
    --tb-card-elev: #172234;
    --tb-border: #334766;
    --tb-text: #f1f5f9;
    --tb-muted: #cbd5e1;
    --tb-accent: #2dd4bf;
    --tb-accent-soft: #134e4a;
}

@scope (.tb-auth-shell) {
    :scope {
        max-width: 760px;
        margin: 1.5rem auto 1rem auto;
        padding: 2rem 2.2rem 1.75rem 2.2rem;
        border-radius: 18px;
        border: 1px solid var(--tb-border);
        background: linear-gradient(155deg, var(--tb-card-bg) 0%, var(--tb-surface) 100%);
        box-shadow: 0 24px 60px rgba(0, 0, 0, 0.55);
        color: var(--tb-text);
    }
    .tb-badge-row {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 0.75rem;
        margin-bottom: 1.1rem;
        flex-wrap: wrap;
    }
    .tb-pill {
        display: inline-flex;
        align-items: center;
        gap: 0.45rem;
        padding: 0.3rem 0.75rem;
        border-radius: 999px;
        font-size: 0.78rem;
        font-weight: 600;
        letter-spacing: 0.04em;
        text-transform: uppercase;
        color: #99f6e4;
        background: var(--tb-accent-soft);
        border: 1px solid var(--tb-accent);
    }
    .tb-env-chip {
        font-size: 0.78rem;
        color: var(--tb-muted);
        border: 1px solid var(--tb-border);
        padding: 0.25rem 0.65rem;
        border-radius: 999px;
    }
    .tb-hero-title {
        margin: 0 0 0.55rem 0;
        font-size: clamp(1.65rem, 2.8vw, 2.2rem);
        font-weight: 750;
        line-height: 1.2;
        color: var(--tb-text);
    }
    .tb-hero-sub {
        margin: 0 0 1.4rem 0;
        font-size: 0.98rem;
        line-height: 1.55;
        color: var(--tb-muted);
    }
    .tb-feature-grid {
        display: grid;
        grid-template-columns: repeat(auto-fit, minmax(210px, 1fr));
        gap: 0.85rem;
        margin-bottom: 0.35rem;
    }
    .tb-feature-item {
        padding: 0.9rem 1rem;
        border-radius: 12px;
        background: var(--tb-card-elev);
        border: 1px solid var(--tb-border);
    }
    .tb-feature-head {
        display: flex;
        align-items: center;
        gap: 0.45rem;
        font-weight: 650;
        font-size: 0.9rem;
        color: var(--tb-text);
        margin-bottom: 0.25rem;
    }
    .tb-feature-desc {
        font-size: 0.82rem;
        line-height: 1.4;
        color: var(--tb-muted);
    }
}

@media (forced-colors: active) {
    .tb-auth-shell,
    .tb-feature-item,
    .tb-pill,
    .tb-env-chip {
        border: 2px solid ButtonText;
        background: Canvas;
        color: CanvasText;
    }
}
</style>
"""


def _render_login_gate(provider: str | None) -> None:
    """Render an institutional, high-contrast Google sign-in experience."""
    st.markdown(_AUTH_CSS, unsafe_allow_html=True)
    _, mid_col, _ = st.columns([0.8, 2.4, 0.8])
    with mid_col:
        st.markdown(
            """
            <section class="tb-auth-shell" aria-label="TradeBuddy Authentication">
              <div class="tb-badge-row">
                <span class="tb-pill"><span aria-hidden="true">📈</span> TradeBuddy Terminal</span>
                <span class="tb-env-chip"><span aria-hidden="true">🔒</span> Google OIDC Verified Access</span>
              </div>
              <h1 class="tb-hero-title">Indian Indices Options Command Center</h1>
              <p class="tb-hero-sub">
                Multi-timeframe Smart Money Concepts (BOS, CHoCH, FVG, Order &amp; Breaker Blocks),
                live NSE Option Chain PCR &amp; OI Walls, Risk Sizing, and Automated Telegram Trade Lifecycle Alerts.
              </p>
              <div class="tb-feature-grid">
                <div class="tb-feature-item">
                  <div class="tb-feature-head"><span aria-hidden="true">🎯</span> Confluence &amp; Gating</div>
                  <div class="tb-feature-desc">Weighted -100 to +100 scoring across NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY &amp; SENSEX.</div>
                </div>
                <div class="tb-feature-item">
                  <div class="tb-feature-head"><span aria-hidden="true">🛡️</span> Automated SL &amp; Targets</div>
                  <div class="tb-feature-desc">Real-time Spot SL / Target 1 breakeven trailing, Target 2 exit &amp; 5-min Telegram tracking.</div>
                </div>
                <div class="tb-feature-item">
                  <div class="tb-feature-head"><span aria-hidden="true">🌍</span> Overnight Global Desk</div>
                  <div class="tb-feature-desc">07:45 AM &amp; 15:45 PM IST briefs tracking GIFT Nifty, ES=F, NQ=F, VIX &amp; Brent Crude.</div>
                </div>
              </div>
            </section>
            """,
            unsafe_allow_html=True,
        )
        if st.button("🔐 Continue with Google", type="primary", width="stretch"):
            st.login(provider)
        st.caption(
            "All sessions and workspace activity are securely audited in TradeBuddy backend storage. "
            "Administrative insights remain restricted to authorized administrator emails."
        )


def require_google_auth() -> AuthenticatedUser:
    """Enforce Google login when configured; fail closed if AUTH_REQUIRED=true."""
    admin_emails = parse_admin_emails(get_config_value("ADMIN_EMAILS"))
    auth_required = get_config_value("AUTH_REQUIRED", "false").lower() == "true"

    if is_google_oidc_configured():
        user_obj = getattr(st, "user", None)
        is_logged_in = bool(user_obj and getattr(user_obj, "is_logged_in", False))
        if not is_logged_in:
            provider = get_oidc_provider_name()
            _render_login_gate(provider)
            st.stop()

        email = str(getattr(user_obj, "email", "") or "").strip().lower()
        name = str(getattr(user_obj, "name", "") or email.split("@")[0] or "Trader")
        picture = str(getattr(user_obj, "picture", "") or "")
        return AuthenticatedUser(
            email=email,
            name=name,
            picture=picture,
            provider="google",
            is_admin=(email in admin_emails) if admin_emails else False,
        )

    if auth_required:
        st.error(
            "🔒 Google Authentication is required (`AUTH_REQUIRED=true`), but `[auth]` secrets are missing. "
            "Configure Google OAuth credentials in Streamlit Secrets."
        )
        st.stop()

    # Local dev / test fallback when Google OIDC [auth] secrets are not configured yet
    dev_email = get_config_value("DEV_USER_EMAIL", "local-dev@localhost").lower()
    is_admin = (dev_email in admin_emails) if admin_emails else True
    return AuthenticatedUser(
        email=dev_email,
        name="Local Dev Mode",
        picture="",
        provider="local_dev",
        is_admin=is_admin,
    )
