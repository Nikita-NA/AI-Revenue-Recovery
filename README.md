# AI Revenue Recovery

An agentic system that detects revenue at risk from failed subscription payments, diagnoses the root cause, decides the right recovery action, and executes a bounded recovery workflow, with a full audit trail.

## Screenshot

![Dashboard overview](./ss1.png)

## The Problem

Revenue loss from failed payments rarely happens for one clean reason.

A payment can fail because of a temporary bank server glitch, insufficient funds, an expired card, a failed OTP, or genuine cancellation, and each needs a different response. Most systems treat every failure the same way (retry blindly, or do nothing), leaking recoverable revenue.

This project builds an AI pipeline that diagnoses why a payment failed, decides the right recovery action for that specific cause, and executes it, all within hard-coded guardrails, not just LLM suggestions.

## What It Does

1. **Diagnose** - an AI agent reads a failed payment record and classifies the root cause (transient error, insufficient funds, expired card, failed authentication, etc.) using a decision playbook.
2. **Decide** - a second agent picks the exact recovery action: retry now, retry later, notify the customer, or escalate to a human, subject to code-enforced guardrails. If it chooses to notify the customer, it also drafts the actual message content in English and Hinglish.
3. **Execute** - the chosen action is simulated and logged (see note below).
4. **Audit** - every diagnosis, decision, and execution step is logged with full reasoning, queryable per payment.



## Note on Messaging: Fully Simulated

No real WhatsApp messages, emails, or payment retries are sent anywhere.

The AI generates realistic message content (subject/body, in English and Hinglish) and a chosen channel (WhatsApp/email), but this is only logged to the audit trail, not dispatched through any real messaging service.

Similarly, payment retries are simulated with a success rate weighted by failure type, rather than calling a live payment gateway. This demo focuses on the decision-making and guardrail system, which is the hard, novel part, rather than production messaging/payments integration, which is a separate, well-understood problem.

## Guardrails (Code-Enforced, Not LLM-Suggested)

- Payments over ₹5,000 are always escalated to a human, never sent automated WhatsApp/email/retry, regardless of what the AI suggests.
- Maximum 3 retry attempts per payment.
- Minimum 24 hours between customer contacts.
- Cancelled/paused subscriptions are never contacted or retried.

These rules are enforced in Python after the AI's response returns, so the AI cannot override them. Every action is bounded, explainable, and auditable.

## Results (Latest Batch, 60 synthetic payments)


| Metric               | Value      |
| -------------------- | ---------- |
| Payments processed   | 60         |
| Recovered            | 13 (21.7%) |
| Amount recovered     | ₹14,251.24 |
| AI decisions made    | 103        |
| Guardrail violations | 0          |


Recovery rate varies meaningfully by root cause, which is the point:


| Failure Code                                               | Recovery Rate                                                                                 |
| ---------------------------------------------------------- | --------------------------------------------------------------------------------------------- |
| `bank_server_timeout`                                      | 56% (transient, safe to auto-retry)                                                           |
| `insufficient_funds`                                       | 16% (needs customer action, correctly low)                                                    |
| `card_expired / issuer_declined / mandate_amount_exceeded` | 0% (needs customer to update payment method, correctly escalated/notified, not force-retried) |




## Tech Stack

- **Backend:** Python (FastAPI), SQLite
- **AI:** Google Gemini API (`gemini-3.1-flash-lite`) for diagnosis and decision reasoning, with retry/backoff for free-tier rate limits
- **Frontend:** React (Vite) dashboard
- **Payments:** Razorpay test-mode SDK (optional, not required to run)



## Running Locally



### 1. Setup

bash
git clone 
cd ai-revenue-recovery

python -m venv .venv
.venv\Scripts\Activate.ps1

pip install -r requirements.txt
copy .env.example .env


Add your free Gemini API key (from [aistudio.google.com](https://aistudio.google.com)) to `.env`.

### 2. Seed the database (one-time)

bash
python generate_data.py


### 3. Start the backend

bash
uvicorn backend.main:app --reload --port 8000


### 4. Start the frontend

bash
cd frontend
npm install
npm run dev


Open `http://localhost:5173` and click "Run Recovery Batch".

Or run the pipeline directly from the CLI:

bash python run_batch.py

## Architecture


Failed Payment → Diagnosis Agent (Gemini) → Decision Agent (Gemini + Python guardrails) → Executor (simulated) → Audit Log → Batch Report
