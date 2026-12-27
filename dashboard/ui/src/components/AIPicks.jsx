import { useEffect, useMemo, useRef, useState } from "react";
import { useFetch, api } from "../hooks/useApi";
import { useToast } from "../hooks/useToast";

const TIER = { large: "badge-blue", mid: "badge-purple", small: "badge-yellow", micro: "badge-red" };

const inr = (v, d = 0) =>
  v == null ? "—" : "₹" + Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });
const signed = (v, d = 2, unit = "%") =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}${unit}`;
const cls = v => (v == null ? "neu" : v > 0 ? "pos" : v < 0 ? "neg" : "neu");
const when = iso => (iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—");

function ChanceBar({ pct }) {
  return (
    <div style={{ display: "flex", alignItems: "center", gap: 8 }}>
      <div style={{ width: 70, height: 6, borderRadius: 3, background: "var(--border2)" }}>
        <div style={{ width: `${Math.min(100, pct)}%`, height: "100%", borderRadius: 3, background: "var(--green)" }} />
      </div>
      <span style={{ fontWeight: 600 }}>{pct.toFixed(1)}%</span>
    </div>
  );
}

function TrackRecord({ model }) {
  const m = model.model || {};
  const b = model.baseline || {};
  const stats = [
    { label: "Hit target first", value: `${m.target_hit_rate}%`, sub: `random pick: ${b.target_hit_rate}%`, accent: "stat-green" },
    { label: "Win rate (net of costs)", value: `${m.win_rate}%`, sub: `random pick: ${b.win_rate}%`, accent: "stat-blue" },
    { label: "Avg net return / trade", value: signed(m.avg_net_return_pct), sub: `random pick: ${signed(b.avg_net_return_pct)}`, accent: "stat-purple" },
    { label: "Profit factor", value: m.profit_factor, sub: `random pick: ${b.profit_factor} · ${m.trades?.toLocaleString("en-IN")} test trades`, accent: "stat-yellow" },
  ];
  return (
    <div className="stats-grid">
      {stats.map(s => (
        <div key={s.label} className={`stat ${s.accent}`}>
          <div className="stat-label">{s.label}</div>
          <div className="stat-value">{s.value}</div>
          <div className="stat-sub">{s.sub}</div>
        </div>
      ))}
    </div>
  );
}

function Notice({ tone = "yellow", children }) {
  const rgb = tone === "red" ? "255,77,106" : "255,184,0";   // --red / --yellow
  return (
    <div style={{
      border: `1px solid rgba(${rgb},0.35)`, background: `rgba(${rgb},0.08)`, color: "var(--text)",
      borderRadius: "var(--radius-sm)", padding: "10px 14px", marginBottom: 16, fontSize: 13,
    }}>{children}</div>
  );
}

const OUTCOME = { TARGET: ["✅ target", "pos"], STOP: ["🛑 stop", "neg"], TIME: ["⏱ 15 days", "neu"], GAP_SKIP: ["⏭ skipped", "neu"] };

function PaperLedger() {
  const { data, refetch } = useFetch("/v3/ledger");
  const toast = useToast();
  if (!data) return null;
  const r = data.record || {};
  const rows = [...(data.active || []), ...(data.history || [])];

  async function togglePause() {
    try {
      await api.post("/v3/pause", { paused: !data.paused });
      toast(data.paused ? "Picks resumed" : "New picks paused", "info");
      refetch();
    } catch (e) { toast(e.message, "error"); }
  }

  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header">
        <div>
          <div className="card-title">Paper trading: the agent's live record</div>
          <div className="section-sub" style={{ marginTop: 2 }}>
            Every evening pick is followed with the backtest's exact rules. Manual scans above are not recorded.
            {data.last_run_at && <> Last agent run {when(data.last_run_at)}.</>}
          </div>
        </div>
        <button className={`btn btn-sm ${data.paused ? "btn-green" : ""}`} onClick={togglePause}>
          {data.paused ? "▶ Resume picks" : "⏸ Pause picks"}
        </button>
      </div>
      {data.paused && <div style={{ padding: "12px 20px 0" }}><Notice tone="red">New picks are paused: {data.paused}</Notice></div>}
      <div className="card-body" style={{ display: "flex", gap: 32, flexWrap: "wrap", fontSize: 13 }}>
        <div><div className="stat-label">Closed</div><div style={{ fontSize: 20, fontWeight: 700 }}>{r.closed || 0}</div></div>
        <div><div className="stat-label">Open / waiting</div><div style={{ fontSize: 20, fontWeight: 700 }}>{(r.open || 0) + (r.pending || 0)}</div></div>
        <div><div className="stat-label">Win rate</div><div style={{ fontSize: 20, fontWeight: 700 }}>{r.closed ? `${r.win_rate}%` : "—"}</div></div>
        <div><div className="stat-label">Avg / trade</div><div className={cls(r.avg_net_return_pct)} style={{ fontSize: 20 }}>{r.closed ? signed(r.avg_net_return_pct) : "—"}</div></div>
        <div><div className="stat-label">Total</div><div className={cls(r.total_R)} style={{ fontSize: 20 }}>{r.closed ? signed(r.total_R, 1, "R") : "—"}</div></div>
      </div>
      {rows.length === 0 ? (
        <div className="empty" style={{ padding: 32 }}>
          <div className="empty-text">No paper trades yet. The agent records its first picks at the next evening run.</div>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Stock</th><th>Signal</th><th>Status</th>
                <th className="right">Entry</th><th className="right">Stop / Target</th>
                <th className="right">Result</th><th className="right">Days</th>
              </tr>
            </thead>
            <tbody>
              {rows.map(t => {
                const [label, tone] = t.status === "CLOSED" || t.status === "SKIPPED"
                  ? OUTCOME[t.outcome] || [t.outcome, "neu"]
                  : t.status === "OPEN" ? ["▶ open", "pos"] : ["⏳ waiting for open", "neu"];
                return (
                  <tr key={t.id}>
                    <td style={{ fontWeight: 600 }}>{t.symbol.replace(".NS", "")}</td>
                    <td>{t.signal_date}</td>
                    <td className={tone}>{label}</td>
                    <td className="right">{t.entry_price ? inr(t.entry_price, 2) : "—"}</td>
                    <td className="right">{inr(t.stop_loss)} / {inr(t.target)}</td>
                    <td className={`right ${cls(t.net_return)}`}>
                      {t.net_return != null && t.status !== "SKIPPED"
                        ? <>{signed(t.net_return * 100, 1)} <span style={{ fontSize: 12 }}>({signed(t.r_multiple, 2, "R")})</span></>
                        : "—"}
                    </td>
                    <td className="right">{t.days_held ?? "—"}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

export default function AIPicks() {
  const { data, loading, refetch } = useFetch("/v3/picks");
  const [capital, setCapital] = useState(100000);
  const [riskPct, setRiskPct] = useState(1);
  const [top, setTop] = useState(5);
  const [refresh, setRefresh] = useState(true);
  const [running, setRunning] = useState(false);
  const [adding, setAdding] = useState(null);
  const toast = useToast();
  const poll = useRef(null);

  const latest = data?.latest;
  const model = data?.model;
  const picks = useMemo(() => latest?.picks || [], [latest]);

  // Warn when the edge has faded recently, using the model's own yearly record.
  const recentWeak = useMemo(() => {
    const yrs = model?.by_year || [];
    return yrs.slice(-2).filter(y => y["avg_net_%"] < 0.5);
  }, [model]);

  const sectorCrowding = useMemo(() => {
    const counts = {};
    picks.forEach(p => { counts[p.sector] = (counts[p.sector] || 0) + 1; });
    return Object.entries(counts).filter(([, n]) => n > 2);
  }, [picks]);

  function stopPolling() { clearInterval(poll.current); poll.current = null; }

  function startPolling() {
    stopPolling();
    poll.current = setInterval(async () => {
      try {
        const s = await api.get("/v3/scan/status");
        if (s.running) return;
        stopPolling();
        setRunning(false);
        if (s.error) toast(`Scan failed: ${s.error}`, "error");
        else { toast("Scan complete", "success"); refetch(); }
      } catch { /* server busy; keep polling */ }
    }, 3000);
  }

  useEffect(() => {
    if (latest) { setCapital(latest.capital); setRiskPct(latest.risk_pct); }
    if (data?.scan?.running && !poll.current) { setRunning(true); startPolling(); }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [latest?.generated_at, data?.scan?.running]);

  useEffect(() => stopPolling, []);

  async function runScan() {
    setRunning(true);
    try {
      await api.post("/v3/scan", { capital: Number(capital), risk_pct: Number(riskPct), top: Number(top), refresh });
      toast(refresh ? "Scanning — updating prices takes about 2 minutes" : "Scanning…", "info");
      startPolling();
    } catch (e) {
      toast(e.message || "Could not start scan", "error");
      setRunning(false);
    }
  }

  async function addToWatchlist(p) {
    setAdding(p.symbol);
    try {
      await api.post("/watchlist", {
        symbol: p.symbol, company_name: p.company,
        entry_price: p.close, stop_loss: p.stop_loss, target: p.target,
        entry_score: p.p_target, confidence: "medium", qty: p.qty,
        risk_capital_pct: Number(riskPct),
        notes: `v3 model: ${p.p_target}% chance of target first, ${p.expected_R}R expected`,
      });
      toast(`${p.symbol.replace(".NS", "")} added to watchlist`, "success");
    } catch (e) { toast(e.message || "Failed to add", "error"); }
    finally { setAdding(null); }
  }

  // ── Conditional renders AFTER all hooks ────────────────────────────────
  if (loading && !data) return (
    <div style={{ display: "flex", justifyContent: "center", padding: 80 }}>
      <span className="spin" style={{ width: 32, height: 32, borderWidth: 3 }} />
    </div>
  );
  if (!model) return (
    <div className="empty">
      <div className="empty-icon">🧠</div>
      <div className="empty-text">No trained model found. Run <code>python -m swing.backtest --rebuild</code> once (about 12 minutes).</div>
    </div>
  );

  return (
    <div>
      <div className="section-header">
        <div>
          <div className="section-title">AI Swing Picks</div>
          <div className="section-sub">
            Model tested out-of-sample {model.oos_period}, net of brokerage, STT and slippage.
            Each year was predicted by a model that had never seen it.
          </div>
        </div>
      </div>

      <TrackRecord model={model} />

      {recentWeak.length > 0 && (
        <Notice>
          <strong>Weak recently:</strong>{" "}
          {recentWeak.map(y => `${y.year}: ${signed(y["avg_net_%"])} per trade`).join(", ")}.
          The model still beat random picks in those years, but not by enough to make money in a falling market.
          Paper trade before using real money.
        </Notice>
      )}

      {/* Controls */}
      <div className="card" style={{ marginBottom: 16 }}>
        <div className="card-body">
          <div className="scan-controls">
            <div className="scan-controls-row">
              <label className="scan-controls-label">Swing capital (₹)</label>
              <input className="input" type="number" min="1000" step="10000"
                value={capital} onChange={e => setCapital(e.target.value)} />
            </div>
            <div className="scan-controls-row">
              <label className="scan-controls-label">Risk per trade (%)</label>
              <input className="input" type="number" min="0.1" max="5" step="0.25"
                value={riskPct} onChange={e => setRiskPct(e.target.value)} />
            </div>
            <div className="scan-controls-row">
              <label className="scan-controls-label">Picks</label>
              <input className="input" type="number" min="1" max="20"
                value={top} onChange={e => setTop(e.target.value)} />
            </div>
            <label className="scan-check">
              <input type="checkbox" checked={refresh} onChange={e => setRefresh(e.target.checked)} />
              Download latest prices
            </label>
            <button className="btn btn-primary" disabled={running} onClick={runScan}>
              {running && <span className="spin" />}
              {running ? "Scanning…" : "Run scan"}
            </button>
          </div>
          <div className="scan-run-meta">
            Size = how many shares lose exactly your risk % if the stop is hit, capped at 25% of capital in one stock.
          </div>
        </div>
      </div>

      {/* Picks */}
      {!latest ? (
        <div className="empty">
          <div className="empty-icon">🔍</div>
          <div className="empty-text">No scan yet. Click <strong>Run scan</strong> after the market closes.</div>
        </div>
      ) : (
        <div className="card" style={{ marginBottom: 16 }}>
          <div className="card-header">
            <div className="card-title">Picks for the next session</div>
            <div className="section-sub" style={{ marginTop: 0 }}>
              prices as of <strong>{latest.asof}</strong> · scanned {when(latest.generated_at)}
            </div>
          </div>
          {sectorCrowding.length > 0 && (
            <div style={{ padding: "12px 20px 0" }}>
              <Notice>
                {sectorCrowding.map(([s, n]) => `${n} of ${picks.length} picks are ${s}`).join("; ")}.
                These tend to move together; take at most two from one sector.
              </Notice>
            </div>
          )}
          {picks.length === 0 ? (
            <div className="empty">
              <div className="empty-icon">🪑</div>
              <div className="empty-text">No trade has positive expected value today. Sitting out is a position.</div>
            </div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>Stock</th>
                    <th className="right">Buy near</th>
                    <th className="right">Stop</th>
                    <th className="right">Target</th>
                    <th>Chance target first</th>
                    <th className="right">Expected</th>
                    <th className="right">Size</th>
                    <th></th>
                  </tr>
                </thead>
                <tbody>
                  {picks.map(p => [
                    <tr key={p.symbol}>
                      <td>
                        <div style={{ fontWeight: 600 }}>{p.symbol.replace(".NS", "")}</div>
                        <div style={{ fontSize: 12, color: "var(--text2)" }}>{p.company}</div>
                        <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
                          <span className={`badge ${TIER[p.tier] || "badge-muted"}`}>{p.tier}</span>
                          <span className="badge badge-muted">{p.sector}</span>
                        </div>
                      </td>
                      <td className="right">{inr(p.close, 2)}</td>
                      <td className="right">
                        {inr(p.stop_loss, 2)}<div className="neg" style={{ fontSize: 12 }}>{signed(p.stop_pct, 1)}</div>
                      </td>
                      <td className="right">
                        {inr(p.target, 2)}<div className="pos" style={{ fontSize: 12 }}>{signed(p.target_pct, 1)}</div>
                      </td>
                      <td>
                        <ChanceBar pct={p.p_target} />
                        <div style={{ fontSize: 12, color: "var(--text2)" }}>stop first: {p.p_stop}%</div>
                      </td>
                      <td className={`right ${cls(p.expected_R)}`}>{signed(p.expected_R, 2, "R")}</td>
                      <td className="right">
                        {p.qty} sh<div style={{ fontSize: 12, color: "var(--text2)" }}>{inr(p.capital_needed)} · risk {inr(p.risk_amount)}</div>
                      </td>
                      <td>
                        <button className="btn btn-sm" disabled={adding === p.symbol || p.qty === 0}
                          onClick={() => addToWatchlist(p)}>
                          {adding === p.symbol ? "Adding…" : "+ Watchlist"}
                        </button>
                      </td>
                    </tr>,
                    <tr key={p.symbol + "-why"}>
                      <td colSpan={8} style={{ fontSize: 12, color: "var(--text2)", paddingTop: 0 }}>
                        <span className="pos">Why:</span> {p.reasons_for.join(", ") || "—"}
                        {p.reasons_against.length > 0 && <>  ·  <span className="neg">Watch:</span> {p.reasons_against.join(", ")}</>}
                      </td>
                    </tr>,
                  ])}
                </tbody>
              </table>
            </div>
          )}
          <div className="card-body" style={{ fontSize: 12, color: "var(--text2)" }}>
            Buy at the next open; skip a pick that opens below its stop or above its target.
            Exit at the stop, the target, or after {model.horizon_days} trading days, whichever comes first.
            "Expected" is the average result per trade in units of the amount risked (R): +0.10R on ₹2,000 risk ≈ +₹200.
          </div>
        </div>
      )}

      <PaperLedger />

      {/* Year by year + calibration */}
      <div style={{ display: "grid", gridTemplateColumns: "minmax(0,2fr) minmax(0,1fr)", gap: 16 }}>
        <div className="card">
          <div className="card-header"><div className="card-title">Track record by year (out-of-sample)</div></div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Year</th>
                  <th className="right">Trades</th>
                  <th className="right">Hit target</th>
                  <th className="right">Random pick</th>
                  <th className="right">Avg net / trade</th>
                  <th className="right">Random pick</th>
                  <th className="right">Profit factor</th>
                </tr>
              </thead>
              <tbody>
                {(model.by_year || []).map(y => (
                  <tr key={y.year}>
                    <td>{y.year}</td>
                    <td className="right">{y.trades.toLocaleString("en-IN")}</td>
                    <td className="right">{y["target_hit_%"]}%</td>
                    <td className="right neu">{y["baseline_hit_%"]}%</td>
                    <td className={`right ${cls(y["avg_net_%"])}`}>{signed(y["avg_net_%"])}</td>
                    <td className={`right ${cls(y["baseline_avg_net_%"])}`}>{signed(y["baseline_avg_net_%"])}</td>
                    <td className={`right ${y.profit_factor >= 1 ? "pos" : "neg"}`}>{y.profit_factor}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>
        <div className="card">
          <div className="card-header"><div className="card-title">Can you trust the %?</div></div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr><th>Model said</th><th className="right">Happened</th><th className="right">Cases</th></tr>
              </thead>
              <tbody>
                {(model.calibration || []).map(c => (
                  <tr key={c.bucket}>
                    <td>{c["predicted_%"]}%</td>
                    <td className="right">{c["actual_%"]}%</td>
                    <td className="right neu">{Number(c.rows).toLocaleString("en-IN")}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="card-body" style={{ fontSize: 12, color: "var(--text2)" }}>
            Probabilities are corrected using earlier years only, so "30%" has meant about 30%.
            Model trained {when(model.trained_at)}.
          </div>
        </div>
      </div>
    </div>
  );
}
