import { useEffect, useRef } from "react";
import { useFetch, api } from "../hooks/useApi";
import { useToast } from "../hooks/useToast";
import { inr, signed, signedInr, cls, when, day, Notice, sub } from "./ui";

const pct = (x, d = 0) => (x == null ? "—" : `${x > 0 ? "+" : ""}${(x * 100).toFixed(d)}%`);
const STATUS = { open: ["Bidding open", "badge-green"], closed: ["Closed · awaiting listing", "badge-blue"], upcoming: ["Upcoming", "badge-muted"] };
const VERDICT = { strong: ["Strong apply", "badge-green"], apply: ["Apply", "badge-green"], "toss-up": ["Toss-up", "badge-yellow"],
  skip: ["Skip", "badge-red"], wait: ["Too early to call", "badge-muted"] };

// Horizontal range: 10th–90th percentile band, 25th–75th darker, median tick, zero line.
function RangeBar({ e }) {
  const lo = Math.min(e.q10, -0.1), hi = Math.max(e.q90, 0.3);
  const x = v => `${((v - lo) / (hi - lo)) * 100}%`;
  return (
    <div style={{ position: "relative", height: 34, margin: "6px 0 2px" }}>
      <div style={{ position: "absolute", top: 10, left: x(e.q10), width: `calc(${x(e.q90)} - ${x(e.q10)})`, height: 8,
        borderRadius: 4, background: "rgba(77,159,255,0.25)" }} />
      <div style={{ position: "absolute", top: 10, left: x(e.q25), width: `calc(${x(e.q75)} - ${x(e.q25)})`, height: 8,
        borderRadius: 4, background: "rgba(77,159,255,0.55)" }} />
      <div style={{ position: "absolute", top: 5, left: x(e.q50), width: 2, height: 18, background: "var(--text)" }} />
      <div style={{ position: "absolute", top: 2, left: x(0), width: 1, height: 24, background: "var(--muted)" }} />
      <div style={{ position: "absolute", top: 22, left: x(0), transform: "translateX(-50%)", fontSize: 10, color: "var(--muted)" }}>issue price</div>
      <div style={{ position: "absolute", top: 22, left: x(e.q10), transform: "translateX(-50%)", fontSize: 10, color: "var(--text2)" }}>{pct(e.q10)}</div>
      <div style={{ position: "absolute", top: 22, left: x(e.q90), transform: "translateX(-50%)", fontSize: 10, color: "var(--text2)" }}>{pct(e.q90)}</div>
    </div>
  );
}

function Sub({ s }) {
  const items = [["QIB", s.qib], ["NII", s.nii], ["Retail", s.retail], ["Employee", s.employee], ["Total", s.total]].filter(([, v]) => v != null && v > 0);
  if (!items.length) return null;
  return (
    <div style={{ display: "flex", gap: 6, flexWrap: "wrap", marginTop: 8 }}>
      {items.map(([k, v]) => (
        <span key={k} className={`badge ${k === "Total" ? "badge-blue" : "badge-muted"}`}>{k} {v.toFixed(1)}x</span>
      ))}
    </div>
  );
}

