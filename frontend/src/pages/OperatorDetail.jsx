import { useState, useEffect, useRef } from "react";
import { Link, useParams } from "react-router-dom";
import api from "../api";
import { fmtMs, fmtBadge, fmtAgo, fmtDuration, fmtClock, fmtDay } from "../utilities/format";
import HourlyBarChart from "../components/charts/HourlyBarChart";
import { PageSkeleton } from "../components/Skeleton";

const REFRESH_MS = 10000;
const SESSION_DAYS = 7;

// Why a session ended (operator_sessions.end_reason).
const END_REASON = {
    button:   "LOG OUT button",
    idle:     "Idle 30 min",
    replaced: "Another badge",
    reboot:   "Node restarted",
    other:    "Other",
};

export default function OperatorDetail() {
    const { id } = useParams();
    const [op,       setOp]       = useState(null);
    const [sessions, setSessions] = useState([]);
    const [missing,  setMissing]  = useState(false);
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const [res, sess] = await Promise.all([
                api.get(`/operators/${id}`),
                api.get(`/operators/${id}/sessions`, { params: { days: SESSION_DAYS } }),
            ]);
            setOp(res.data);
            setSessions(sess.data);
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
    // Prefer pieces per logged-in hour (Phase 4.0 sessions); fall back to first-to-last piece.
    const perAttended = t.pieces_per_attended_hour;
    const perHour = perAttended ?? t.pieces_per_hour;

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
                <Kpi label="Efficiency today"
                     value={t.efficiency_pct != null ? `${t.efficiency_pct.toFixed(0)}%` : "—"}
                     sub={t.efficiency_pct != null
                          ? `${fmtDuration(t.earned_ms)} standard earned`
                            + (t.pieces_without_standard ? ` · ${t.pieces_without_standard} pieces without a standard` : "")
                          : t.pieces_today && t.pieces_without_standard === t.pieces_today
                            ? "no piece had a standard today" : "needs logged-in time + standards"}
                     accent={t.efficiency_pct == null ? "muted" : t.efficiency_pct >= 85 ? "success" : t.efficiency_pct >= 60 ? "warning" : "error"} />
                <Kpi label="Logged in today"
                     value={fmtDuration(t.attended_ms)}
                     sub={t.attended_ms == null ? "no badge sessions today"
                          : `${t.sessions_today} session${t.sessions_today === 1 ? "" : "s"}`}
                     accent={t.attended_ms == null ? "muted" : "info"} />
                <Kpi label="Pieces / hour"
                     value={perHour != null ? perHour.toFixed(1) : "—"}
                     sub={perAttended != null ? "per logged-in hour" : "first to last piece today"}
                     accent="muted" />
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
                    Compared with everyone else's pieces on the same machine today. Efficiency
                    (above) uses the standard of each piece's operation; set styles on the Lines page.
                </p>
            </section>

            <HourlyBarChart hourly={t.hourly ?? []} />

            <SessionList sessions={sessions} />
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

// Badge logins of the last SESSION_DAYS days, newest first.
function SessionList({ sessions }) {
    return (
        <section className="section">
            <h2 className="section-title">Logins, last {SESSION_DAYS} days</h2>
            {sessions.length === 0 ? (
                <div className="empty-state">
                    <p>No badge logins recorded. Machines need node firmware with session events.</p>
                </div>
            ) : (
                <table className="data-table operator-table session-table">
                    <thead>
                        <tr><th>Day</th><th>Machine</th><th>In</th><th>Out</th><th>Logged in</th><th>Pieces</th><th>Ended by</th></tr>
                    </thead>
                    <tbody>
                        {sessions.map(s => (
                            <tr key={s.id} className={s.open ? "session-table__row--open" : undefined}>
                                <td>{fmtDay(s.started_at)}</td>
                                <td>{s.machine?.name ?? <span className="text-faint">unpaired</span>}</td>
                                <td>{fmtClock(s.started_at)}</td>
                                <td>{s.open ? <span className="badge badge-success">Logged in</span> : fmtClock(s.ended_at)}</td>
                                <td>{fmtDuration(s.duration_ms)}</td>
                                <td>{s.pieces}</td>
                                <td className="text-muted">{s.open ? "—" : (END_REASON[s.end_reason] ?? s.end_reason)}</td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            )}
            <p className="text-xs text-faint mt-2">
                An idle auto-logout ends the session at the last stitch, so the 30 min wait is not
                counted. A session still open on a node that stopped reporting counts until its last piece.
            </p>
        </section>
    );
}
