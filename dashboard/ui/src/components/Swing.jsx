import { useFetch, api } from "../hooks/useApi";
import { useToast } from "../hooks/useToast";
import { inr, signed, signedInr, cls, when, day, Notice, sub } from "./ui";

const MOOD = { 1: ["Healthy: full size", "badge-green"], 0.5: ["Weak: half size", "badge-yellow"], 0: ["Downtrend: in cash", "badge-red"] };

function Stat({ label, value, note, accent, tone }) {
  return (
    <div className={`stat ${accent}`}>
      <div className="stat-label">{label}</div>
      <div className={`stat-value ${tone || ""}`} style={{ fontSize: 22 }}>{value}</div>
      <div className="stat-sub">{note}</div>
    </div>
  );
}

function Orders({ s }) {
  const sells = s.orders.filter(o => o.side === "SELL"), buys = s.orders.filter(o => o.side === "BUY");
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">Orders for the next open</div>
        <div style={sub}>prices as of {day(s.asof)}</div></div>
      {s.orders.length === 0 ? (
        <div className="card-body" style={{ fontSize: 13 }}>
          No orders. The portfolio rebalances once a week, after the first trading session of the week.
        </div>
      ) : (
        <div className="table-wrap"><table>
          <thead><tr><th></th><th>Stock</th><th className="right">Shares</th><th className="right">Last price</th><th className="right">Amount</th>
            <th className="right">6-month gain</th><th className="right">Below 1-year high</th></tr></thead>
          <tbody>{[...sells, ...buys].map(o => (
            <tr key={o.side + o.symbol}>
              <td><span className={`badge ${o.side === "BUY" ? "badge-green" : "badge-red"}`}>{o.side}</span></td>
              <td style={{ fontWeight: 600 }}>{o.symbol}</td><td className="right">{o.qty}</td><td className="right">{inr(o.close, 2)}</td>
              <td className="right">{inr(o.qty * o.close)}</td><td className={`right ${cls(o.gain_6m_pct)}`}>{signed(o.gain_6m_pct, 0)}</td>
              <td className="right">{o.below_high_pct}%</td>
            </tr>))}</tbody>
        </table></div>
      )}
    </div>
  );
}

function Holdings({ s }) {
  if (!s.holdings.length) return null;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">Holding {s.holdings.length} of up to {s.max_stocks}</div>
        <div style={sub}>cash {inr(s.cash)}</div></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Stock</th><th>Bought</th><th className="right">Shares</th><th className="right">Entry</th><th className="right">Now</th>
          <th className="right">Value</th><th className="right">Gain</th></tr></thead>
        <tbody>{s.holdings.map(h => (
          <tr key={h.symbol}><td style={{ fontWeight: 600 }}>{h.symbol}</td><td>{day(h.entry_date)}</td><td className="right">{h.qty}</td>
            <td className="right">{inr(h.entry, 2)}</td><td className="right">{inr(h.close, 2)}</td><td className="right">{inr(h.value)}</td>
            <td className={`right ${cls(h.ret_pct)}`}>{signed(h.ret_pct, 1)}</td></tr>))}</tbody>
      </table></div>
    </div>
  );
}

function Closed({ s }) {
  if (!s.trades.length) return null;
  return (
    <div className="card" style={{ marginBottom: 16 }}>
      <div className="card-header"><div className="card-title">Closed paper trades ({s.trades.length})</div></div>
      <div className="table-wrap"><table>
        <thead><tr><th>Stock</th><th>Bought</th><th>Sold</th><th className="right">Profit after costs</th><th className="right">Return</th></tr></thead>
        <tbody>{s.trades.slice(0, 30).map(t => (
          <tr key={t.symbol + t.exit_date}><td style={{ fontWeight: 600 }}>{t.symbol}</td><td>{day(t.entry_date)}</td><td>{day(t.exit_date)}</td>
            <td className={`right ${cls(t.profit)}`}>{signedInr(t.profit)}</td><td className={`right ${cls(t.ret_pct)}`}>{signed(t.ret_pct, 1)}</td></tr>))}</tbody>
      </table></div>
    </div>
  );
}

