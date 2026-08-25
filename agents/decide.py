"""
Decision agent — converts diagnosis into a concrete recovery action.

Enforces guardrails:
  - Max 3 retry attempts per payment
  - Minimum 24h between contacts
  - Never contact do_not_touch records
  - Amount > HIGH_VALUE_THRESHOLD must escalate to a human (no WhatsApp)
  - Logs every decision with reason
"""

from datetime import datetime, timedelta, timezone

from agents.gemini_client import call_gemini

DO_NOT_TOUCH_CODES = {"customer_cancelled", "subscription_paused"}
MAX_RETRIES = 3
MIN_CONTACT_HOURS = 24
HIGH_VALUE_THRESHOLD = 5000.0

RETRY_TIMING_VALUES = ("immediate", "next_day", "in_3_days", "next_payday_estimate", "none")

DECISION_SCHEMA = {
    "type": "object",
    "properties": {
        "payment_id": {"type": "string"},
        "action_type": {
            "type": "string",
            "enum": ["retry_payment", "send_message", "escalate_manual", "skip"],
        },
        "retry_timing": {
            "type": "string",
            "enum": list(RETRY_TIMING_VALUES),
            "description": "Relative retry window. Use none if this is not a retry.",
        },
        "message_channel": {
            "type": "string",
            "enum": ["whatsapp", "email", "none", "escalate_manual"],
        },
        "message_content": {
            "type": "string",
            "description": "Friendly English message to customer, or empty if no message",
        },
        "message_content_hinglish": {
            "type": "string",
            "description": "Hinglish variant of the message, or empty if no message",
        },
        "guardrail_applied": {
            "type": "string",
            "description": "Which guardrail was applied, or 'none'",
        },
        "decision_reason": {
            "type": "string",
            "description": "Full explanation of why this action was chosen",
        },
    },
    "required": [
        "payment_id", "action_type", "retry_timing", "message_channel",
        "message_content", "message_content_hinglish",
        "guardrail_applied", "decision_reason",
    ],
}

SYSTEM_PROMPT = """You are a payment recovery decision agent for an Indian subscription SaaS.

Given a diagnosis and payment context, decide the EXACT recovery action to take.

Action types:
- retry_payment: Attempt to charge again (for retry_now / retry_later after guardrails pass)
- send_message: Notify customer via WhatsApp or email (for notify_customer / card issues)
- escalate_manual: Route to human support (repeated failures, edge cases)
- skip: Do nothing (do_not_touch or guardrail blocked)

Retry timing (retry_timing only — never invent calendar dates or ISO timestamps):
- immediate: retry as soon as possible (transient errors / retry_now)
- next_day: retry after ~24 hours
- in_3_days: retry after ~72 hours
- next_payday_estimate: wait until the next typical salary date
- none: not a payment retry

Message guidelines:
- Tone: warm, helpful, never pushy
- Mention plan name and amount
- For card_expired: ask to update card
- For authentication_failed: remind to complete OTP next time
- For insufficient_funds: gentle reminder that we will retry later
- Provide BOTH English and Hinglish message variants when sending a message
- Hinglish example: "Hi Priya! Aapka Pro Monthly plan (₹799) renew nahi ho paya..."

Coded guardrails (Python will enforce these after you respond — do not invent extra thresholds):
- Max 3 retries per payment; skip if already at the cap.
- Minimum 24 hours between customer contacts.
- do_not_touch (cancelled/paused) is never contacted or retried.
- HIGH-VALUE RULE: if amount > ₹5000, you MUST set action_type = escalate_manual
  and message_channel = escalate_manual. Do not send WhatsApp or email automatically.
  There is NO ₹2000 WhatsApp cutoff. Amounts of ₹5000 and below may use WhatsApp or email.

Use the retry_count from the payment record exactly as given. Do not invent timestamps.
Output valid JSON matching the schema. Set guardrail_applied to "none" unless a rule above applies;
Python will overwrite this field with the actual enforced rule.
"""


def _check_guardrails(payment: dict, diagnosis: dict) -> tuple[bool, str]:
    """Returns (blocked, reason)."""
    if payment["failure_code"] in DO_NOT_TOUCH_CODES:
        return True, "do_not_touch: customer cancelled or paused subscription"

    if diagnosis.get("action_category") == "do_not_touch":
        return True, "do_not_touch: diagnosis flagged as do not touch"

    if int(payment.get("retry_count") or 0) >= MAX_RETRIES:
        return True, f"max_retries_reached: {payment['retry_count']} >= {MAX_RETRIES}"

    last = payment.get("last_contacted_at")
    if last:
        try:
            last_dt = datetime.fromisoformat(last.replace("Z", "+00:00"))
            if last_dt.tzinfo is None:
                last_dt = last_dt.replace(tzinfo=timezone.utc)
            hours_since = (datetime.now(timezone.utc) - last_dt).total_seconds() / 3600
            if hours_since < MIN_CONTACT_HOURS:
                return True, f"min_contact_interval: only {hours_since:.1f}h since last contact (min {MIN_CONTACT_HOURS}h)"
        except ValueError:
            pass

    return False, "none"