function IpoCard({ a }) {
  const [label, badge] = STATUS[a.status] || [a.status, "badge-muted"];
  const e = a.estimate;
  const band = a.band || [];
  return (
    <div className="card" style={{ marginBottom: 12 }}>
      <div className="card-body">
        <div style={{ display: "flex", justifyContent: "space-between", gap: 12, flexWrap: "wrap" }}>
          <div>
            <div style={{ fontWeight: 700, fontSize: 15 }}>{a.company || a.symbol}</div>
            <div style={{ display: "flex", gap: 6, marginTop: 4, flexWrap: "wrap" }}>
              <span className="badge badge-muted">{a.symbol}</span>
              {a.segment === "SME" && <span className="badge badge-yellow">SME</span>}
              <span className={`badge ${badge}`}>{label}</span>
              {e && VERDICT[a.verdict] && <span className={`badge ${VERDICT[a.verdict][1]}`}>{VERDICT[a.verdict][0]}</span>}
            </div>
          </div>
          <div style={{ textAlign: "right", ...sub }}>
            {day(a.open_date)} → {day(a.close_date)}
            <div>{band[1] ? (band[0] !== band[1] ? `₹${band[0]}–${band[1]}` : `₹${band[1]}`) : ""}
              {a.lot ? ` · lot ${a.lot} (${inr(a.lot_value)})` : ""}{a.issue_size_cr ? ` · ₹${a.issue_size_cr.toLocaleString("en-IN")} cr` : ""}</div>
          </div>
        </div>
        <Sub s={a.subscription || {}} />

        {e && a.verdict === "wait" && (
          <div style={{ fontSize: 13, marginTop: 12 }}>
            Institutions bid mostly on the last afternoon, so a weak reading now means little: about half of such IPOs still listed higher.
            On today's numbers the chance is {(e.p_up * 100).toFixed(0)}%. The final call comes after 4 pm on {day(a.close_date)}.
          </div>
        )}
        {e && a.verdict !== "wait" && (
          <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1.4fr) minmax(0,1fr)", gap: 20, marginTop: 14 }}>
            <div>
              <div style={{ fontSize: 13 }}>
                Expected listing <strong className={cls(e.q50)}>{pct(e.q50)}</strong>, likely between {pct(e.q10)} and {pct(e.q90)} ·{" "}
                <strong>{(e.p_up * 100).toFixed(0)}%</strong> chance of listing above issue price
                {a.book_locked && a.tier_record?.calls > 0 && <span style={sub}> ({a.tier_record.hit_pct.toFixed(0)}% of {a.tier_record.calls} past calls like this did)</span>}
              </div>
              <RangeBar e={e} />
              {a.base_rate?.n > 0 && (
                <div style={{ ...sub, marginTop: 6 }}>
                  Rule of thumb: past IPOs subscribed {a.base_rate.subscription} listed a median {signed(a.base_rate.median_gain_pct, 0)},{" "}
                  {a.base_rate.listed_above_issue_pct}% above issue ({a.base_rate.n} IPOs)
                </div>
              )}
              {a.if_allotted && (
                <div style={{ fontSize: 13, marginTop: 10 }}>
                  If allotted one lot: <strong className={cls(a.if_allotted.q50)}>{signedInr(a.if_allotted.q50)}</strong>{" "}
                  <span style={sub}>(range {signedInr(a.if_allotted.q10)} to {signedInr(a.if_allotted.q90)})</span>
                  {a.allotment_odds && <> · allotment odds {a.allotment_odds >= 1 ? "certain" : `at least 1 in ${Math.round(1 / a.allotment_odds).toLocaleString("en-IN")}`}</>}
                  {a.expected_per_application != null && <> · <strong>≈{signedInr(a.expected_per_application)}</strong> expected per application</>}
                </div>
              )}
            </div>
            {a.comparables?.length > 0 && (
              <div>
                <div style={{ ...sub, marginBottom: 4 }}>Most similar past IPOs (subscription and size)</div>
                <table><tbody>
                  {a.comparables.map(c => (
                    <tr key={c.symbol + c.year}>
                      <td style={{ padding: "4px 8px" }}>{c.symbol} <span style={sub}>{c.year}</span></td>
                      <td className="right" style={{ padding: "4px 8px" }}>{c.total}x</td>
                      <td className={`right ${cls(c.gain_pct)}`} style={{ padding: "4px 8px" }}>{signed(c.gain_pct, 0)}</td>
                    </tr>
                  ))}
                </tbody></table>
              </div>
            )}
          </div>
        )}
        {!e && a.base_rate?.n && a.segment === "SME" && (
          <div style={{ fontSize: 13, marginTop: 12 }}>
            Past SME IPOs subscribed {a.base_rate.subscription}: <strong>{a.base_rate.listed_above_issue_pct}%</strong> listed above issue,
            median {signed(a.base_rate.median_gain_pct, 0)} ({a.base_rate.n} IPOs, {a.base_rate.scope}).
          </div>
        )}
        {(a.notes || []).map((n, i) => <div key={i} style={{ ...sub, marginTop: 8, fontStyle: "italic" }}>{n}</div>)}
      </div>
    </div>
  );
}

