import { useState, useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import { useAuth } from "../utilities/AuthProvider";
import api from "../api";
import HourlyBarChart from "../components/charts/HourlyBarChart";
import { PageSkeleton } from "../components/Skeleton";

const REFRESH_MS = 4000;

export default function Dashboard() {
    const { user } = useAuth();

    const [summary, setSummary] = useState(null);
    const [lines,   setLines]   = useState([]);
    const [hourly,  setHourly]  = useState([]);
    const [loading, setLoading] = useState(true);
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const [sRes, lRes, hRes] = await Promise.all([
                api.get("/summary"),
                api.get("/lines"),
                api.get("/summary/hourly"),
            ]);
            setSummary(sRes.data);
            setLines(lRes.data.lines ?? []);
            setHourly(hRes.data.hourly ?? []);
        } catch (e) {
            console.log("dashboard refresh failed:", e);
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        refresh();
        pollRef.current = setInterval(refresh, REFRESH_MS);
        return () => clearInterval(pollRef.current);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, []);

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">Dashboard</h1>
                    <p className="page-subtitle">
                        {summary?.organization || user?.organization || "…"} · live shop-floor overview
                    </p>
                </div>
            </header>

            {loading && !summary ? (
                <PageSkeleton />
            ) : (
                <>
                    <SummaryStrip summary={summary} />
                    <LinesRow      lines={lines} />
                    <HourlyBarChart hourly={hourly} />
                </>
            )}
        </div>
    );
}


/* ============================================================
 * Top KPI strip
 * ============================================================ */
function SummaryStrip({ summary }) {
    if (!summary) return null;
    const stitching = summary.stitching_ratio_pct ?? 0;

    return (
        <section className="summary-strip">
            <SummaryStat
                label="Active machines"
                value={`${summary.active_devices} / ${summary.total_devices}`}
                sub={`${summary.idle_devices} idle`}
                accent={summary.active_devices > 0 ? "success" : "muted"}
            />
            <SummaryStat
                label="Pieces today"
                value={(summary.pieces_today ?? 0).toLocaleString()}
                sub="across the whole floor"
                accent="info"
            />
            <SummaryStat
                label="Stitching ratio"
                value={`${stitching.toFixed(1)}%`}
                sub="stitching time / cycle time"
                accent={stitching > 50 ? "success" : stitching > 25 ? "warning" : "error"}
            />
            <SummaryStat
                label="Avg trim + wipe"
                value={`${Math.round(summary.avg_trim_wipe_ms ?? 0)} ms`}
                sub="per completed piece"
                accent="muted"
            />
        </section>
    );
}

function SummaryStat({ label, value, sub, accent = "muted" }) {
    return (
        <div className={`summary-stat summary-stat--${accent}`}>
            <div className="summary-stat__label">{label}</div>
            <div className="summary-stat__value">{value}</div>
            <div className="summary-stat__sub">{sub}</div>
        </div>
    );
}


/* ============================================================
 * Lines-at-a-glance row
 * ============================================================ */
function LinesRow({ lines }) {
    return (
        <section className="section">
            <h2 className="section-title">
                Lines
                <span className="badge" style={{ marginLeft: "var(--space-3)" }}>{lines.length}</span>
            </h2>

            {lines.length === 0 ? (
                <div className="empty-state">
                    <h3 className="empty-state__title">No lines assembled yet</h3>
                    <p>
                        <Link to="/lines" className="text-highlight">Create a line</Link>
                        {" "}and add machines as stations to start seeing per-line throughput here.
                    </p>
                </div>
            ) : (
                <div className="lines-row">
                    {lines.map(l => <LineTile key={l.id} line={l} />)}
                </div>
            )}
        </section>
    );
}

function LineTile({ line }) {
    const roll   = line.rollup ?? {};
    const online = isFresh(roll.last_piece_at);
    const stitching = roll.avg_stitching_ratio != null
        ? (roll.avg_stitching_ratio * 100).toFixed(0) + "%"
        : "—";

    return (
        <Link to={`/lines/${line.id}`} className={`line-tile ${online ? "line-tile--live" : ""}`}>
            <div className="line-tile__head">
                <h3>{line.name}</h3>
                <span className={`status-dot ${online ? "status-dot--online" : "status-dot--offline"}`} aria-hidden="true"></span>
            </div>
            <div className="line-tile__stats">
                <div>
                    <div className="stat__value">{roll.pieces_today ?? 0}</div>
                    <div className="stat__label">Pieces</div>
                </div>
                <div>
                    <div className="stat__value">{fmtMs(roll.avg_cycle_time_ms)}</div>
                    <div className="stat__label">Cycle</div>
                </div>
                <div>
                    <div className="stat__value">{stitching}</div>
                    <div className="stat__label">Stitch %</div>
                </div>
                <div>
                    <div className="stat__value">{line.station_count ?? 0}</div>
                    <div className="stat__label">Stations</div>
                </div>
            </div>
        </Link>
    );
}


function fmtMs(v) {
    if (v == null) return "—";
    if (v < 1000)  return `${Math.round(v)} ms`;
    return `${(v / 1000).toFixed(1)} s`;
}
function isFresh(iso) {
    if (!iso) return false;
    return Date.now() - new Date(iso).getTime() < 60_000;
}
