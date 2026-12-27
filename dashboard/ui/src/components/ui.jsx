export const inr = (v, d = 0) =>
  v == null ? "—" : "₹" + Number(v).toLocaleString("en-IN", { minimumFractionDigits: d, maximumFractionDigits: d });

export const signed = (v, d = 2, unit = "%") =>
  v == null ? "—" : `${v > 0 ? "+" : ""}${Number(v).toFixed(d)}${unit}`;

export const signedInr = v =>
  v == null ? "—" : `${v > 0 ? "+" : v < 0 ? "−" : ""}${inr(Math.abs(v))}`;

export const cls = v => (v == null ? "neu" : v > 0 ? "pos" : v < 0 ? "neg" : "neu");

export const when = iso =>
  iso ? new Date(iso).toLocaleString("en-IN", { dateStyle: "medium", timeStyle: "short" }) : "—";

export const day = iso =>
  iso ? new Date(iso + "T00:00:00").toLocaleDateString("en-IN", { day: "numeric", month: "short", year: "numeric" }) : "—";

const TONES = { yellow: "255,184,0", red: "255,77,106", blue: "77,159,255", green: "0,212,170", muted: "90,106,138" };

export function Notice({ tone = "yellow", children, style }) {
  const rgb = TONES[tone] || TONES.yellow;
  return (
    <div style={{
      border: `1px solid rgba(${rgb},0.35)`, background: `rgba(${rgb},0.08)`, color: "var(--text)",
      borderRadius: "var(--radius-sm)", padding: "10px 14px", marginBottom: 12, fontSize: 13, ...style,
    }}>{children}</div>
  );
}

export const sub = { fontSize: 12, color: "var(--text2)" };
