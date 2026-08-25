import { useCallback, useEffect, useState } from "react";

const API = "/api";

function formatCurrency(amount) {
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 0,
  }).format(amount);
}

function StatusBadge({ status }) {
  const colors = {
    recovered: "badge-green",
    still_failed: "badge-red",
    pending: "badge-yellow",
    skipped: "badge-gray",
    do_not_touch: "badge-purple",
  };
  return <span className={`badge ${colors[status] || "badge-gray"}`}>{status}</span>;
}

function SummaryCards({ report }) {
  return (
    <div className="cards">
      <div className="card">
        <div className="card-label">Amount Recovered</div>
        <div className="card-value green">{formatCurrency(report.total_amount_recovered || 0)}</div>
      </div>
      <div className="card">
        <div className="card-label">Recovery Rate</div>
        <div className="card-value blue">{report.recovery_rate_pct || 0}%</div>
      </div>
      <div className="card">
        <div className="card-label">Payments Recovered</div>
        <div className="card-value">{report.total_recovered || 0} / {report.total_processed || 0}</div>
      </div>
      <div className="card">
        <div className="card-label">Exceptions</div>
        <div className="card-value orange">{report.exceptions?.length || 0}</div>
      </div>
    </div>
  );
}

function AuditModal({ paymentId, onClose }) {
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);

  useEffect(() => {
    fetch(`${API}/audit-trail/${paymentId}`)
      .then((r) => r.json())
      .then(setData)
      .finally(() => setLoading(false));
  }, [paymentId]);

  return (
    <div className="modal-overlay" onClick={onClose}>
      <div className="modal" onClick={(e) => e.stopPropagation()}>
        <div className="modal-header">
          <h2>Audit Trail — {paymentId}</h2>
          <button className="close-btn" onClick={onClose}>&times;</button>
        </div>

        {loading && <p className="loading">Loading audit trail...</p>}

        {data && (
          <>
            <div className="payment-info">
              <span><strong>{data.payment.customer_name}</strong></span>
              <span>{formatCurrency(data.payment.amount)}</span>
              <span>{data.payment.subscription_plan}</span>
              <StatusBadge status={data.payment.status} />
            </div>

            <div className="trail">
              {data.audit_trail.map((entry) => (
                <div key={entry.id} className={`trail-entry stage-${entry.stage}`}>
                  <div className="trail-stage">
                    <span className="stage-icon">
                      {entry.stage === "diagnosis" ? "🔍" : entry.stage === "decision" ? "⚖️" : "⚡"}
                    </span>
                    <strong>{entry.stage.toUpperCase()}</strong>
                    <span className="trail-time">{new Date(entry.timestamp).toLocaleString()}</span>
                  </div>
                  <div className="trail-action">
                    Action: <code>{entry.action_taken}</code> → Result: <code>{entry.result}</code>
                  </div>
                  <pre className="trail-reasoning">
                    {entry.reasoning_parsed
                      ? JSON.stringify(entry.reasoning_parsed, null, 2)
                      : entry.reasoning}
                  </pre>
                </div>
              ))}
              {data.audit_trail.length === 0 && (
                <p className="empty">No audit trail yet — run the batch pipeline first.</p>
              )}
            </div>
          </>
        )}
      </div>
    </div>
  );
}

function PaymentsTable({ payments, onSelect }) {
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Payment ID</th>
            <th>Customer</th>
            <th>Amount</th>
            <th>Plan</th>
            <th>Failure Code</th>
            <th>Retries</th>
            <th>Status</th>
          </tr>
        </thead>
        <tbody>
          {payments.map((p) => (
            <tr key={p.payment_id} onClick={() => onSelect(p.payment_id)} className="clickable">
              <td><code>{p.payment_id.slice(0, 16)}…</code></td>
              <td>{p.customer_name}</td>
              <td>{formatCurrency(p.amount)}</td>
              <td>{p.subscription_plan}</td>
              <td><code>{p.failure_code}</code></td>
              <td>{p.retry_count}</td>
              <td><StatusBadge status={p.status} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function App() {
  const [report, setReport] = useState(null);
  const [payments, setPayments] = useState([]);
  const [selectedPayment, setSelectedPayment] = useState(null);
  const [running, setRunning] = useState(false);
  const [error, setError] = useState(null);

  const refresh = useCallback(async () => {
    try {
      const [reportRes, paymentsRes] = await Promise.all([
        fetch(`${API}/batch-report`),
        fetch(`${API}/payments`),
      ]);
      setReport(await reportRes.json());
      setPayments(await paymentsRes.json());
      setError(null);
    } catch (e) {
      setError("Cannot connect to backend. Is uvicorn running on port 8000?");
    }
  }, []);

  useEffect(() => { refresh(); }, [refresh]);

  async function handleRunBatch() {
    setRunning(true);
    setError(null);
    try {
      const res = await fetch(`${API}/run-batch`, { method: "POST" });
      if (!res.ok) throw new Error(await res.text());
      setReport(await res.json());
      await refresh();
    } catch (e) {
      setError(`Batch failed: ${e.message}`);
    } finally {
      setRunning(false);
    }
  }

  return (
    <div className="app">
      <header>
        <div>
          <h1>AI Revenue Recovery</h1>
          <p className="subtitle">Detect · Diagnose · Decide · Recover</p>
        </div>
        <button className="run-btn" onClick={handleRunBatch} disabled={running}>
          {running ? "Running pipeline…" : "▶ Run Recovery Batch"}
        </button>
      </header>

      {error && <div className="error-banner">{error}</div>}

      {report && <SummaryCards report={report} />}

      <section>
        <h2>Failed Payments ({payments.length})</h2>
        <PaymentsTable payments={payments} onSelect={setSelectedPayment} />
      </section>

      {selectedPayment && (
        <AuditModal paymentId={selectedPayment} onClose={() => setSelectedPayment(null)} />
      )}
    </div>
  );
}