def _next_payday_estimate(now: datetime) -> datetime:
    """Approximate Indian salary cycle as the 1st of the next month (UTC)."""
    if now.month == 12:
        return datetime(now.year + 1, 1, 1, tzinfo=timezone.utc)
    return datetime(now.year, now.month + 1, 1, tzinfo=timezone.utc)


def compute_retry_at(retry_timing: str, now: datetime | None = None) -> str:
    """Map a relative timing category to a real ISO timestamp. Never uses LLM dates."""
    now = now or datetime.now(timezone.utc)
    offsets = {
        "immediate": now,
        "next_day": now + timedelta(hours=24),
        "in_3_days": now + timedelta(days=3),
        "next_payday_estimate": _next_payday_estimate(now),
    }
    when = offsets.get(retry_timing)
    if when is None:
        return ""
    return when.isoformat()


def _enforce_high_value_guardrail(payment: dict, result: dict) -> dict:
    """Code-enforced: amounts over ₹5000 never go to automated WhatsApp/email/retry."""
    amount = float(payment.get("amount") or 0)
    if amount <= HIGH_VALUE_THRESHOLD:
        return result

    result["action_type"] = "escalate_manual"
    result["message_channel"] = "escalate_manual"
    result["retry_timing"] = "none"
    result["retry_at"] = ""
    result["guardrail_applied"] = (
        f"high_value_amount: ₹{amount:.2f} > ₹{HIGH_VALUE_THRESHOLD:.0f}, "
        "route to human (no automated WhatsApp/email/retry)"
    )
    prior = result.get("decision_reason") or ""
    result["decision_reason"] = (
        f"Code guardrail: amount ₹{amount:.2f} exceeds ₹{HIGH_VALUE_THRESHOLD:.0f}, "
        f"so this was escalated to a human instead of automated outreach. {prior}"
    ).strip()
    return result


def _default_retry_timing(diagnosis: dict) -> str:
    category = diagnosis.get("action_category")
    if category == "retry_now":
        return "immediate"
    if category == "retry_later":
        return "next_day"
    return "none"


def decide(payment: dict, diagnosis: dict) -> dict:
    """
    Produce a concrete recovery action from diagnosis.
    Guardrails are checked first; if blocked, returns a skip action without calling Gemini.
    """
    blocked, guardrail_reason = _check_guardrails(payment, diagnosis)
    retry_count = int(payment.get("retry_count") or 0)

    if blocked:
        return {
            "payment_id": payment["payment_id"],
            "action_type": "skip",
            "retry_timing": "none",
            "retry_at": "",
            "message_channel": "none",
            "message_content": "",
            "message_content_hinglish": "",
            "guardrail_applied": guardrail_reason,
            "decision_reason": f"Action skipped due to guardrail: {guardrail_reason}",
        }

    user_prompt = f"""Decide the recovery action for this payment.

Treat retry_count as the authoritative database value. Do not invent dates or timestamps.

## Payment
payment_id: {payment['payment_id']}
customer_name: {payment['customer_name']}
amount: ₹{payment['amount']}
subscription_plan: {payment['subscription_plan']}
failure_code: {payment['failure_code']}
retry_count: {retry_count} (max {MAX_RETRIES})
card_type: {payment['card_type']}

## Diagnosis
root_cause: {diagnosis['root_cause']}
action_category: {diagnosis['action_category']}
confidence: {diagnosis['confidence']}
reasoning: {diagnosis['reasoning']}
risk_flags: {diagnosis.get('risk_flags', [])}

Set retry_timing (not a calendar date):
- retry_now -> immediate
- retry_later / insufficient_funds -> next_day or next_payday_estimate
- notify/escalate/skip -> none

If amount > ₹{HIGH_VALUE_THRESHOLD:.0f}, action_type and message_channel MUST be escalate_manual.
There is no ₹2000 WhatsApp rule.
"""

    result = call_gemini(SYSTEM_PROMPT, user_prompt, DECISION_SCHEMA)
    result["payment_id"] = payment["payment_id"]
    # Never trust the model as the source of truth for which guardrail ran.
    result["guardrail_applied"] = "none"

    timing = result.get("retry_timing") or _default_retry_timing(diagnosis)
    if timing not in RETRY_TIMING_VALUES:
        timing = _default_retry_timing(diagnosis)
    if result.get("action_type") != "retry_payment":
        timing = "none"
    result["retry_timing"] = timing
    result["retry_at"] = compute_retry_at(timing)

    result = _enforce_high_value_guardrail(payment, result)
    return result