function Evidence({ m }) {
  const ev = m.oos || {};
  const t = (ev.tiers || []).find(x => x.tier === "strong") || {};
  const skip = (ev.tiers || []).find(x => x.tier === "skip") || {};
  const stats = [
    { label: "Tested on", value: `${ev.ipos} IPOs`, sub: ev.period, accent: "stat-blue" },
    { label: "Typical error", value: `±${ev.model?.mae_pct} pts`, sub: `rule of thumb ±${ev.subscription_rule?.mae_pct} · naive ±${ev.naive?.mae_pct}`, accent: "stat-purple" },
    { label: "Inside 'likely' range", value: `${ev.interval_80_coverage_pct}%`, sub: "of actual listings (aim: 80%)", accent: "stat-yellow" },
    { label: "'Strong apply' calls", value: `${t.hit_pct}% up`, sub: `${t.calls} calls, avg ${signed(t.avg_gain_pct, 1)} · 'skip' avg ${signed(skip.avg_gain_pct, 1)}`, accent: "stat-green" },
  ];
  return (
    <div className="stats-grid">
      {stats.map(s => (
        <div key={s.label} className={`stat ${s.accent}`}>
          <div className="stat-label">{s.label}</div>
          <div className="stat-value" style={{ fontSize: 22 }}>{s.value}</div>
          <div className="stat-sub">{s.sub}</div>
        </div>
      ))}
    </div>
  );
}

const TIERS = [["strong", "Strong apply", "90%+"], ["apply", "Apply", "80–90%"], ["toss-up", "Toss-up", "50–80%"], ["skip", "Skip", "under 50%"]];

function Tiers({ m }) {
  const rows = m.oos?.tiers || [];
  if (!rows.length) return null;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">What each call has been worth</div>
        <div style={sub}>one retail lot per IPO, weighted by allotment odds, after selling costs, before tax</div></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Call</th><th className="right">Chance shown</th><th className="right">IPOs</th><th className="right">Listed higher</th>
          <th className="right">Average gain</th><th className="right">Expected per application</th><th className="right">Expected per year</th></tr></thead>
        <tbody>{TIERS.map(([k, name, range]) => {
          const t = rows.find(r => r.tier === k);
          return t && (
            <tr key={k}><td>{name}</td><td className="right">{range}</td><td className="right">{t.calls}</td>
              <td className="right">{t.hit_pct}%</td><td className={`right ${cls(t.avg_gain_pct)}`}>{signed(t.avg_gain_pct, 1)}</td>
              <td className={`right ${cls(t.expected_rs_per_application)}`}>{signedInr(t.expected_rs_per_application)}</td>
              <td className={`right ${cls(t.expected_rs_per_year)}`}>{signedInr(t.expected_rs_per_year)}</td></tr>);
        })}</tbody>
      </table></div>
    </div>
  );
}

function Buckets({ m }) {
  return (
    <div className="card">
      <div className="card-header"><div className="card-title">How mainboard IPOs listed, by total subscription</div>
        <div style={sub}>{m.train_period}</div></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Subscribed</th><th className="right">IPOs</th><th className="right">Median gain</th>
          <th className="right">Listed above issue</th><th className="right">10th–90th pct</th></tr></thead>
        <tbody>
          {m.bucket_table.map(b => (
            <tr key={b.subscription}>
              <td>{b.subscription}</td><td className="right">{b.n}</td>
              <td className={`right ${cls(b.median_gain_pct)}`}>{signed(b.median_gain_pct, 1)}</td>
              <td className="right">{b.listed_above_issue_pct == null ? "—" : `${b.listed_above_issue_pct}%`}</td>
              <td className="right">{signed(b.q10_pct, 0)} to {signed(b.q90_pct, 0)}</td>
            </tr>
          ))}
        </tbody>
      </table></div>
    </div>
  );
}

