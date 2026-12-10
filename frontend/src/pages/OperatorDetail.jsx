import { useState, useEffect, useRef } from "react";
import { Link, useParams } from "react-router-dom";
import api from "../api";
import { fmtMs, fmtBadge, fmtAgo } from "../utilities/format";
import HourlyBarChart from "../components/charts/HourlyBarChart";
import { PageSkeleton } from "../components/Skeleton";

const REFRESH_MS = 10000;

export default function OperatorDetail() {
    const { id } = useParams();
    const [op,      setOp]      = useState(null);
    const [missing, setMissing] = useState(false);
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const res = await api.get(`/operators/${id}`);
            setOp(res.data);
        } catch (e) {
            if (e.response?.status === 404) setMissing(true);
            console.log("operator refresh failed:", e);
        }
    };

    useEffect(() => {
        refresh();
        pollRef.current = setInterval(refresh, REFRESH_MS);
        return () => clearInterval(pollRef.current);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [id]);

    if (missing) {
        return (
            <div className="page">
                <div className="empty-state">
                    <h3 className="empty-state__title">Operator not found</h3>
                    <p><Link to="/operators" className="text-highlight">Back to operators</Link></p>
                </div>
            </div>
        );
    }
    if (!op) return <div className="page"><PageSkeleton rows={false} /></div>;

    const t = op.today ?? {};
    const stitching = t.stitching_ratio_pct;

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">{op.name}</h1>
                    <p className="page-subtitle">
                        {op.employee_code ? `${op.employee_code} · ` : ""}
                        {op.badge_uid ? <span className="badge-chip">{fmtBadge(op.badge_uid)}</span> : "no badge"}
                        {!op.active && <span className="badge" style={{ marginLeft: "var(--space-2)" }}>Deactivated</span>}
                        <span className="text-faint"> · last piece {fmtAgo(t.last_piece_at)}</span>
                    </p>
                </div>
                <div className="page-actions">
                    <Link to="/operators" className="btn btn-ghost btn-sm">← Operators</Link>
                </div>
            </header>

            <section className="summary-strip">
                <Kpi label="Pieces today" value={t.pieces_today ?? 0} sub="completed + abandoned" accent="info" />
                <Kpi label="Pieces / hour"
                     value={t.pieces_per_hour != null ? t.pieces_per_hour.toFixed(1) : "—"}
                     sub="first to last piece today" accent="muted" />
                <Kpi label="Avg cycle" value={fmtMs(t.avg_cycle_time_ms)} sub="per piece" accent="muted" />
                <Kpi label="Stitching ratio"
                     value={stitching != null ? `${stitching.toFixed(1)}%` : "—"}
                     sub={`${t.adjustments_today ?? 0} adjustments today`}
                     accent={stitching == null ? "muted" : stitching > 50 ? "success" : stitching > 25 ? "warning" : "error"} />
            </section>

            <section className="section">
                <h2 className="section-title">Machines today</h2>
                {(t.machines ?? []).length === 0 ? (
                    <div className="empty-state"><p>No pieces on a paired machine today.</p></div>
                ) : (
                    <table className="data-table operator-table">
                        <thead>
                            <tr><th>Machine</th><th>Pieces</th><th>Avg cycle</th><th>Others on this machine</th><th>Difference</th></tr>
                        </thead>
                        <tbody>
                            {t.machines.map(m => {
                                const diff = (m.avg_cycle_time_ms != null && m.others_avg_cycle_time_ms)
                                    ? (m.avg_cycle_time_ms / m.others_avg_cycle_time_ms - 1) * 100 : null;
                                return (
                                    <tr key={m.machine_id}>
                                        <td>{m.machine_name}</td>
                                        <td>{m.pieces}</td>
                                        <td>{fmtMs(m.avg_cycle_time_ms)}</td>
                                        <td className="text-muted">{fmtMs(m.others_avg_cycle_time_ms)}</td>
                                        <td className={diff == null ? "text-faint" : diff <= 0 ? "text-success" : "text-warning"}>
                                            {diff == null ? "—" : `${diff > 0 ? "+" : ""}${diff.toFixed(0)}% cycle time`}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                )}
                <p className="text-xs text-faint mt-2">
                    Compared with everyone else's pieces on the same machine today. Standard-time
                    efficiency (% of target) comes with Phase 4.
                </p>
            </section>

            <HourlyBarChart hourly={t.hourly ?? []} />
        </div>
    );
}

function Kpi({ label, value, sub, accent }) {
    return (
        <div className={`summary-stat summary-stat--${accent}`}>
            <div className="summary-stat__label">{label}</div>
            <div className="summary-stat__value">{value}</div>
            <div className="summary-stat__sub">{sub}</div>
        </div>
    );
}
