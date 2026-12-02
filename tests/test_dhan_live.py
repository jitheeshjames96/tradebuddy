"""Unit tests for DhanHQ v2 token validation, securityId resolution, and live order placement."""

from unittest.mock import MagicMock, patch

import pandas as pd

from data.broker_adapter import DhanBrokerAdapter


def test_dhan_verify_connection_and_funds():
    adapter = DhanBrokerAdapter("1100012345", "ey-test-token")
    prof_resp = MagicMock(status_code=200)
    prof_resp.json.return_value = {"dhanClientId": "1100012345", "tokenValidity": "2026-12-03 10:00", "status": "ACTIVE"}
    fund_resp = MagicMock(status_code=200)
    fund_resp.json.return_value = {"availabelBalance": 48500.5, "utilizedAmount": 1200.0}

    with patch("data.broker_adapter.requests.get", side_effect=[prof_resp, fund_resp]):
        res = adapter.verify_connection()

    assert res["ok"] is True
    assert res["client_id"] == "1100012345"
    assert res["available_balance"] == 48500.5


def test_dhan_resolve_security_id_and_place_order():
    adapter = DhanBrokerAdapter("1100012345", "ey-test-token")
    csv_text = (
        "EXCH_ID,SEGMENT,SECURITY_ID,EXCHANGE_TRADE_SYMBOL,SYMBOL_NAME,UNDERLYING_SYMBOL,"
        "INSTRUMENT_TYPE,OPTION_TYPE,STRIKE_PRICE,EXPIRY_DATE\n"
        "NSE,D,49081,NIFTY08DEC25600CE,NIFTY,NIFTY,OPTIDX,CE,25600.0,2026-12-08\n"
        "NSE,D,49082,NIFTY08DEC25600PE,NIFTY,NIFTY,OPTIDX,PE,25600.0,2026-12-08\n"
    )
    inst_resp = MagicMock(status_code=200, text=csv_text)
    inst_resp.raise_for_status = MagicMock()

    with patch("data.broker_adapter.requests.get", return_value=inst_resp):
        sec_id, seg, sym = adapter.resolve_option_security_id("NIFTY", "08-Dec-2026", 25600.0, "PE")

    assert sec_id == "49082"
    assert seg == "NSE_FNO"
    assert sym == "NIFTY08DEC25600PE"

    order_resp = MagicMock(status_code=200, text='{"orderId":"778899","orderStatus":"PENDING"}')
    order_resp.json.return_value = {"orderId": "778899", "orderStatus": "PENDING"}
    with patch("data.broker_adapter.requests.post", return_value=order_resp) as mock_post:
        ores = adapter.place_option_order(sec_id, seg, "BUY", 65, order_type="MARKET", product_type="INTRADAY")

    assert ores["ok"] is True
    assert ores["order_id"] == "778899"
    sent_payload = mock_post.call_args.kwargs["json"]
    assert sent_payload["quantity"] == 65
    assert sent_payload["exchangeSegment"] == "NSE_FNO"
    assert sent_payload["transactionType"] == "BUY"

