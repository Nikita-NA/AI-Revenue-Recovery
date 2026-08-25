"""
Batch runner — processes all pending failed payments through the full pipeline.

Run: python run_batch.py
     python run_batch.py --limit 5
"""

import argparse
import json
import os
import time
from collections import defaultdict
from datetime import datetime, timezone

from dotenv import load_dotenv

from agents.decide import HIGH_VALUE_THRESHOLD, decide
from agents.diagnose import diagnose
from agents.execute import execute
from agents.gemini_client import get_call_count, reset_call_count
from database import db_session, init_db, write_audit_log

load_dotenv()

# gemini-3.1-flash-lite free tier is ~15 RPM (trackers; not a Google SLA).
# 60/15 = 4s; use 5s to stay under the window with two calls per payment.
GEMINI_DELAY = float(os.getenv("GEMINI_CALL_DELAY", "5.0"))
REPORT_PATH = "./batch_report.json"


def _row_to_dict(row) -> dict:
    return dict(row)


def process_payment(conn, payment: dict) -> dict:
    """Run diagnose -> decide -> execute for one payment, writing audit logs."""
    pid = payment["payment_id"]

    # --- Diagnose ---
    diagnosis = diagnose(payment)
    write_audit_log(
        conn, pid, "diagnosis",
        reasoning=json.dumps(diagnosis, indent=2),
        action_taken=diagnosis.get("action_category"),
        result=f"confidence={diagnosis.get('confidence')}",
    )
    time.sleep(GEMINI_DELAY)

    # --- Decide ---
    decision = decide(payment, diagnosis)
    write_audit_log(
        conn, pid, "decision",
        reasoning=json.dumps(decision, indent=2),
        action_taken=decision.get("action_type"),
        result=decision.get("guardrail_applied", "none"),
    )
    if decision["action_type"] != "skip":
        time.sleep(GEMINI_DELAY)

    # --- Execute ---
    result = execute(payment, decision)
    write_audit_log(
        conn, pid, "execution",
        reasoning=result["log"],
        action_taken=result["executed_action"],
        result=result["outcome"],
    )

    # Update payment record
    new_status = "recovered" if result["recovered"] else (
        "do_not_touch" if decision["action_type"] == "skip" and "do_not_touch" in decision.get("guardrail_applied", "")
        else "still_failed" if result["outcome"] != "skipped" else payment["status"]
    )
    if result["outcome"] == "skipped" and "do_not_touch" not in decision.get("guardrail_applied", ""):
        new_status = "skipped"

    conn.execute(
        """
        UPDATE failed_payments
        SET status = ?, recovery_amount = ?, retry_count = retry_count + ?
        WHERE payment_id = ?
        """,
        (
            new_status,
            result["recovery_amount"],
            1 if decision["action_type"] == "retry_payment" else 0,
            pid,
        ),
    )

    return {
        "payment_id": pid,
        "failure_code": payment["failure_code"],
        "amount": payment["amount"],
        "diagnosis_category": diagnosis["action_category"],
        "decision_action": decision["action_type"],
        "message_channel": decision.get("message_channel", "none"),
        "guardrail_applied": decision.get("guardrail_applied", "none"),
        "executed_action": result["executed_action"],
        "outcome": result["outcome"],
        "recovered": result["recovered"],
        "recovery_amount": result["recovery_amount"],
        "exception": None,
    }


