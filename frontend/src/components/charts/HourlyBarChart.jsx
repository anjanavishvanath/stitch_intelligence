import { useEffect, useId, useRef, useState } from "react";

/*
 * Pieces-per-hour bar chart for today (24 buckets), inline SVG, no deps.
 * Shared by Dashboard and OperatorDetail.
 *
 * Props:
 *   hourly       [{ hour: 0-23, piece_count }]  (missing hours are drawn as 0)
 *   title        section heading
 *   showNow      highlight the current local hour (default true)
 *
 * The SVG is drawn at its real pixel width (ResizeObserver) so text never
 * stretches. Hover or focus a column for the exact count.
 */
const HEIGHT = 220;
const PAD = { l: 36, r: 12, t: 24, b: 26 };
const GAP = 2;          // surface gap between bars
const RADIUS = 4;       // rounded data-end, square at the baseline

export default function HourlyBarChart({ hourly = [], title = "Pieces per hour — today", showNow = true }) {
    const wrapRef = useRef(null);
    const [width, setWidth] = useState(720);
    const [hover, setHover] = useState(null);
    const gradId = useId().replace(/:/g, "");

    useEffect(() => {
        const el = wrapRef.current;
        if (!el || typeof ResizeObserver === "undefined") return;
        const ro = new ResizeObserver(([entry]) => {
            const w = Math.round(entry.contentRect.width);
            if (w > 0) setWidth(w);
        });
        ro.observe(el);
        return () => ro.disconnect();
    }, []);

    const buckets = Array.from({ length: 24 }, (_, h) => hourly.find(x => x.hour === h)?.piece_count ?? 0);
    const total   = buckets.reduce((a, b) => a + b, 0);
    const peak    = Math.max(...buckets);
    const peakHr  = peak > 0 ? buckets.indexOf(peak) : null;
    const nowHr   = showNow ? new Date().getHours() : null;

    const { ticks, top } = niceTicks(peak);
    const innerW = Math.max(width - PAD.l - PAD.r, 10);
    const innerH = HEIGHT - PAD.t - PAD.b;
    const colW   = innerW / 24;
    const barW   = Math.max(colW - GAP, 1);
    const y      = v => PAD.t + innerH - (v / top) * innerH;
    const base   = PAD.t + innerH;
    const labelEvery = width < 480 ? 6 : 3;

    const hv = hover != null ? buckets[hover] : null;

    return (
        <section className="section">
            <div className="chart-head">
                <h2 className="section-title chart-head__title">{title}</h2>
                <div className="chart-head__chips">
                    <span className="chart-chip"><span className="chart-chip__label">Total</span>{total.toLocaleString()}</span>
                    <span className="chart-chip">
                        <span className="chart-chip__label">Peak</span>
                        {peakHr == null ? "—" : `${peak} at ${pad2(peakHr)}:00`}
                    </span>
                    {nowHr != null && (
                        <span className="chart-chip chart-chip--now">
                            <span className="chart-chip__label">This hour</span>{buckets[nowHr]}
                        </span>
                    )}
                </div>
            </div>

            <div className="hourly-chart" ref={wrapRef}>
                <svg
                    className="hourly-chart__svg"
                    width={width} height={HEIGHT}
                    role="img"
                    aria-label={`${title}. ${total} pieces in total${peakHr != null ? `, peak ${peak} at ${peakHr}:00` : ""}.`}
                    onMouseLeave={() => setHover(null)}
                >
                    <defs>
                        <linearGradient id={`g-${gradId}`} x1="0" y1="0" x2="0" y2="1">
                            <stop offset="0%"   stopColor="var(--accent-primary)" stopOpacity="1" />
                            <stop offset="100%" stopColor="var(--accent-primary)" stopOpacity="0.6" />
                        </linearGradient>
                        <linearGradient id={`n-${gradId}`} x1="0" y1="0" x2="0" y2="1">
                            <stop offset="0%"   stopColor="var(--accent-bright)" stopOpacity="1" />
                            <stop offset="100%" stopColor="var(--accent-primary)" stopOpacity="0.7" />
                        </linearGradient>
                    </defs>

                    {/* Gridlines + y labels (recessive) */}
                    {ticks.map(t => (
                        <g key={t}>
                            <line x1={PAD.l} x2={width - PAD.r} y1={y(t)} y2={y(t)}
                                  className={t === 0 ? "hourly-chart__baseline" : "hourly-chart__grid"} />
                            <text x={PAD.l - 8} y={y(t) + 4} textAnchor="end" className="hourly-chart__axis">{t}</text>
                        </g>
                    ))}

                    {/* Bars */}
                    {buckets.map((v, h) => {
                        const x = PAD.l + h * colW + GAP / 2;
                        const isNow = h === nowHr;
                        const dim = hover != null && hover !== h;
                        return (
                            <g key={h} className={dim ? "hourly-chart__bar--dim" : undefined}>
                                {v > 0 ? (
                                    <path
                                        d={barPath(x, base, barW, base - y(v))}
                                        fill={`url(#${isNow ? "n" : "g"}-${gradId})`}
                                        className={isNow ? "hourly-chart__bar hourly-chart__bar--now" : "hourly-chart__bar"}
                                    />
                                ) : (
                                    <rect x={x} y={base - 2} width={barW} height={2} className="hourly-chart__stub" />
                                )}
                                {h % labelEvery === 0 && (
                                    <text x={x + barW / 2} y={HEIGHT - 8} textAnchor="middle" className="hourly-chart__axis">
                                        {pad2(h)}
                                    </text>
                                )}
                                {isNow && (
                                    <text x={x + barW / 2} y={(v > 0 ? y(v) : base) - 8} textAnchor="middle"
                                          className="hourly-chart__now-label">now</text>
                                )}
                                {/* Hit target: the whole column, bigger than the bar */}
                                <rect
                                    x={PAD.l + h * colW} y={PAD.t} width={colW} height={innerH}
                                    className="hourly-chart__hit"
                                    tabIndex={0}
                                    aria-label={`${pad2(h)}:00 to ${pad2((h + 1) % 24)}:00, ${v} piece${v === 1 ? "" : "s"}`}
                                    onMouseEnter={() => setHover(h)}
                                    onFocus={() => setHover(h)}
                                    onBlur={() => setHover(null)}
                                />
                            </g>
                        );
                    })}
                </svg>

                {hover != null && (
                    <div
                        className="hourly-chart__tooltip"
                        style={{
                            left: clamp(PAD.l + hover * colW + colW / 2, 70, width - 70),
                            top: Math.max(y(hv) - 12, 8),
                        }}
                    >
                        <div className="hourly-chart__tooltip-time">{pad2(hover)}:00 – {pad2((hover + 1) % 24)}:00</div>
                        <div className="hourly-chart__tooltip-value">
                            {hv.toLocaleString()} <span>piece{hv === 1 ? "" : "s"}</span>
                        </div>
                    </div>
                )}
            </div>
        </section>
    );
}

// Bar with a rounded top and a square foot on the baseline.
function barPath(x, base, w, h) {
    const r = Math.min(RADIUS, w / 2, h);
    const top = base - h;
    return `M${x},${base} V${top + r} Q${x},${top} ${x + r},${top} H${x + w - r} Q${x + w},${top} ${x + w},${top + r} V${base} Z`;
}

// 3-5 round-number gridlines from 0 to just above the peak.
function niceTicks(max) {
    if (max <= 0) return { ticks: [0, 5], top: 5 };
    const rough = max / 4;
    const mag = 10 ** Math.floor(Math.log10(rough));
    const step = [1, 2, 2.5, 5, 10].map(m => m * mag).find(s => s >= rough && Number.isInteger(s)) ?? Math.ceil(rough);
    const top = Math.ceil(max / step) * step;
    const ticks = [];
    for (let t = 0; t <= top; t += step) ticks.push(t);
    return { ticks, top };
}

const pad2 = n => String(n).padStart(2, "0");
const clamp = (v, lo, hi) => Math.min(Math.max(v, lo), Math.max(lo, hi));
