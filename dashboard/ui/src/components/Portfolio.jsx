import { useEffect, useRef, useState } from "react";
import { useFetch, api } from "../hooks/useApi";
import { useToast } from "../hooks/useToast";
import { inr, signed, signedInr, cls, day, Notice, sub } from "./ui";

const CLASS_COLOR = { Equity: "var(--blue)", Debt: "var(--green)", Hybrid: "var(--purple)", "Gold/Silver": "var(--yellow)", Other: "var(--muted)" };
const LEVEL_TONE = { warn: "yellow", info: "blue", muted: "muted" };
const today = () => new Date().toISOString().slice(0, 10);

// Poll a background portfolio job until it finishes, then call done(job).
function useJob(onDone) {
  const timer = useRef(null);
  useEffect(() => () => clearInterval(timer.current), []);
  return () => {
    clearInterval(timer.current);
    timer.current = setInterval(async () => {
      try {
        const j = await api.get("/money/job");
        if (!j.running) { clearInterval(timer.current); onDone(j); }
      } catch { clearInterval(timer.current); }
    }, 2000);
  };
}

function Summary({ s }) {
  const t = s.totals;
  const stats = [
    { label: "Current value", value: inr(t.value), sub: `invested ${inr(t.invested)}`, accent: "stat-blue" },
    { label: "Total gain", value: <span className={cls(t.gain)}>{signedInr(t.gain)}</span>,
      sub: signed(t.gain_pct), accent: "stat-green" },
    { label: "Mutual fund XIRR", value: s.mf.xirr == null ? "—" : `${s.mf.xirr.toFixed(1)}%`,
      sub: s.mf.xirr == null ? "shown once you have a year of history" : "annualised, after all SIPs/redemptions", accent: "stat-purple" },
    { label: "Since last snapshot", value: <span className={cls(t.day_change)}>{signedInr(t.day_change)}</span>,
      sub: t.since ? `vs ${day(t.since)}, excluding new money` : "first snapshot saves tonight", accent: "stat-yellow" },
  ];
  return (
    <div className="stats-grid">
      {stats.map(x => (
        <div key={x.label} className={`stat ${x.accent}`}>
          <div className="stat-label">{x.label}</div>
          <div className="stat-value">{x.value}</div>
          <div className="stat-sub">{x.sub}</div>
        </div>
      ))}
    </div>
  );
}

function Allocation({ s, refetch }) {
  const toast = useToast();
  const [target, setTarget] = useState(s.target_equity_pct ?? "");
  const entries = Object.entries(s.allocation || {});
  if (!entries.length) return null;
  async function save() {
    try {
      await api.post("/money/settings", { target_equity_pct: target === "" ? null : Number(target) });
      toast("Target saved", "success");
      refetch();
    } catch (e) { toast(e.message, "error"); }
  }
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">Asset allocation</div></div>
      <div className="card-body">
        <div style={{ display: "flex", height: 14, borderRadius: 7, overflow: "hidden", gap: 2, marginBottom: 10 }}>
          {entries.map(([k, v]) => (
            <div key={k} title={`${k} ${v}%`} style={{ width: `${v}%`, background: CLASS_COLOR[k] || "var(--muted)" }} />
          ))}
        </div>
        <div style={{ display: "flex", flexWrap: "wrap", gap: 16, alignItems: "center", fontSize: 13 }}>
          {entries.map(([k, v]) => (
            <span key={k}><span style={{ display: "inline-block", width: 10, height: 10, borderRadius: 2,
              background: CLASS_COLOR[k] || "var(--muted)", marginRight: 6 }} />{k} <strong>{v}%</strong></span>
          ))}
          <span style={{ marginLeft: "auto", display: "flex", gap: 8, alignItems: "center" }}>
            <span style={sub}>Target equity %</span>
            <input className="input" style={{ width: 80 }} type="number" min="0" max="100" value={target}
              placeholder="none" onChange={e => setTarget(e.target.value)} />
            <button className="btn btn-sm" onClick={save}>Save</button>
          </span>
        </div>
      </div>
    </div>
  );
}

