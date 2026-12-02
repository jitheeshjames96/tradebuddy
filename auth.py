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


def require_google_auth() -> AuthenticatedUser:
    """Enforce Google login when configured; fail closed if AUTH_REQUIRED=true."""
    admin_emails = parse_admin_emails(get_config_value("ADMIN_EMAILS"))
    auth_required = get_config_value("AUTH_REQUIRED", "false").lower() == "true"

    if is_google_oidc_configured():
        user_obj = getattr(st, "user", None)
        is_logged_in = bool(user_obj and getattr(user_obj, "is_logged_in", False))
        if not is_logged_in:
            st.markdown("## 🔐 TradeBuddy — Sign In Required")
            st.info("Please sign in with your Google account to access Indian Indices Options Setup.")
            provider = get_oidc_provider_name()
            if st.button("🔑 Sign in with Google", type="primary", width="content"):
                st.login(provider)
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