def run_batch(status_filter: str = "pending", limit: int | None = None) -> dict:
    """Process payments matching status_filter and return summary report.

    If limit is set, only the first N pending records (by timestamp) are processed.
    """
    init_db()
    reset_call_count()
    started = time.perf_counter()

    results = []
    exceptions = []

    with db_session() as conn:
        if limit is not None:
            rows = conn.execute(
                """
                SELECT * FROM failed_payments
                WHERE status = ?
                ORDER BY timestamp
                LIMIT ?
                """,
                (status_filter, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM failed_payments WHERE status = ? ORDER BY timestamp",
                (status_filter,),
            ).fetchall()

        total = len(rows)
        print(f"\n>> Processing {total} payments through AI recovery pipeline...\n")

        for i, row in enumerate(rows, 1):
            payment = _row_to_dict(row)
            print(f"[{i}/{total}] {payment['payment_id']} — {payment['failure_code']} (₹{payment['amount']})")
            try:
                entry = process_payment(conn, payment)
                results.append(entry)
                icon = "[+]" if entry["recovered"] else "[~]" if entry["outcome"] == "skipped" else "[-]"
                print(f"  {icon} {entry['decision_action']} -> {entry['outcome']}")
            except Exception as exc:
                print(f"  [!] Exception: {exc}")
                exceptions.append({
                    "payment_id": payment["payment_id"],
                    "failure_code": payment["failure_code"],
                    "reason": str(exc),
                })

    elapsed = time.perf_counter() - started
    report = build_report(
        results,
        exceptions,
        gemini_calls=get_call_count(),
        elapsed_seconds=elapsed,
    )
    save_report(report)
    print_summary(report)
    return report


def _expected_executed_action(entry: dict) -> str:
    """What the executor should have done given coded guardrails + decision."""
    guardrail = entry.get("guardrail_applied") or "none"
    amount = float(entry.get("amount") or 0)

    if guardrail.startswith("do_not_touch") or guardrail.startswith("max_retries") or guardrail.startswith("min_contact"):
        return "skip"
    if guardrail.startswith("high_value_amount") or amount > HIGH_VALUE_THRESHOLD:
        return "escalate_manual"

    action = entry.get("decision_action")
    if action == "send_message":
        channel = entry.get("message_channel") or "email"
        return f"send_message_{channel}"
    return action or "unknown"


def _guardrail_consistency_issues(results: list[dict]) -> list[dict]:
    issues = []
    for entry in results:
        expected = _expected_executed_action(entry)
        actual = entry.get("executed_action")
        guardrail = entry.get("guardrail_applied") or "none"
        amount = float(entry.get("amount") or 0)

        mismatch_reasons = []
        if actual != expected:
            mismatch_reasons.append(
                f"executor ran '{actual}' but guardrail/decision implied '{expected}'"
            )
        if amount > HIGH_VALUE_THRESHOLD and actual in ("retry_payment", "send_message_whatsapp", "send_message_email"):
            mismatch_reasons.append(
                f"amount ₹{amount:.2f} > ₹{HIGH_VALUE_THRESHOLD:.0f} but automated action '{actual}' ran"
            )
        if guardrail == "none" and expected == "escalate_manual" and amount > HIGH_VALUE_THRESHOLD:
            mismatch_reasons.append("high-value amount but guardrail_applied is 'none'")

        if mismatch_reasons:
            issues.append({
                "payment_id": entry["payment_id"],
                "amount": entry.get("amount"),
                "guardrail_applied": guardrail,
                "decision_action": entry.get("decision_action"),
                "executed_action": actual,
                "expected_executed_action": expected,
                "reasons": mismatch_reasons,
            })
    return issues


def build_report(
    results: list[dict],
    exceptions: list[dict],
    gemini_calls: int = 0,
    elapsed_seconds: float = 0.0,
) -> dict:
    total_processed = len(results)
    total_recovered = sum(1 for r in results if r["recovered"])
    total_amount_recovered = sum(r["recovery_amount"] for r in results)
    total_amount_at_risk = sum(r["amount"] for r in results)
    recovery_rate = (total_recovered / total_processed * 100) if total_processed else 0

    by_failure_code: dict[str, dict] = defaultdict(lambda: {"count": 0, "recovered": 0, "amount_recovered": 0})
    for r in results:
        fc = r["failure_code"]
        by_failure_code[fc]["count"] += 1
        if r["recovered"]:
            by_failure_code[fc]["recovered"] += 1
            by_failure_code[fc]["amount_recovered"] += r["recovery_amount"]

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "total_processed": total_processed,
        "total_recovered": total_recovered,
        "total_amount_recovered": round(total_amount_recovered, 2),
        "total_amount_at_risk": round(total_amount_at_risk, 2),
        "recovery_rate_pct": round(recovery_rate, 1),
        "breakdown_by_failure_code": dict(by_failure_code),
        "exceptions": exceptions,
        "validation": {
            "guardrail_executor_mismatches": _guardrail_consistency_issues(results),
            "gemini_calls": gemini_calls,
            "elapsed_seconds": round(elapsed_seconds, 2),
        },
        "results": results,
    }


def save_report(report: dict) -> None:
    with open(REPORT_PATH, "w") as f:
        json.dump(report, f, indent=2)
    print(f"\nReport saved to {REPORT_PATH}")


def print_summary(report: dict) -> None:
    print("\n" + "=" * 50)
    print("  AI REVENUE RECOVERY — BATCH SUMMARY")
    print("=" * 50)
    print(f"  Processed:        {report['total_processed']}")
    print(f"  Recovered:        {report['total_recovered']} ({report['recovery_rate_pct']}%)")
    print(f"  Amount recovered: ₹{report['total_amount_recovered']:,.2f}")
    print(f"  Exceptions:       {len(report['exceptions'])}")
    validation = report.get("validation") or {}
    print(f"  Gemini calls:     {validation.get('gemini_calls', 0)}")
    print(f"  Elapsed:          {validation.get('elapsed_seconds', 0)}s")
    mismatches = validation.get("guardrail_executor_mismatches") or []
    print(f"  Guardrail mismatches: {len(mismatches)}")
    print("\n  Breakdown by failure code:")
    for code, stats in sorted(report["breakdown_by_failure_code"].items()):
        rate = stats["recovered"] / stats["count"] * 100 if stats["count"] else 0
        print(f"    {code}: {stats['recovered']}/{stats['count']} ({rate:.0f}%) — ₹{stats['amount_recovered']:,.0f}")
    if report["exceptions"]:
        print("\n  Unresolved exceptions:")
        for ex in report["exceptions"]:
            print(f"    {ex['payment_id']}: {ex['reason']}")
    print("=" * 50)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Run the AI revenue recovery pipeline.")
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        metavar="N",
        help="Process at most N pending payments (useful for free-tier Gemini tests)",
    )
    args = parser.parse_args()
    if args.limit is not None and args.limit < 1:
        parser.error("--limit must be a positive integer")
    run_batch(limit=args.limit)
