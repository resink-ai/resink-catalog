import { useMemo, useState } from "react";
import { isNumberType, type QueryResult } from "./api";

export type Kind = "bar" | "line" | "scatter";
const MAX_POINTS = 2000;
const W = 640;
const H = 320;
const M = { l: 56, r: 12, t: 12, b: 44 };

const num = (v: unknown): number | null => {
  if (typeof v === "number" && Number.isFinite(v)) return v;
  if (typeof v === "string" && v.trim() !== "" && Number.isFinite(Number(v))) return Number(v);
  return null;
};

export type Point = { x: number; y: number; label: string };

/** The points of a chart. Bars and lines take any x (categories keep their order); a scatter needs numbers on both axes.
 * Rows whose y is not a number are left out and counted. */
export function points(result: QueryResult, xCol: string, yCol: string, kind: Kind): { pts: Point[]; skipped: number; total: number } {
  const xi = result.columns.indexOf(xCol);
  const yi = result.columns.indexOf(yCol);
  const pts: Point[] = [];
  let skipped = 0;
  result.rows.forEach((r, i) => {
    const y = num(r[yi]);
    const xv = r[xi];
    const x = kind === "scatter" ? num(xv) : i;
    if (y === null || x === null) {
      skipped++;
      return;
    }
    pts.push({ x, y, label: xv === null || xv === undefined ? "" : String(xv) });
  });
  return { pts: pts.slice(0, MAX_POINTS), skipped: skipped + Math.max(0, pts.length - MAX_POINTS), total: result.rows.length };
}

export function ticks(lo: number, hi: number, n = 5): number[] {
  if (lo === hi) return [lo];
  const step = Math.pow(10, Math.floor(Math.log10((hi - lo) / n)));
  const err = (hi - lo) / n / step;
  const nice = (err < 1.5 ? 1 : err < 3 ? 2 : err < 7 ? 5 : 10) * step;
  const out: number[] = [];
  for (let v = Math.ceil(lo / nice) * nice; v <= hi + 1e-9; v += nice) out.push(Math.round(v / nice) * nice);
  return out;
}

const fmt = (v: number) => (Math.abs(v) >= 1e6 || (v !== 0 && Math.abs(v) < 1e-3) ? v.toExponential(1) : String(Math.round(v * 1000) / 1000));

