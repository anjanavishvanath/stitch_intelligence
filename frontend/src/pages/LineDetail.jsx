import { useState, useEffect, useRef } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import api from "../api";
import { PageSkeleton } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";

const REFRESH_MS = 4000;

export default function LineDetail() {
    const editable = canEdit(useAuth().user);
    const { id }        = useParams();
    const navigate      = useNavigate();
    const [line, setLine]           = useState(null);
    const [machines, setMachines]   = useState([]);   // for the "add station" picker
    const [loading, setLoading]     = useState(true);
    const [err, setErr]             = useState("");
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const [lRes, mRes] = await Promise.all([
                api.get(`/lines/${id}`),
                api.get(`/machines`),
            ]);
            setLine(lRes.data);
            setMachines(mRes.data.machines ?? []);
            setErr("");
        } catch (e) {
            setErr(e.response?.status === 404 ? "Line not found" : (e.message || "Failed to load"));
        } finally {
            setLoading(false);
        }
    };

    useEffect(() => {
        refresh();
        pollRef.current = setInterval(refresh, REFRESH_MS);
        return () => clearInterval(pollRef.current);
        // eslint-disable-next-line react-hooks/exhaustive-deps
    }, [id]);

    const deleteLine = async () => {
        if (!confirm(`Delete line "${line.name}"? Historical pieces are preserved.`)) return;
        try {
            await api.delete(`/lines/${id}`);
            navigate("/lines");
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        }
    };

    if (loading)  return <div className="page"><PageSkeleton rows={false} tiles={3} /></div>;
    if (err)      return <div className="page"><div className="empty-state"><p className="text-error">{err}</p></div></div>;
    if (!line)    return null;

    // Machines not currently on any line — available to add here
    const availableMachines = machines.filter(m => {
        const onThisLine = line.stations.some(s => s.machine.id === m.id);
        // Server enforces UNIQUE(machine_id) so any machine not on THIS line and not
        // referenced elsewhere is available. We keep the check permissive; the API
        // rejects with a helpful message if the machine is on a different line.
        return !onThisLine;
    });

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">{line.name}</h1>
                    <p className="page-subtitle">
                        {line.description || "No description"} · {line.stations.length} station{line.stations.length === 1 ? "" : "s"}
                    </p>
                </div>
                <div className="page-actions">
                    <Link to="/lines" className="btn btn-ghost btn-sm">← Lines</Link>
                    {editable && (
                        <button type="button" className="btn btn-danger btn-sm" onClick={deleteLine}>
                            Delete line
                        </button>
                    )}
                </div>
            </header>

            {editable && (
                <AddStation
                    availableMachines={availableMachines}
                    onAdded={refresh}
                    lineId={line.id}
                />
            )}

            <section className="section">
                <h2 className="section-title">Stations</h2>

                {line.stations.length === 0 ? (
                    <div className="empty-state">
                        <h3 className="empty-state__title">No stations yet</h3>
                        <p>Add machines above to assemble the line.</p>
                    </div>
                ) : (
                    <div className="stations-strip">
                        {line.stations.map((s, i) => (
                            <StationCard
                                key={s.station_id}
                                station={s}
                                lineId={line.id}
                                isFirst={i === 0}
                                isLast={i === line.stations.length - 1}
                                onChanged={refresh}
                                editable={editable}
                            />
                        ))}
                    </div>
                )}

                {line.stations.some(s => s.is_bottleneck) && (
                    <p className="text-sm text-muted" style={{ marginTop: "var(--space-4)" }}>
                        The <span className="text-warning">bottleneck</span> is the station with the
                        longest average cycle time today — usually where line rebalancing helps most.
                    </p>
                )}
            </section>
        </div>
    );
}


/* ============================================================
 * One station card in the left→right strip
 * ============================================================ */
