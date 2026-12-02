"""Standalone CLI job to send Pre-Market & Post-15:40 Global + GIFT Nifty Brief to Telegram."""

import os
import sys

from dotenv import load_dotenv

from alerts import send_telegram_message
from analysis.premarket import build_premarket_brief, format_premarket_telegram

load_dotenv()


def main() -> int:
    token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = (os.getenv("TELEGRAM_CHANNEL_ID", "") or os.getenv("TELEGRAM_CHAT_ID", "")).strip()

    brief = build_premarket_brief()
    message = format_premarket_telegram(brief)
    print(message)

    if not token or not chat_id:
        print("Skipping Telegram send: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID/CHANNEL_ID not set.")
        return 0

    ok, info = send_telegram_message(token, chat_id, message)
    print("Telegram status:", ok, info)
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