function SchemePicker({ value, onPick }) {
  const [q, setQ] = useState(value?.name || "");
  const [hits, setHits] = useState([]);
  useEffect(() => {
    if (value && q === value.name) return;
    const id = setTimeout(async () => {
      if (q.trim().length < 3) { setHits([]); return; }
      try { setHits(await api.get(`/money/schemes?q=${encodeURIComponent(q)}`)); } catch { setHits([]); }
    }, 300);
    return () => clearTimeout(id);
  }, [q]);
  return (
    <div style={{ position: "relative" }}>
      <input className="input" style={{ width: "100%" }} placeholder="Search fund, e.g. parag flexi direct"
        value={q} onChange={e => { setQ(e.target.value); onPick(null); }} />
      {hits.length > 0 && (
        <div style={{ position: "absolute", zIndex: 20, top: "100%", left: 0, right: 0, maxHeight: 260, overflowY: "auto",
          background: "var(--surface, #111a2e)", border: "1px solid var(--border2)", borderRadius: "var(--radius-sm)" }}>
          {hits.map(h => (
            <div key={h.code} style={{ padding: "8px 12px", cursor: "pointer", fontSize: 13, borderBottom: "1px solid var(--border)" }}
              onClick={() => { onPick(h); setQ(h.name); setHits([]); }}>
              {h.name}<div style={sub}>{h.category} · NAV {h.nav} ({h.nav_date})</div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}

function AddSip({ onAdded }) {
  const toast = useToast();
  const [scheme, setScheme] = useState(null);
  const [amount, setAmount] = useState("5000");
  const [dom, setDom] = useState("5");
  const [start, setStart] = useState(today());
  const [busy, setBusy] = useState(false);
  async function add() {
    if (!scheme) { toast("Pick a fund from the search results", "error"); return; }
    setBusy(true);
    try {
      await api.post("/money/sips", { code: scheme.code, amount: Number(amount), day: Number(dom), start });
      toast("SIP added. Recording past installments…", "success");
      onAdded();
    } catch (e) { toast(e.message, "error"); }
    finally { setBusy(false); }
  }
  return (
    <div className="card-body" style={{ borderTop: "1px solid var(--border)" }}>
      <div className="form-grid" style={{ gridTemplateColumns: "minmax(0,3fr) 1fr 1fr 1.3fr auto", alignItems: "end" }}>
        <div className="form-group"><label className="form-label">Fund</label><SchemePicker value={scheme} onPick={setScheme} /></div>
        <div className="form-group"><label className="form-label">Amount ₹</label>
          <input className="input" type="number" min="100" value={amount} onChange={e => setAmount(e.target.value)} /></div>
        <div className="form-group"><label className="form-label">Day of month</label>
          <input className="input" type="number" min="1" max="31" value={dom} onChange={e => setDom(e.target.value)} /></div>
        <div className="form-group"><label className="form-label">First installment</label>
          <input className="input" type="date" value={start} onChange={e => setStart(e.target.value)} /></div>
        <button className="btn btn-primary" disabled={busy} onClick={add}>{busy ? "Adding…" : "Add SIP"}</button>
      </div>
      <div style={{ ...sub, marginTop: 8 }}>
        Past installments are recorded at the official AMFI NAV of each due date (next business day if it was a holiday),
        less 0.005% stamp duty. A CAS import later replaces these estimates with your actual allotments.
      </div>
    </div>
  );
}

function Sips({ s, refetch, watchJob }) {
  const toast = useToast();
  async function act(fn, msg) {
    try { await fn(); toast(msg, "info"); refetch(); } catch (e) { toast(e.message, "error"); }
  }
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header">
        <div className="card-title">SIPs</div>
        <div style={sub}>{inr(s.monthly_sip_total)} a month across {s.sips.filter(x => x.active).length} active SIPs</div>
      </div>
      {s.sips.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>Fund</th><th className="right">Amount</th><th>Day</th><th>Next</th><th>Since</th><th></th></tr></thead>
          <tbody>
            {s.sips.map(x => (
              <tr key={x.id} style={{ opacity: x.active ? 1 : 0.55 }}>
                <td>{x.scheme}</td>
                <td className="right">{inr(x.amount)}</td>
                <td>{x.day}</td>
                <td>{x.active ? day(x.next_date) : <span className="badge badge-muted">stopped {day(x.end_date)}</span>}</td>
                <td>{day(x.start_date)}</td>
                <td style={{ display: "flex", gap: 6 }}>
                  {x.active && <button className="btn btn-sm" onClick={() => act(() => api.post(`/money/sips/${x.id}/stop`, {}), "SIP stopped")}>Stop</button>}
                  <button className="btn btn-sm btn-red" onClick={() => {
                    if (confirm(`Delete this SIP and its estimated installments?\n${x.scheme}`))
                      act(() => api.delete(`/money/sips/${x.id}`), "SIP deleted");
                  }}>Delete</button>
                </td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
      <AddSip onAdded={() => { refetch(); watchJob(); }} />
    </div>
  );
}

function Funds({ s }) {
  if (!s.mf.holdings.length) return null;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header">
        <div className="card-title">Mutual funds</div>
        <div style={sub}>valued at AMFI NAV · {inr(s.mf.value)}</div>
      </div>
      <div className="table-wrap"><table>
        <thead><tr><th>Fund</th><th className="right">Units</th><th className="right">Invested</th><th className="right">Value</th>
          <th className="right">Gain</th><th className="right">XIRR</th><th className="right">SIP / month</th></tr></thead>
        <tbody>
          {s.mf.holdings.map(r => (
            <tr key={r.code}>
              <td>
                <div style={{ fontWeight: 600, whiteSpace: "normal", maxWidth: 420 }}>{r.scheme}</div>
                <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
                  <span className="badge badge-muted">{(r.category || "").split(" - ").pop() || r.asset_class}</span>
                  {r.estimated && <span className="badge badge-yellow" title="Includes SIP installments estimated from NAV">estimated</span>}
                </div>
              </td>
              <td className="right">{r.units.toLocaleString("en-IN", { maximumFractionDigits: 3 })}
                <div style={sub}>NAV {r.nav} · {day(r.nav_date)}</div></td>
              <td className="right">{inr(r.invested)}</td>
              <td className="right">{inr(r.value)}</td>
              <td className={`right ${cls(r.gain)}`}>{signedInr(r.gain)}<div style={{ fontSize: 12 }}>{signed(r.gain_pct)}</div></td>
              <td className="right">{r.xirr == null ? <span style={sub}>under 1 yr</span> : `${r.xirr.toFixed(1)}%`}</td>
              <td className="right">{r.sip_amount ? inr(r.sip_amount) : "—"}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

function Stocks({ s, refetch }) {
  const toast = useToast();
  const [form, setForm] = useState({ symbol: "", qty: "", avg_price: "" });
  async function add() {
    try {
      await api.post("/money/stocks", { symbol: form.symbol, qty: Number(form.qty), avg_price: Number(form.avg_price) });
      setForm({ symbol: "", qty: "", avg_price: "" });
      toast("Holding saved", "success");
      refetch();
    } catch (e) { toast(e.message, "error"); }
  }
  async function remove(h) {
    if (!confirm(`Remove ${h.symbol}?`)) return;
    try { await api.delete(`/money/stocks/${h.id}`); refetch(); } catch (e) { toast(e.message, "error"); }
  }
  const rows = s.stocks.holdings;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header">
        <div className="card-title">Stocks</div>
        <div style={sub}>last close · {inr(s.stocks.value)}</div>
      </div>
      {rows.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>Stock</th><th className="right">Qty</th><th className="right">Avg</th><th className="right">Last</th>
            <th className="right">Value</th><th className="right">Gain</th><th className="right">Day</th><th></th></tr></thead>
          <tbody>
            {rows.map(r => (
              <tr key={r.id}>
                <td><div style={{ fontWeight: 600 }}>{r.symbol}</div>
                  <div style={{ display: "flex", gap: 4, marginTop: 4 }}>
                    <span className="badge badge-muted">{r.sector}</span><span className="badge badge-blue">{r.source}</span>
                  </div></td>
                <td className="right">{r.qty}</td>
                <td className="right">{inr(r.avg_price, 2)}</td>
                <td className="right">{r.ltp == null ? "—" : inr(r.ltp, 2)}<div style={sub}>{day(r.price_date)}</div></td>
                <td className="right">{inr(r.value)}</td>
                <td className={`right ${cls(r.gain)}`}>{signedInr(r.gain)}<div style={{ fontSize: 12 }}>{signed(r.gain_pct)}</div></td>
                <td className={`right ${cls(r.day_change)}`}>{signedInr(r.day_change)}</td>
                <td><button className="btn btn-sm btn-red" onClick={() => remove(r)}>✕</button></td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
      <div className="card-body" style={{ borderTop: rows.length ? "1px solid var(--border)" : "none" }}>
        <div style={{ display: "flex", gap: 10, alignItems: "end", flexWrap: "wrap" }}>
          <div className="form-group"><label className="form-label">NSE symbol</label>
            <input className="input" value={form.symbol} placeholder="RELIANCE" onChange={e => setForm({ ...form, symbol: e.target.value.toUpperCase() })} /></div>
          <div className="form-group"><label className="form-label">Quantity</label>
            <input className="input" type="number" value={form.qty} onChange={e => setForm({ ...form, qty: e.target.value })} /></div>
          <div className="form-group"><label className="form-label">Average price ₹</label>
            <input className="input" type="number" value={form.avg_price} onChange={e => setForm({ ...form, avg_price: e.target.value })} /></div>
          <button className="btn" onClick={add}>Add / update by hand</button>
        </div>
      </div>
    </div>
  );
}

function Imports({ refetch, watchJob }) {
  const toast = useToast();
  const [busy, setBusy] = useState(null);
  const [password, setPassword] = useState("");
  const stockFile = useRef(null), casFile = useRef(null);

  async function upload(path, file, extra = {}) {
    const body = new FormData();
    body.append("file", file);
    Object.entries(extra).forEach(([k, v]) => body.append(k, v));
    const res = await fetch(`/api${path}`, { method: "POST", body });
    const payload = await res.json();
    if (!res.ok) throw new Error(payload?.error || `HTTP ${res.status}`);
    return payload;
  }
  async function importStocks() {
    const f = stockFile.current?.files?.[0];
    if (!f) { toast("Choose the Groww holdings file first", "error"); return; }
    setBusy("stocks");
    try {
      const r = await upload("/money/import/stocks", f);
      toast(`Imported ${r.imported} holdings${r.problems.length ? `; ${r.problems.length} need attention` : ""}`,
        r.problems.length ? "info" : "success");
      r.problems.forEach(p => toast(p, "info"));
      refetch();
    } catch (e) { toast(e.message, "error"); }
    finally { setBusy(null); }
  }
  async function importCas() {
    const f = casFile.current?.files?.[0];
    if (!f) { toast("Choose the CAS PDF first", "error"); return; }
    setBusy("cas");
    try {
      await upload("/money/import/cas", f, { password });
      toast("Reading your statement…", "info");
      watchJob();
      setPassword("");
    } catch (e) { toast(e.message, "error"); }
    finally { setBusy(null); }
  }
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">Import</div>
        <div style={sub}>files are read on this computer only</div></div>
      <div className="card-body" style={{ display: "grid", gridTemplateColumns: "1fr 1fr", gap: 24 }}>
        <div>
          <div style={{ fontWeight: 600, marginBottom: 6 }}>Stocks from Groww</div>
          <div style={{ ...sub, marginBottom: 10 }}>
            Download your stock holdings statement from Groww as Excel (.xlsx) and choose it here. Re-importing replaces
            the previous Groww import; holdings you added by hand stay. Other brokers' holdings CSVs usually work too.
          </div>
          <input ref={stockFile} type="file" accept=".xlsx,.xls,.csv" style={{ marginBottom: 10, display: "block" }} />
          <button className="btn btn-primary" disabled={busy === "stocks"} onClick={importStocks}>
            {busy === "stocks" ? "Importing…" : "Import holdings"}</button>
        </div>
        <div>
          <div style={{ fontWeight: 600, marginBottom: 6 }}>Mutual funds from a CAS statement</div>
          <div style={{ ...sub, marginBottom: 10 }}>
            Request a <strong>Detailed</strong> Consolidated Account Statement (CAMS + KFintech) from camsonline.com or
            kfintech.com, covering the period since your first investment. It's emailed as a password-protected PDF.
          </div>
          <input ref={casFile} type="file" accept=".pdf" style={{ marginBottom: 10, display: "block" }} />
          <div style={{ display: "flex", gap: 8 }}>
            <input className="input" type="password" placeholder="PDF password" value={password}
              autoComplete="off" onChange={e => setPassword(e.target.value)} />
            <button className="btn btn-primary" disabled={busy === "cas"} onClick={importCas}>
              {busy === "cas" ? "Uploading…" : "Import CAS"}</button>
          </div>
        </div>
      </div>
    </div>
  );
}

export default function Portfolio() {
  const { data: s, loading, error, refetch } = useFetch("/money/summary");
  const toast = useToast();
  const watchJob = useJob(j => {
    if (j.error) toast(`Portfolio update failed: ${j.error}`, "error");
    else if (j.job === "cas" && j.result) toast(`Statement imported: ${j.result.added} new transactions in ${j.result.schemes} funds`, "success");
    else if (j.result?.installments) toast(`Recorded ${j.result.installments} SIP installments`, "success");
    refetch();
  });
  useEffect(() => { if (s?.job?.running) watchJob(); }, [s?.job?.running]);

  if (loading && !s) return <div className="empty"><span className="spin" /> Loading portfolio…</div>;
  if (error) return <div className="empty"><div className="empty-text">Couldn't load the portfolio: {error}</div></div>;
  const empty = !s.mf.holdings.length && !s.stocks.holdings.length && !s.sips.length;

  return (
    <div>
      <div className="section-header">
        <div>
          <div className="section-title">Portfolio</div>
          <div className="section-sub">Mutual funds at the official AMFI NAV, stocks at the last close. Snapshot saved every evening.</div>
        </div>
        <div className="section-actions">
          {s.job?.running && <span style={sub}><span className="spin" /> {s.job.job === "cas" ? "reading statement" : "updating SIPs"}…</span>}
          <button className="btn" disabled={s.job?.running} onClick={async () => {
            try { await api.post("/money/sync", {}); watchJob(); } catch (e) { toast(e.message, "error"); }
          }}>Update now</button>
        </div>
      </div>

      {empty ? (
        <Notice tone="blue">Start by importing your CAS statement and Groww holdings below, or add your SIPs by hand.
          Past SIP installments are filled in automatically.</Notice>
      ) : (
        <>
          <Summary s={s} />
          {s.checks.map((c, i) => <Notice key={i} tone={LEVEL_TONE[c.level] || "yellow"}>{c.text}</Notice>)}
          <Allocation s={s} refetch={refetch} />
          <Funds s={s} />
        </>
      )}
      <Sips s={s} refetch={refetch} watchJob={watchJob} />
      <Stocks s={s} refetch={refetch} />
      <Imports refetch={refetch} watchJob={watchJob} />
      <div style={{ ...sub, marginBottom: 16 }}>
        Mutual funds held through Groww also appear in your CAS statement: import them from the CAS, not by hand, to avoid counting them twice.
      </div>
    </div>
  );
}