function StationCard({ station, lineId, isFirst, isLast, onChanged, editable }) {
    const roll   = station.rollup ?? {};
    const online = isFresh(roll.last_piece_at);

    const move = async (direction) => {
        try {
            await api.patch(`/lines/${lineId}/stations/${station.station_id}/reorder`, { direction });
            onChanged();
        } catch (e) {
            console.log("reorder failed:", e);
        }
    };

    const remove = async () => {
        if (!confirm(`Remove ${station.machine.name} from this line?`)) return;
        try {
            await api.delete(`/lines/${lineId}/stations/${station.station_id}`);
            onChanged();
        } catch (e) {
            console.log("remove failed:", e);
        }
    };

    return (
        <article className={`station-card ${station.is_bottleneck ? "station-card--bottleneck" : ""}`}>
            <div className="station-card__index">#{station.station_index}</div>

            <div className="sensor-card__head" style={{ marginTop: "var(--space-2)" }}>
                <h3 style={{ fontSize: "var(--fs-lg)" }}>{station.machine.name}</h3>
                {station.is_bottleneck && (
                    <span className="badge badge-warning">BOTTLENECK</span>
                )}
            </div>

            <p className="text-sm text-muted" style={{ marginTop: "calc(-1 * var(--space-1))" }}>
                {station.machine.model || "—"}
                <span className="text-faint"> · </span>
                <span className={`status-dot ${online ? "status-dot--online" : "status-dot--offline"}`}
                      style={{ marginRight: "4px" }} aria-hidden="true"></span>
                {online ? "producing" : "idle"}
            </p>

            <div className="stat-grid">
                <Stat label="Pieces today"  value={roll.pieces_today ?? 0} />
                <Stat label="Avg cycle"     value={fmtMs(roll.avg_cycle_time_ms)} />
                <Stat label="Stitch ratio"  value={fmtPct(roll.avg_stitching_ratio)} />
                <Stat label="Avg idle"      value={fmtMs(roll.avg_idle_before_ms)} />
            </div>

            {editable && <div className="card-actions" style={{ marginTop: "var(--space-3)" }}>
                <button className="btn btn-ghost btn-sm" onClick={() => move("up")}   disabled={isFirst}>↑</button>
                <button className="btn btn-ghost btn-sm" onClick={() => move("down")} disabled={isLast}>↓</button>
                <button className="btn btn-danger btn-sm" style={{ marginLeft: "auto" }} onClick={remove}>
                    Remove
                </button>
            </div>}
        </article>
    );
}


/* ============================================================
 * "Add station" picker
 * ============================================================ */
function AddStation({ availableMachines, onAdded, lineId }) {
    const [machineId, setMachineId] = useState("");
    const [busy, setBusy]           = useState(false);
    const [msg, setMsg]             = useState("");

    const submit = async (e) => {
        e.preventDefault();
        if (!machineId) return;
        setBusy(true); setMsg("");
        try {
            await api.post(`/lines/${lineId}/stations`, { machine_id: Number(machineId) });
            setMachineId("");
            onAdded();
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    return (
        <section className="section">
            <form onSubmit={submit} className="provisioning-container" style={{
                display: "flex", flexDirection: "row", alignItems: "flex-end",
                gap: "var(--space-4)", flexWrap: "wrap",
            }}>
                <div className="form-group" style={{ maxWidth: "360px", marginBottom: 0, flex: "1 1 240px" }}>
                    <label>Add a machine as the next station</label>
                    <select
                        value={machineId}
                        onChange={e => setMachineId(e.target.value)}
                        disabled={busy || availableMachines.length === 0}
                        style={{
                            width: "100%",
                            padding: "var(--space-3) var(--space-4)",
                            background: "var(--bg-input)",
                            border: "1px solid var(--border-color)",
                            borderRadius: "var(--radius-sm)",
                            color: "var(--text-primary)",
                            fontSize: "var(--fs-base)",
                        }}
                    >
                        <option value="">
                            {availableMachines.length === 0
                                ? "— No unassigned machines —"
                                : "— Select a machine —"}
                        </option>
                        {availableMachines.map(m => (
                            <option key={m.id} value={m.id}>
                                {m.name}{m.model ? ` (${m.model})` : ""}
                            </option>
                        ))}
                    </select>
                </div>
                <button type="submit" className="btn btn-primary" disabled={busy || !machineId}>
                    {busy ? "Adding…" : "+ Add Station"}
                </button>
                {msg && (
                    <p className={msg.startsWith("Error") ? "error-msg" : "success-msg"} style={{ flex: "1 1 100%", margin: 0 }}>
                        {msg}
                    </p>
                )}
            </form>
        </section>
    );
}


function Stat({ label, value }) {
    return (
        <div className="stat">
            <div className="stat__value">{value}</div>
            <div className="stat__label">{label}</div>
        </div>
    );
}

function fmtMs(v) {
    if (v == null) return "—";
    if (v < 1000)  return `${Math.round(v)} ms`;
    return `${(v / 1000).toFixed(1)} s`;
}

function fmtPct(v) {
    if (v == null) return "—";
    return `${(v * 100).toFixed(1)}%`;
}

function isFresh(iso) {
    if (!iso) return false;
    return Date.now() - new Date(iso).getTime() < 60_000;
}
