import { useFetch } from "../hooks/useApi";

export default function MarketBanner() {
  const { data } = useFetch("/market");
  if (!data) return null;
  if (!data.nifty_price) return (
    <div className="regime">
      <span style={{ color: "var(--text2)" }}>Market data unavailable right now (Nifty fetch failed). Refresh in a minute.</span>
    </div>
  );
  const bull = data.bullish;
  return (
    <div className={`regime ${bull ? "regime-bull" : "regime-bear"}`}>
      <div className="regime-dot" />
      <span style={{ fontWeight: 600, color: bull ? "var(--green)" : "var(--red)" }}>
        {bull ? "BULLISH" : "BEARISH"} MARKET
      </span>
      <span style={{ color: "var(--text2)" }}>
        Nifty 50 &nbsp;
        <strong style={{ color: "var(--text)" }}>
          ₹{data.nifty_price?.toLocaleString("en-IN")}
        </strong>
      </span>
      <span style={{ color: "var(--text2)" }}>
        MA20 ₹{data.ma20?.toLocaleString("en-IN")}
      </span>
      <span className={bull ? "pos" : "neg"}>
        {data.pct_above_ma > 0 ? "+" : ""}{data.pct_above_ma}% vs MA20
      </span>
      {!bull && (
        <span style={{ marginLeft: "auto", fontSize: 12, color: "var(--red)" }}>
          ⚠ Old scanner pauses BUY signals · AI Picks already factor market weakness into their odds
        </span>
      )}
    </div>
  );
}
