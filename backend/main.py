"""
FastAPI backend for AI Revenue Recovery.

Run: uvicorn backend.main:app --reload --port 8000
"""

import json
import os
from pathlib import Path

from dotenv import load_dotenv
from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware

from database import db_session, init_db
from run_batch import REPORT_PATH, run_batch

load_dotenv()

app = FastAPI(
    title="AI Revenue Recovery",
    description="Detect, diagnose, and recover failed subscription payments",
    version="1.0.0",
)

app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def startup():
    init_db()


@app.get("/")
def root():
    return {"service": "AI Revenue Recovery", "status": "ok"}


@app.get("/payments")
def list_payments():
    """Return all failed payments with current status."""
    with db_session() as conn:
        rows = conn.execute(
            """
            SELECT payment_id, customer_name, amount, subscription_plan,
                   failure_code, failure_reason, timestamp, retry_count,
                   card_type, last_contacted_at, status, recovery_amount
            FROM failed_payments
            ORDER BY timestamp DESC
            """
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/batch-report")
def get_batch_report():
    """Return the latest batch summary report."""
    if not Path(REPORT_PATH).exists():
        # Return a zero-state report if batch hasn't run yet
        with db_session() as conn:
            total = conn.execute("SELECT COUNT(*) FROM failed_payments").fetchone()[0]
            pending = conn.execute(
                "SELECT COUNT(*) FROM failed_payments WHERE status = 'pending'"
            ).fetchone()[0]
        return {
            "generated_at": None,
            "total_processed": 0,
            "total_recovered": 0,
            "total_amount_recovered": 0,
            "total_amount_at_risk": 0,
            "recovery_rate_pct": 0,
            "breakdown_by_failure_code": {},
            "exceptions": [],
            "pending_payments": pending,
            "total_payments": total,
        }

    with open(REPORT_PATH) as f:
        return json.load(f)


@app.get("/audit-trail/{payment_id}")
def get_audit_trail(payment_id: str):
    """Return full audit trail (diagnosis + decision + execution) for one payment."""
    with db_session() as conn:
        payment = conn.execute(
            "SELECT * FROM failed_payments WHERE payment_id = ?",
            (payment_id,),
        ).fetchone()

        if not payment:
            raise HTTPException(status_code=404, detail=f"Payment {payment_id} not found")

        logs = conn.execute(
            """
            SELECT id, stage, timestamp, reasoning, action_taken, result
            FROM audit_log
            WHERE payment_id = ?
            ORDER BY timestamp ASC
            """,
            (payment_id,),
        ).fetchall()

    trail = []
    for log in logs:
        entry = dict(log)
        try:
            entry["reasoning_parsed"] = json.loads(entry["reasoning"])
        except (json.JSONDecodeError, TypeError):
            entry["reasoning_parsed"] = None
        trail.append(entry)

    return {
        "payment": dict(payment),
        "audit_trail": trail,
    }


@app.post("/run-batch")
def trigger_batch(limit: int | None = Query(default=None, ge=1, description="Process at most N pending payments")):
    """Trigger the diagnose -> decide -> execute pipeline."""
    report = run_batch(status_filter="pending", limit=limit)
    return report
