"""
Executor agent — simulates (and optionally runs) the chosen recovery action.

Simulates outcomes with failure-code-weighted success rates.
Optionally calls Razorpay test API for live retry demo.
"""

import json
import os
import random
from datetime import datetime, timezone

from dotenv import load_dotenv

load_dotenv()

# Realistic recovery success rates by failure code
SUCCESS_RATES = {
    "insufficient_funds": 0.55,
    "bank_server_timeout": 0.85,
    "card_expired": 0.15,
    "issuer_declined": 0.10,
    "authentication_failed": 0.40,
    "mandate_amount_exceeded": 0.20,
    "customer_cancelled": 0.0,
    "subscription_paused": 0.0,
}


def _try_razorpay_retry(payment: dict) -> dict | None:
    """
    Attempt a real Razorpay test-mode payment retry if credentials are configured.
    Returns API response dict or None if skipped/unavailable.
    """
    key_id = os.getenv("RAZORPAY_KEY_ID", "")
    key_secret = os.getenv("RAZORPAY_KEY_SECRET", "")

    if not key_id or not key_secret or key_id.startswith("rzp_test_xxx"):
        return None

    try:
        import razorpay

        client = razorpay.Client(auth=(key_id, key_secret))
        # Test-mode: fetch payment status (safe read-only demo call)
        # Real retry would use client.payment.capture() on an authorized payment
        result = client.payment.fetch(payment["payment_id"])
        return {"razorpay_status": result.get("status"), "demo": "fetch_only"}
    except Exception as exc:
        return {"razorpay_error": str(exc), "demo": "fetch_failed"}


def execute(payment: dict, decision: dict) -> dict:
    """
    Execute the decided action (simulated) and return execution result.
    """
    action = decision["action_type"]
    failure_code = payment["failure_code"]
    amount = payment["amount"]
    now = datetime.now(timezone.utc).isoformat()

    if action == "skip":
        return {
            "payment_id": payment["payment_id"],
            "executed_action": "skip",
            "outcome": "skipped",
            "recovered": False,
            "recovery_amount": 0,
            "log": decision["decision_reason"],
            "timestamp": now,
        }

    if action == "escalate_manual":
        return {
            "payment_id": payment["payment_id"],
            "executed_action": "escalate_manual",
            "outcome": "escalated",
            "recovered": False,
            "recovery_amount": 0,
            "log": f"Routed to manual support queue. Reason: {decision['decision_reason']}",
            "timestamp": now,
        }

    if action == "send_message":
        channel = decision.get("message_channel", "email")
        msg = decision.get("message_content", "")
        msg_hi = decision.get("message_content_hinglish", "")
        log = (
            f"[SIMULATED] Sent {channel} message to {payment['customer_name']}:\n"
            f"  EN: {msg}\n"
            f"  HI: {msg_hi}"
        )
        # Messages alone rarely recover immediately — small chance
        success_rate = SUCCESS_RATES.get(failure_code, 0.2) * 0.3
        recovered = random.random() < success_rate
        return {
            "payment_id": payment["payment_id"],
            "executed_action": f"send_message_{channel}",
            "outcome": "recovered" if recovered else "still_failed",
            "recovered": recovered,
            "recovery_amount": amount if recovered else 0,
            "log": log,
            "timestamp": now,
        }

    if action == "retry_payment":
        success_rate = SUCCESS_RATES.get(failure_code, 0.3)
        recovered = random.random() < success_rate

        razorpay_result = _try_razorpay_retry(payment) if recovered else None
        log_parts = [
            f"[SIMULATED] Payment retry for {payment['payment_id']}",
            f"  failure_code: {failure_code}, success_rate: {success_rate:.0%}",
            f"  result: {'SUCCESS' if recovered else 'FAILED'}",
        ]
        if razorpay_result:
            log_parts.append(f"  razorpay: {json.dumps(razorpay_result)}")

        return {
            "payment_id": payment["payment_id"],
            "executed_action": "retry_payment",
            "outcome": "recovered" if recovered else "still_failed",
            "recovered": recovered,
            "recovery_amount": amount if recovered else 0,
            "log": "\n".join(log_parts),
            "timestamp": now,
            "razorpay": razorpay_result,
        }

    return {
        "payment_id": payment["payment_id"],
        "executed_action": "unknown",
        "outcome": "error",
        "recovered": False,
        "recovery_amount": 0,
        "log": f"Unknown action type: {action}",
        "timestamp": now,
    }
