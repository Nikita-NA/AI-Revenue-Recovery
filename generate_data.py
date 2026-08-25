"""
Generate 60 synthetic failed-payment records with realistic distributions.

Run: python generate_data.py
"""

import random
import uuid
from datetime import datetime, timedelta, timezone

from dotenv import load_dotenv

from database import db_session, init_db

load_dotenv()

# Weighted failure-code distribution (realistic for Indian subscriptions)
FAILURE_CODES = [
    ("insufficient_funds", 22),       # ~37%
    ("bank_server_timeout", 15),      # ~25%
    ("card_expired", 6),
    ("issuer_declined", 6),
    ("authentication_failed", 5),
    ("mandate_amount_exceeded", 3),
    ("customer_cancelled", 2),        # do_not_touch
    ("subscription_paused", 1),         # do_not_touch
]

FAILURE_REASONS = {
    "insufficient_funds": [
        "Account balance below debit amount at time of charge",
        "Insufficient balance — NACH debit returned",
        "Low balance on linked savings account",
    ],
    "bank_server_timeout": [
        "Bank server did not respond within 30s",
        "NPCI gateway timeout during mandate pull",
        "Intermittent connectivity issue with issuer bank",
    ],
    "card_expired": [
        "Card expiry date passed — auto-debit blocked",
        "Expired debit card on file",
    ],
    "issuer_declined": [
        "Issuer bank declined without specific reason",
        "Risk hold placed by issuing bank",
        "International transaction block on domestic card",
    ],
    "authentication_failed": [
        "3DS authentication failed — customer did not complete OTP",
        "Mandate authentication OTP expired",
    ],
    "mandate_amount_exceeded": [
        "Debit amount exceeds registered mandate limit",
        "Mandate cap of ₹5000 exceeded for ₹7999 plan",
    ],
    "customer_cancelled": [
        "Customer explicitly cancelled subscription before retry window",
        "Cancellation request received via support ticket #4821",
    ],
    "subscription_paused": [
        "Customer paused subscription — do not retry",
        "Account flagged for voluntary pause until next month",
    ],
}

CUSTOMER_NAMES = [
    "Priya Sharma", "Rahul Mehta", "Ananya Patel", "Vikram Singh",
    "Sneha Reddy", "Arjun Nair", "Kavya Iyer", "Rohan Gupta",
    "Divya Joshi", "Amit Khanna", "Neha Kapoor", "Sanjay Malhotra",
    "Pooja Desai", "Karan Bansal", "Meera Krishnan", "Aditya Rao",
    "Shreya Verma", "Nikhil Chawla", "Isha Agarwal", "Varun Sethi",
    "Tanvi Mishra", "Harsh Tiwari", "Riya Saxena", "Dev Patel",
    "Anjali Menon", "Yash Bhatt", "Simran Kaur", "Abhishek Dubey",
    "Nidhi Shah", "Manish Pandey",
]

PLANS = [
    ("Basic Monthly", 299),
    ("Pro Monthly", 799),
    ("Pro Annual", 7999),
    ("Team Monthly", 1499),
    ("Enterprise Monthly", 4999),
]

CARD_TYPES = ["visa_debit", "mastercard_debit", "rupay_debit", "visa_credit", "upi_mandate"]


def _weighted_choice(items: list[tuple[str, int]]) -> str:
    codes, weights = zip(*items)
    return random.choices(codes, weights=weights, k=1)[0]


def generate_records(count: int = 60) -> list[dict]:
    records = []
    now = datetime.now(timezone.utc)

    for i in range(count):
        failure_code = _weighted_choice(FAILURE_CODES)
        plan_name, base_amount = random.choice(PLANS)
        # Slight amount variation
        amount = round(base_amount * random.uniform(0.95, 1.05), 2)
        days_ago = random.randint(0, 14)
        hours_ago = random.randint(0, 23)
        ts = now - timedelta(days=days_ago, hours=hours_ago)

        # Realistic retry_count: most are 0-1, some exhausted
        retry_count = random.choices([0, 1, 2, 3], weights=[45, 30, 15, 10], k=1)[0]

        # last_contacted_at: some were contacted recently
        last_contacted = None
        if retry_count > 0 and failure_code not in ("customer_cancelled", "subscription_paused"):
            contact_days = random.randint(0, 5)
            last_contacted = (now - timedelta(days=contact_days)).isoformat()

        records.append(
            {
                "payment_id": f"pay_{uuid.uuid4().hex[:12]}",
                "customer_name": CUSTOMER_NAMES[i % len(CUSTOMER_NAMES)],
                "amount": amount,
                "subscription_plan": plan_name,
                "failure_code": failure_code,
                "failure_reason": random.choice(FAILURE_REASONS[failure_code]),
                "timestamp": ts.isoformat(),
                "retry_count": retry_count,
                "card_type": random.choice(CARD_TYPES),
                "last_contacted_at": last_contacted,
                "status": "pending",
                "recovery_amount": 0,
            }
        )

    return records


def seed_database(count: int = 60) -> None:
    init_db(clear_existing=True)
    records = generate_records(count)

    with db_session() as conn:
        conn.executemany(
            """
            INSERT INTO failed_payments (
                payment_id, customer_name, amount, subscription_plan,
                failure_code, failure_reason, timestamp, retry_count,
                card_type, last_contacted_at, status, recovery_amount
            ) VALUES (
                :payment_id, :customer_name, :amount, :subscription_plan,
                :failure_code, :failure_reason, :timestamp, :retry_count,
                :card_type, :last_contacted_at, :status, :recovery_amount
            )
            """,
            records,
        )

    print(f"[OK] Seeded {count} failed payment records into the database.")

    # Print distribution summary
    from collections import Counter
    dist = Counter(r["failure_code"] for r in records)
    print("\nFailure code distribution:")
    for code, n in dist.most_common():
        print(f"  {code}: {n}")


if __name__ == "__main__":
    seed_database()
