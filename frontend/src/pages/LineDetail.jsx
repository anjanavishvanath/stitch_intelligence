import { useState, useEffect, useRef } from "react";
import { Link, useParams, useNavigate } from "react-router-dom";
import api from "../api";
import { PageSkeleton } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";
import { fmtSec, fmtClock, fmtDay } from "../utilities/format";

const REFRESH_MS = 4000;

export default function LineDetail() {
    const editable = canEdit(useAuth().user);
    const { id }        = useParams();
    const navigate      = useNavigate();
    const [line, setLine]           = useState(null);
    const [machines, setMachines]   = useState([]);   // for the "add station" picker
    const [styles, setStyles]       = useState([]);   // for the changeover picker (Phase 4.1)
    const [operations, setOperations] = useState([]); // bulletin of the style running now
    const [loading, setLoading]     = useState(true);
    const [err, setErr]             = useState("");
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const [lRes, mRes, sRes] = await Promise.all([
                api.get(`/lines/${id}`),
                api.get(`/machines`),
                api.get(`/styles`),
            ]);
            setLine(lRes.data);
            setMachines(mRes.data.machines ?? []);
            setStyles(sRes.data ?? []);
            setErr("");
        } catch (e) {
            setErr(e.response?.status === 404 ? "Line not found" : (e.message || "Failed to load"));
        } finally {
            setLoading(false);
        }
    };

    // Operations of the running style, for each station's dropdown. Reloaded on changeover.
    const runStyleId = line?.style_run?.style?.id ?? null;
    useEffect(() => {
        if (!runStyleId) { setOperations([]); return; }
        api.get(`/styles/${runStyleId}`)
           .then(res => setOperations(res.data.operations ?? []))
           .catch(e => console.log("style load failed:", e));
    }, [runStyleId]);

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

            <StyleBar line={line} styles={styles} editable={editable} onChanged={refresh} />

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
                                styleId={runStyleId}
                                operations={operations}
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
function StationCard({ station, lineId, isFirst, isLast, onChanged, editable, styleId, operations }) {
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

            {styleId && (
                <StationOperation station={station} lineId={lineId} styleId={styleId}
                                  operations={operations} editable={editable} onChanged={onChanged} />
            )}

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
 * Standard times (Phase 4.1): which style the line runs, which operation a station does
 * ============================================================ */
function StyleBar({ line, styles, editable, onChanged }) {
    const run = line.style_run;
    const [styleId, setStyleId] = useState("");
    const [backdate, setBackdate] = useState("");   // datetime-local, browser time zone
    const [busy, setBusy] = useState(false);
    const [msg, setMsg] = useState("");
    const choices = styles.filter(s => s.active && s.id !== run?.style?.id);

    const change = async (e) => {
        e.preventDefault();
        if (!styleId) return;
        setBusy(true); setMsg("");
        try {
            const body = { style_id: Number(styleId) };
            if (backdate) body.started_at = new Date(backdate).toISOString();
            const res = await api.post(`/lines/${line.id}/style`, body);
            const n = res.data?.restamped_pieces ?? 0;
            setMsg(n ? `Style changed. ${n} piece${n === 1 ? "" : "s"} since then now use the new standards.` : "Style changed.");
            setStyleId(""); setBackdate("");
            onChanged();
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    const stop = async () => {
        if (!confirm(`Stop running ${run.style.code} on ${line.name}? New pieces will have no standard.`)) return;
        try { await api.delete(`/lines/${line.id}/style`); onChanged(); }
        catch (e) { setMsg(`Error: ${e.response?.data?.msg || e.message}`); }
    };

    return (
        <section className="section style-bar">
            <div className="style-bar__current">
                <span className="text-muted">Running style: </span>
                {run ? (
                    <>
                        <Link to={`/styles/${run.style.id}`} className="text-highlight">{run.style.code}</Link>
                        {run.style.name && <span className="text-muted"> {run.style.name}</span>}
                        <span className="text-faint"> · since {fmtDay(run.started_at)} {fmtClock(run.started_at)}</span>
                        {editable && <button className="btn btn-ghost btn-sm style-bar__stop" onClick={stop}>Stop</button>}
                    </>
                ) : (
                    <span className="text-faint">none, so pieces on this line have no standard yet</span>
                )}
            </div>
            {editable && (
                <form onSubmit={change} className="style-bar__form">
                    <div className="form-group style-bar__field">
                        <label>{run ? "Change to" : "Start running"}</label>
                        <select value={styleId} onChange={e => setStyleId(e.target.value)} disabled={busy}>
                            <option value="">{choices.length ? "— Select a style —" : "— No other active styles —"}</option>
                            {choices.map(s => <option key={s.id} value={s.id}>{s.code}{s.name ? ` (${s.name})` : ""}</option>)}
                        </select>
                    </div>
                    <div className="form-group style-bar__field">
                        <label>Since (optional, up to 24 h back)</label>
                        <input type="datetime-local" value={backdate} onChange={e => setBackdate(e.target.value)} disabled={busy} />
                    </div>
                    <button type="submit" className="btn btn-primary btn-sm" disabled={busy || !styleId}>
                        {busy ? "Changing…" : "Change style"}
                    </button>
                </form>
            )}
            {msg && <p className={msg.startsWith("Error") ? "error-msg" : "success-msg"}>{msg}</p>}
        </section>
    );
}

function StationOperation({ station, lineId, styleId, operations, editable, onChanged }) {
    const op = station.operation;
    const perf = station.rollup?.performance_pct;

    const pick = async (value) => {
        try {
            await api.put(`/lines/${lineId}/stations/${station.station_id}/operation`,
                          { style_id: styleId, operation_id: value ? Number(value) : null });
            onChanged();
        } catch (e) {
            alert(e.response?.data?.msg || e.message);
        }
    };

    return (
        <div className="station-op">
            {editable ? (
                <select className="station-op__select" value={op?.id ?? ""} onChange={e => pick(e.target.value)}>
                    <option value="">— No operation —</option>
                    {operations.map(o => <option key={o.id} value={o.id}>{o.seq}. {o.name}</option>)}
                </select>
            ) : (
                <div className="station-op__name">{op ? `${op.seq}. ${op.name}` : <span className="text-faint">No operation</span>}</div>
            )}
            {op && (
                <div className="station-op__std text-sm">
                    <span className="text-muted">Standard </span>{fmtSec(op.standard_time_ms)}
                    {perf != null && (
                        <span className={`station-op__perf ${perf >= 100 ? "text-success" : perf >= 80 ? "text-warning" : "text-error"}`}>
                            {" "}· {perf.toFixed(0)}% of standard
                        </span>
                    )}
                </div>
            )}
        </div>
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