/** Bar, line and scatter charts of a query result, drawn as SVG (no chart library). The result stays a table below. */
export function Chart({ result }: { result: QueryResult }) {
  // the types say which columns are numbers (an exact amount comes as text); without them, the values decide
  const numeric = result.types
    ? result.columns.filter((_, i) => isNumberType(result.types?.[i]))
    : result.columns.filter((_, i) => result.rows.some((r) => num(r[i]) !== null));
  const [kind, setKind] = useState<Kind>("bar");
  const [x, setX] = useState(result.columns[0] ?? "");
  const [y, setY] = useState(numeric.find((c) => c !== result.columns[0]) ?? numeric[0] ?? "");
  const { pts, skipped, total } = useMemo(() => points(result, x, y, kind), [result, x, y, kind]);

  if (numeric.length === 0) return <p className="muted">There is no numeric column to chart.</p>;
  const xs = pts.map((p) => p.x);
  const ys = pts.map((p) => p.y);
  const xlo = Math.min(...xs, 0), xhi = Math.max(...xs, 1);
  let ylo = Math.min(...ys, kind === "bar" ? 0 : Infinity), yhi = Math.max(...ys, kind === "bar" ? 0 : -Infinity);
  if (!Number.isFinite(ylo)) ylo = 0;
  if (!Number.isFinite(yhi)) yhi = 1;
  if (ylo === yhi) yhi = ylo + 1;
  const sx = (v: number) => M.l + ((v - (kind === "scatter" ? Math.min(...xs) : xlo)) / ((kind === "scatter" ? Math.max(...xs) : xhi) - (kind === "scatter" ? Math.min(...xs) : xlo) || 1)) * (W - M.l - M.r);
  const sy = (v: number) => H - M.b - ((v - ylo) / (yhi - ylo)) * (H - M.t - M.b);
  const bw = Math.max(1, ((W - M.l - M.r) / Math.max(pts.length, 1)) * 0.8);
  const labelEvery = Math.max(1, Math.ceil(pts.length / 12));
  return (
    <section aria-label="Chart" className="chart">
      <div className="row">
        <label htmlFor="chart-kind">Chart type</label>
        <select id="chart-kind" value={kind} onChange={(e) => setKind(e.target.value as Kind)}>
          <option value="bar">Bar</option>
          <option value="line">Line</option>
          <option value="scatter">Scatter</option>
        </select>
        <label htmlFor="chart-x">X</label>
        <select id="chart-x" value={x} onChange={(e) => setX(e.target.value)}>
          {(kind === "scatter" ? numeric : result.columns).map((c) => <option key={c}>{c}</option>)}
        </select>
        <label htmlFor="chart-y">Y</label>
        <select id="chart-y" value={y} onChange={(e) => setY(e.target.value)}>
          {numeric.map((c) => <option key={c}>{c}</option>)}
        </select>
      </div>
      {skipped > 0 && <p className="muted small" role="note">{skipped} of {total} rows are not drawn (no number in X or Y{pts.length >= MAX_POINTS ? `, or over the ${MAX_POINTS} points a chart shows` : ""}).</p>}
      {pts.length === 0 ? (
        <p className="muted">Nothing to draw for these columns.</p>
      ) : (
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label={`${kind} chart of ${y} by ${x}, ${pts.length} points`} className="chart-svg">
          {ticks(ylo, yhi).map((t) => (
            <g key={t}>
              <line x1={M.l} x2={W - M.r} y1={sy(t)} y2={sy(t)} className="grid" />
              <text x={M.l - 6} y={sy(t) + 4} textAnchor="end" className="tick">{fmt(t)}</text>
            </g>
          ))}
          {kind === "scatter" &&
            ticks(Math.min(...xs), Math.max(...xs)).map((t) => (
              <text key={t} x={sx(t)} y={H - M.b + 16} textAnchor="middle" className="tick">{fmt(t)}</text>
            ))}
          {kind !== "scatter" &&
            pts.map((p, i) =>
              i % labelEvery === 0 ? (
                <text key={i} x={sx(i) + (kind === "bar" ? bw / 2 : 0)} y={H - M.b + 16} textAnchor="middle" className="tick">{p.label.slice(0, 10)}</text>
              ) : null,
            )}
          <line x1={M.l} x2={W - M.r} y1={sy(Math.max(ylo, Math.min(0, yhi)))} y2={sy(Math.max(ylo, Math.min(0, yhi)))} className="axis" />
          {kind === "bar" &&
            pts.map((p, i) => (
              <rect key={i} data-point x={sx(i)} y={Math.min(sy(p.y), sy(0))} width={bw} height={Math.abs(sy(p.y) - sy(0))} className="mark">
                <title>{`${p.label}: ${p.y}`}</title>
              </rect>
            ))}
          {kind === "line" && <polyline fill="none" className="line" points={pts.map((p, i) => `${sx(i)},${sy(p.y)}`).join(" ")} />}
          {(kind === "line" || kind === "scatter") &&
            pts.map((p, i) => (
              <circle key={i} data-point cx={sx(kind === "line" ? i : p.x)} cy={sy(p.y)} r={kind === "scatter" ? 3 : 2.5} className="mark">
                <title>{`${p.label}: ${p.y}`}</title>
              </circle>
            ))}
          <text x={W / 2} y={H - 4} textAnchor="middle" className="tick">{x}</text>
          <text transform={`translate(12 ${H / 2}) rotate(-90)`} textAnchor="middle" className="tick">{y}</text>
        </svg>
      )}
    </section>
  );
}