function LiveRecord({ r }) {
  if (!r) return null;
  return (
    <div className="card">
      <div className="card-header"><div className="card-title">Live record: estimates vs actual listings</div></div>
      <div className="card-body" style={{ fontSize: 13 }}>
        {r.scored ? (
          <>Scored {r.scored} IPOs: typical error ±{r.mae_pct} pts · {r.in_range_pct}% inside the likely range ·
            direction right {r.direction_right_pct}%{r.flagged ? ` · 'apply' calls averaged ${signed(r.flagged_avg_gain_pct, 1)}, ${r.flagged_hit_pct}% up` : ""}.</>
        ) : (
          <span style={sub}>Estimates made after bidding closes are saved and scored on listing day. {r.predicted} waiting so far.</span>
        )}
      </div>
      {r.rows?.length > 0 && (
        <div className="table-wrap"><table>
          <thead><tr><th>IPO</th><th>Closed</th><th className="right">Estimate</th><th className="right">Actual</th></tr></thead>
          <tbody>
            {r.rows.slice(0, 12).map(x => (
              <tr key={x.symbol}>
                <td>{x.symbol}</td><td>{day(x.close_date)}</td>
                <td className="right">{pct(x.q50)} <span style={sub}>({pct(x.q10)}…{pct(x.q90)})</span></td>
                <td className={`right ${cls(x.actual_gain)}`}>{x.actual_gain == null ? "pending" : pct(x.actual_gain, 1)}</td>
              </tr>
            ))}
          </tbody>
        </table></div>
      )}
    </div>
  );
}

export default function IPOs() {
  const { data, loading, error, refetch } = useFetch("/ipo");
  const toast = useToast();
  const timer = useRef(null);
  useEffect(() => () => clearInterval(timer.current), []);
  function watch() {
    clearInterval(timer.current);
    timer.current = setInterval(async () => {
      try {
        const j = await api.get("/ipo/job");
        if (!j.running) {
          clearInterval(timer.current);
          if (j.error) toast(`IPO refresh failed: ${j.error}`, "error");
          refetch();
        }
      } catch { clearInterval(timer.current); }
    }, 2500);
  }
  useEffect(() => { if (data?.job?.running) watch(); }, [data?.job?.running]);
  async function refresh() {
    try { await api.post("/ipo/refresh", {}); toast("Checking NSE for IPOs…", "info"); refetch(); watch(); }
    catch (e) { toast(e.message, "error"); }
  }

  if (loading && !data) return <div className="empty"><span className="spin" /> Loading…</div>;
  if (error) return <div className="empty"><div className="empty-text">Couldn't load IPOs: {error}</div></div>;
  const m = data.model, latest = data.latest, running = data.job?.running;
  const list = latest?.analyses || [];

  return (
    <div>
      <div className="section-header">
        <div>
          <div className="section-title">IPOs</div>
          <div className="section-sub">
            Open, upcoming and just-closed issues from NSE. Mainboard calls come from a model tested month by month
            on past listings; SME IPOs get historical base rates.
            {latest?.mood?.ipos > 0 && <> Last {latest.mood.days} days: {latest.mood.ipos} mainboard listings, {latest.mood.up_pct}% opened
              above issue, median {signed(latest.mood.median_pct, 1)}.</>}
          </div>
        </div>
        <div className="section-actions">
          <span style={sub}>{latest ? `checked ${when(latest.generated_at)}` : "not checked yet"}</span>
          <button className="btn btn-primary" disabled={running} onClick={refresh}>
            {running && <span className="spin" />}{running ? "Checking…" : "Refresh"}</button>
        </div>
      </div>

      {!m && <Notice>The IPO model hasn't been trained yet. Run <code>python -m ipo.dataset</code> then <code>python -m ipo.model</code>.</Notice>}
      {m && <Evidence m={m} />}
      <Notice tone="blue" style={{ marginBottom: 12 }}>
        <strong>On closing day:</strong> apply before 3:45 pm, but approve the UPI mandate only after the final call, just after 4 pm.
        By then institutions can no longer bid or withdraw. You have until 5 pm to approve or cancel.
      </Notice>

      {list.length === 0 ? (
        <div className="empty"><div className="empty-icon">📭</div>
          <div className="empty-text">{latest ? "No open, upcoming or just-closed IPOs right now." : "Click Refresh to check NSE."}</div></div>
      ) : list.map(a => <IpoCard key={a.symbol} a={a} />)}

      <Notice tone="muted" style={{ marginTop: 4 }}>
        Retail allotment in oversubscribed IPOs is a lottery: odds shown are a floor.
        Grey-market premium is not used. Not investment advice.
      </Notice>

      {m && <Tiers m={m} />}
      {m && (
        <div style={{ display: "grid", gridTemplateColumns: "minmax(0,1fr) minmax(0,1fr)", gap: 16, marginBottom: 16 }}>
          <Buckets m={m} />
          <LiveRecord r={data.record} />
        </div>
      )}
    </div>
  );
}
