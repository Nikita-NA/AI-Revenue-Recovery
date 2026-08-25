"""
Diagnosis agent — maps a failed payment to root cause and action category.

Uses Gemini with structured JSON output and an embedded decision playbook.
"""

from agents.gemini_client import call_gemini

DECISION_PLAYBOOK = """
## Failure Code Playbook

| failure_code              | likely_root_cause                          | action_category |
|---------------------------|--------------------------------------------|-----------------|
| insufficient_funds        | Temporary low balance; salary cycle timing   | retry_later     |
| bank_server_timeout       | Transient infra issue at bank/NPCI          | retry_now       |
| card_expired              | Outdated card on file                       | notify_customer |
| issuer_declined           | Bank risk block or policy decline           | notify_customer |
| authentication_failed     | Customer did not complete OTP/3DS           | notify_customer |
| mandate_amount_exceeded   | Mandate limit lower than charge amount      | notify_customer |
| customer_cancelled        | Customer explicitly cancelled               | do_not_touch    |
| subscription_paused       | Customer paused subscription voluntarily    | do_not_touch    |

## Action Categories
- retry_now: Safe to retry immediately (transient errors)
- retry_later: Retry after 24-72h (balance/timing issues)
- notify_customer: Send a friendly message asking customer to update/fix
- escalate: Manual review needed (fraud, repeated failures)
- do_not_touch: Never contact or retry — respect customer intent
"""

DIAGNOSIS_SCHEMA = {
    "type": "object",
    "properties": {
        "payment_id": {"type": "string"},
        "root_cause": {"type": "string", "description": "Concise root cause analysis"},
        "action_category": {
            "type": "string",
            "enum": ["retry_now", "retry_later", "notify_customer", "escalate", "do_not_touch"],
        },
        "confidence": {"type": "number", "description": "0.0 to 1.0 confidence score"},
        "reasoning": {"type": "string", "description": "Step-by-step reasoning for the diagnosis"},
        "risk_flags": {
            "type": "array",
            "items": {"type": "string"},
            "description": "Any red flags (e.g. high retry count, do_not_touch)",
        },
    },
    "required": ["payment_id", "root_cause", "action_category", "confidence", "reasoning", "risk_flags"],
}

SYSTEM_PROMPT = f"""You are a payment recovery diagnosis agent for an Indian subscription business.

Your job: given one failed payment record, diagnose the root cause and recommend an action category using the playbook below.

{DECISION_PLAYBOOK}

Rules:
- Always follow the playbook mapping unless strong evidence suggests otherwise.
- customer_cancelled and subscription_paused MUST be do_not_touch.
- The payment record includes an authoritative retry_count from the database. Use that exact integer in your reasoning. Never assume, invent, or round it (including never assuming 0).
- If retry_count >= 3, add "max_retries_reached" to risk_flags and lean toward escalate.
- Be concise but thorough in reasoning.
- Output valid JSON matching the schema exactly.
"""


def diagnose(payment: dict) -> dict:
    """Run diagnosis on a single failed payment record. Returns structured diagnosis dict."""
    retry_count = int(payment.get("retry_count") or 0)

    user_prompt = f"""Diagnose this failed payment.

Treat the fields below as the source of truth from the database. Do not substitute different values.

payment_id: {payment['payment_id']}
customer_name: {payment['customer_name']}
amount: ₹{payment['amount']}
subscription_plan: {payment['subscription_plan']}
failure_code: {payment['failure_code']}
failure_reason: {payment['failure_reason']}
retry_count: {retry_count}
card_type: {payment['card_type']}
last_contacted_at: {payment.get('last_contacted_at') or 'never'}
timestamp: {payment['timestamp']}

In your reasoning, cite retry_count as {retry_count} (the current database value at diagnosis time).
"""

    result = call_gemini(SYSTEM_PROMPT, user_prompt, DIAGNOSIS_SCHEMA)
    result["payment_id"] = payment["payment_id"]
    # Keep the DB value on the audit record even if the model misstates it in prose.
    result["retry_count"] = retry_count
    return result