function Tested({ m }) {
  const t = m.stats.test, x = t.strategy;
  return (
    <>
      <div className="stats-grid">
        <Stat label={`Backtest ${m.test_from.slice(0, 4)} onwards`} value={`${signed(x.cagr_pct, 1)} a year`} accent="stat-green"
          note={`all liquid shares ${signed(t.basket.cagr_pct, 1)} · Nifty ${signed(t.nifty.cagr_pct, 1)}`} />
        <Stat label="Worst fall from a peak" value={`−${x.max_drawdown_pct}%`} accent="stat-yellow" note={`Nifty −${t.nifty.max_drawdown_pct}%`} />
        <Stat label="Trades won" value={`${x.win_rate_pct}%`} accent="stat-blue"
          note={`average win ${signed(x.avg_win_pct, 1)}, average loss ${signed(x.avg_loss_pct, 1)}`} />
        <Stat label="Trades a year" value={x.trades_per_year} accent="stat-purple" note={`held about ${x.avg_days} trading days`} />
      </div>
      <div className="card" style={{ marginBottom: 16 }}>
        <div className="card-header"><div className="card-title">Backtest by year</div>
          <div style={sub}>every NSE share liquid at the time, delisted ones included; after fees, before income tax</div></div>
        <div className="table-wrap"><table>
          <thead><tr><th>Year</th><th className="right">Strategy</th><th className="right">All liquid shares</th><th className="right">Nifty 50</th>
            <th className="right">Trades closed</th><th className="right">Won</th></tr></thead>
          <tbody>{m.by_year.map(y => (
            <tr key={y.year}><td>{y.year}</td><td className={`right ${cls(y.strategy_pct)}`}>{signed(y.strategy_pct, 1)}</td>
              <td className={`right ${cls(y.basket_pct)}`}>{signed(y.basket_pct, 1)}</td><td className={`right ${cls(y.nifty_pct)}`}>{signed(y.nifty_pct, 1)}</td>
              <td className="right">{y.trades}</td><td className="right">{y.win_rate_pct == null ? "—" : `${y.win_rate_pct}%`}</td></tr>))}</tbody>
        </table></div>
      </div>
    </>
  );
}

export default function Swing() {
  const { data, loading, error, refetch } = useFetch("/swing");
  const toast = useToast();
  if (loading && !data) return <div className="empty"><span className="spin" /> Loading…</div>;
  if (error) return <div className="empty"><div className="empty-text">Couldn't load the swing portfolio: {error}</div></div>;
  const s = data.latest, m = data.tested, mood = s && MOOD[s.exposure];
  async function toggle() {
    try { await api.post("/swing/pause", { paused: !s.paused }); toast(s.paused ? "Rebalancing resumed" : "Rebalancing paused", "info"); refetch(); }
    catch (e) { toast(e.message, "error"); }
  }
  return (
    <div>
      <div className="section-header">
        <div>
          <div className="section-title">Swing portfolio</div>
          <div className="section-sub">
            Holds the strongest liquid shares near their 1-year highs, reviewed once a week. Winners are kept, faders are sold.
            Paper trading: you decide whether to place the orders.
          </div>
        </div>
        {s && <div className="section-actions">
          <span style={sub}>updated {when(s.generated_at)}</span>
          <button className={`btn btn-sm ${s.paused ? "btn-green" : ""}`} onClick={toggle}>{s.paused ? "Resume" : "Pause"}</button>
        </div>}
      </div>
      {data.failed_checks?.length > 0 && <Notice tone="red"><b>Tracking only: don't place these orders.</b> The rule failed its
        test: {data.failed_checks.join("; ")}.</Notice>}
      {s?.paused && <Notice tone="red">Rebalancing is paused: {s.paused}</Notice>}
      {!s && <Notice tone="blue">The paper portfolio starts at the next weekday evening run (6:30 pm).</Notice>}
      {s && (
        <div className="stats-grid">
          <Stat label="Paper value" value={inr(s.value)} accent="stat-blue" note={s.started ? `started ${day(s.started)} with ${inr(s.capital)}` : "not started"} />
          <Stat label="Return after costs" value={s.started ? signed(s.return_pct, 1) : "—"} tone={cls(s.return_pct)} accent="stat-green"
            note={s.started ? `Nifty ${signed(s.nifty_pct, 1)}` : ""} />
          <Stat label="Market" value={mood ? <span className={`badge ${mood[1]}`}>{mood[0]}</span> : "—"} accent="stat-yellow"
            note={`${s.breadth_pct}% of liquid shares above their 50-day average`} />
          <Stat label="Holdings" value={s.holdings.length} accent="stat-purple" note={`${s.trades.length} trades closed`} />
        </div>
      )}
      {s && <Orders s={s} />}
      {s && <Holdings s={s} />}
      {m && <Tested m={m} />}
      {s && <Closed s={s} />}
      <Notice tone="muted">Fewer than half the trades win; the profit comes from wins being much larger than losses, so skipping trades you
        dislike changes the result. Not investment advice.</Notice>
    </div>
  );
}
