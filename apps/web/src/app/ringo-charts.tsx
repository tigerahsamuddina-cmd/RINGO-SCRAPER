"use client";

import { useId } from "react";

type Point = [number, number];

function smoothPath(points: Point[]): string {
  if (points.length === 0) return "";
  if (points.length === 1) return `M${points[0][0]},${points[0][1]}`;
  let d = `M${points[0][0].toFixed(1)},${points[0][1].toFixed(1)}`;
  for (let i = 0; i < points.length - 1; i += 1) {
    const p0 = points[i - 1] || points[i];
    const p1 = points[i];
    const p2 = points[i + 1];
    const p3 = points[i + 2] || p2;
    const c1x = p1[0] + (p2[0] - p0[0]) / 6;
    const c1y = p1[1] + (p2[1] - p0[1]) / 6;
    const c2x = p2[0] - (p3[0] - p1[0]) / 6;
    const c2y = p2[1] - (p3[1] - p1[1]) / 6;
    d += ` C${c1x.toFixed(1)},${c1y.toFixed(1)} ${c2x.toFixed(1)},${c2y.toFixed(1)} ${p2[0].toFixed(1)},${p2[1].toFixed(1)}`;
  }
  return d;
}

function toPoints(values: number[], width: number, height: number, max: number, padTop = 10, padBottom = 4): Point[] {
  const safeMax = max <= 0 ? 1 : max;
  const step = values.length > 1 ? width / (values.length - 1) : 0;
  return values.map((value, index) => [
    index * step,
    padTop + (1 - value / safeMax) * (height - padTop - padBottom),
  ]);
}

/** Smooth gradient area chart with an optional dashed comparison series. */
export function AreaChart({
  values,
  compare,
  height = 160,
  labels,
  ariaLabel,
}: {
  values: number[];
  compare?: number[];
  height?: number;
  labels?: string[];
  ariaLabel: string;
}) {
  const uid = useId().replace(/:/g, "");
  const width = 700;
  const max = Math.max(4, ...values, ...(compare || [])) * 1.15;
  const points = toPoints(values, width, height, max);
  const comparePoints = compare && compare.length === values.length ? toPoints(compare, width, height, max) : null;
  const line = smoothPath(points);
  const area = points.length ? `${line} L${width},${height} L0,${height} Z` : "";
  const last = points[points.length - 1];
  const gridLines = [0, 1, 2, 3].map((index) => 10 + (index * (height - 14)) / 3);

  return (
    <figure className="aurora-chart" aria-label={ariaLabel} role="img">
      <svg viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" width="100%" height={height}>
        <defs>
          <linearGradient id={`area-${uid}`} x1="0" y1="0" x2="0" y2="1">
            <stop offset="0" stopColor="var(--a-gold)" stopOpacity="0.32" />
            <stop offset="1" stopColor="var(--a-gold)" stopOpacity="0" />
          </linearGradient>
        </defs>
        {gridLines.map((y) => (
          <line key={y} x1="0" x2={width} y1={y} y2={y} className="aurora-chart-grid" vectorEffect="non-scaling-stroke" />
        ))}
        {comparePoints && (
          <path d={smoothPath(comparePoints)} className="aurora-chart-compare" fill="none" vectorEffect="non-scaling-stroke" />
        )}
        {area && <path d={area} fill={`url(#area-${uid})`} />}
        {line && <path d={line} className="aurora-chart-glow" fill="none" vectorEffect="non-scaling-stroke" />}
        {line && <path d={line} className="aurora-chart-line" fill="none" vectorEffect="non-scaling-stroke" />}
      </svg>
      {last && (
        <span
          className="aurora-chart-dot"
          style={{ left: `${(last[0] / width) * 100}%`, top: `${(last[1] / height) * 100}%` }}
          aria-hidden="true"
        />
      )}
      {labels && labels.length > 0 && (
        <figcaption className="aurora-chart-axis">
          {labels.map((label, index) => <span key={`${label}-${index}`}>{label}</span>)}
        </figcaption>
      )}
    </figure>
  );
}

/** Tiny trend line for KPI tiles. */
export function Sparkline({ values, color = "var(--a-teal)", height = 36 }: { values: number[]; color?: string; height?: number }) {
  const uid = useId().replace(/:/g, "");
  const width = 180;
  const series = values.length > 1 ? values : [0, ...(values.length ? values : [0])];
  const max = Math.max(1, ...series) * 1.1;
  const points = toPoints(series, width, height, max, 4, 3);
  const line = smoothPath(points);
  return (
    <svg className="aurora-spark" viewBox={`0 0 ${width} ${height}`} preserveAspectRatio="none" width="100%" height={height} aria-hidden="true">
      <defs>
        <linearGradient id={`spark-${uid}`} x1="0" y1="0" x2="0" y2="1">
          <stop offset="0" stopColor={color} stopOpacity="0.3" />
          <stop offset="1" stopColor={color} stopOpacity="0" />
        </linearGradient>
      </defs>
      <path d={`${line} L${width},${height} L0,${height} Z`} fill={`url(#spark-${uid})`} />
      <path d={line} fill="none" stroke={color} strokeWidth="2" strokeLinecap="round" vectorEffect="non-scaling-stroke" />
    </svg>
  );
}

/** Circular progress ring (0–100). */
export function ProgressRing({ value, size = 86, stroke = 9, label }: { value: number; size?: number; stroke?: number; label?: string }) {
  const clamped = Math.max(0, Math.min(100, value));
  const radius = (size - stroke) / 2;
  const circumference = 2 * Math.PI * radius;
  return (
    <div className="aurora-ring" style={{ width: size, height: size }}>
      <svg width={size} height={size} viewBox={`0 0 ${size} ${size}`} aria-hidden="true">
        <circle cx={size / 2} cy={size / 2} r={radius} fill="none" className="aurora-ring-track" strokeWidth={stroke} />
        <circle
          cx={size / 2}
          cy={size / 2}
          r={radius}
          fill="none"
          className="aurora-ring-value"
          strokeWidth={stroke}
          strokeLinecap="round"
          strokeDasharray={`${(clamped / 100) * circumference} ${circumference}`}
          transform={`rotate(-90 ${size / 2} ${size / 2})`}
        />
      </svg>
      <strong>{label ?? `${Math.round(clamped)}%`}</strong>
    </div>
  );
}

/** Small bar series, last bars highlighted. */
export function MiniBars({ values, highlight = 4, height = 36 }: { values: number[]; highlight?: number; height?: number }) {
  const max = Math.max(1, ...values);
  return (
    <div className="aurora-bars" style={{ height }} aria-hidden="true">
      {values.map((value, index) => (
        <i
          key={index}
          className={index >= values.length - highlight ? "on" : ""}
          style={{ height: `${Math.max(8, (value / max) * 100)}%` }}
        />
      ))}
    </div>
  );
}
