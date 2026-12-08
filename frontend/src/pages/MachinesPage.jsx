import { useState, useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import api from "../api";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";

const REFRESH_MS = 5000;

export default function MachinesPage() {
    const editable = canEdit(useAuth().user);
    const [machines, setMachines]         = useState([]);
    const [devices, setDevices]           = useState([]);   // for the pair picker
    const [loading, setLoading]           = useState(true);
    const [showForm, setShowForm]         = useState(false);
    const [expandedId, setExpandedId]     = useState(null); // which machine's action panel is open
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const [mRes, dRes] = await Promise.all([
                api.get("/machines"),
                api.get("/devices/by_user"),
            ]);
            setMachines(mRes.data.machines ?? []);
            setDevices(dRes.data.devices ?? []);
        } catch (e) {
            console.log("machines refresh failed:", e);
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
                    <h1 className="page-title">Machines</h1>
                    <p className="page-subtitle">
                        Physical sewing machines. Pair a device to start capturing pieces from one.
                    </p>
                </div>
                <div className="page-actions">
                    <Link to="/dashboard" className="btn btn-ghost btn-sm">← Dashboard</Link>
                    <Link to="/lines"     className="btn btn-ghost btn-sm">Lines</Link>
                    <Link to="/sensor_registry" className="btn btn-ghost btn-sm">Sensors</Link>
                    {editable && (
                        <button
                            type="button"
                            className={showForm ? "btn btn-secondary" : "btn btn-primary"}
                            onClick={() => setShowForm(prev => !prev)}
                        >
                            {showForm ? "Cancel" : "+ New Machine"}
                        </button>
                    )}
                </div>
            </header>

            {showForm && (
                <section className="section">
                    <h2 className="section-title">Register a new machine</h2>
                    <NewMachineForm
                        onCreated={() => { setShowForm(false); refresh(); }}
                    />
                </section>
            )}

            <section className="section">
                <h2 className="section-title">
                    Fleet
                    {!loading && (
                        <span className="badge" style={{ marginLeft: "var(--space-3)" }}>
                            {machines.length}
                        </span>
                    )}
                </h2>

                <div className="grid-view">
                    {loading ? (
                        <div className="empty-state"><p>Loading…</p></div>
                    ) : machines.length === 0 ? (
                        <div className="empty-state">
                            <h3 className="empty-state__title">No machines yet</h3>
                            <p>Register a machine, then pair one of your provisioned devices to it.</p>
                        </div>
                    ) : (
                        machines.map(m => (
                            <MachineCard
                                key={m.id}
                                machine={m}
                                allDevices={devices}
                                expanded={expandedId === m.id}
                                onToggleExpand={() =>
                                    setExpandedId(prev => prev === m.id ? null : m.id)}
                                onChanged={refresh}
                            />
                        ))
                    )}
                </div>
            </section>
        </div>
    );
}


/* ============================================================
 * Per-machine card
 * ============================================================ */
function MachineCard({ machine, allDevices, expanded, onToggleExpand, onChanged }) {
    const { user } = useAuth();
    const roll   = machine.rollup ?? {};
    const latest = machine.latest_piece;
    const online = isFresh(roll.last_piece_at);

    return (
        <article className="sensor-card">
            <div className="sensor-card__head">
                <h3>{machine.name}</h3>
                <span className={`badge ${online ? "badge-success" : ""}`}>
                    <span className={`status-dot ${online ? "status-dot--online" : "status-dot--offline"}`} aria-hidden="true"></span>
                    {online ? "Live" : "Idle"}
                </span>
            </div>

            <p className="text-sm text-muted" style={{ marginTop: "calc(-1 * var(--space-1))" }}>
                {machine.model || <span className="text-faint">no model set</span>}
                {machine.serial_number ? ` · ${machine.serial_number}` : ""}
            </p>

            {/* Pairing status */}
            <div style={{
                marginTop: "var(--space-3)",
                padding: "var(--space-2) var(--space-3)",
                background: "var(--bg-dark)",
                borderRadius: "var(--radius-sm)",
                border: "1px solid var(--border-color)",
                fontSize: "var(--fs-sm)",
            }}>
                {machine.device ? (
                    <>
                        <span className="text-muted">Paired: </span>
                        <span className="text-mono">{machine.device.device_mac}</span>
                    </>
                ) : (
                    <span className="text-faint">No device paired</span>
                )}
            </div>

            <p className="text-sm" style={{ marginTop: "var(--space-2)" }}>
                <span className="text-muted">Operator: </span>
                {machine.current_operator
                    ? <Link to={`/operators/${machine.current_operator.id}`} className="text-highlight">{machine.current_operator.name}</Link>
                    : <span className="text-faint">none in the last 30 min</span>}
            </p>

            {/* Today's rollup */}
            <div className="stat-grid">
                <Stat label="Pieces today"    value={roll.pieces_today ?? 0} />
                <Stat label="Avg cycle"       value={fmtMs(roll.avg_cycle_time_ms)} />
                <Stat label="Stitching ratio" value={fmtPct(roll.avg_stitching_ratio)} />
                <Stat label="Micro-stops"     value={roll.total_adjustments_today ?? 0} />
            </div>

            {latest && (
                <p className="text-xs text-faint" style={{ marginTop: "var(--space-3)" }}>
                    Last piece: {fmtMs(latest.total_cycle_time_ms)} · {latest.adjustment_count} adj · {latest.status}
                </p>
            )}

            {/* Action row */}
            {canEdit(user) && (
                <div className="card-actions" style={{ marginTop: "var(--space-4)" }}>
                    <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={onToggleExpand}
                    >
                        {expanded ? "Close" : "Manage"}
                    </button>
                </div>
            )}

            {expanded && (
                <ManagePanel
                    machine={machine}
                    allDevices={allDevices}
                    onChanged={onChanged}
                />
            )}
        </article>
    );
}


/* ============================================================
 * Pair / unpair / delete panel
 * ============================================================ */
function ManagePanel({ machine, allDevices, onChanged }) {
    // Unpaired devices (in the same org) + this machine's currently paired device
    const availableDevices = allDevices.filter(
        d => d.machine == null || (machine.device && d.id === machine.device.id)
    );
    const [selectedDeviceId, setSelectedDeviceId] = useState(machine.device?.id ?? "");
    const [busy, setBusy] = useState(false);
    const [msg,  setMsg]  = useState("");

    const doPair = async () => {
        if (!selectedDeviceId) { setMsg("Pick a device first"); return; }
        setBusy(true); setMsg("");
        try {
            await api.post(`/machines/${machine.id}/pair`, { device_id: Number(selectedDeviceId) });
            setMsg("Paired.");
            onChanged();
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    const doUnpair = async () => {
        setBusy(true); setMsg("");
        try {
            await api.post(`/machines/${machine.id}/unpair`);
            setMsg("Unpaired.");
            setSelectedDeviceId("");
            onChanged();
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    const doDelete = async () => {
        if (!confirm(`Delete machine "${machine.name}"? Historical piece rows are preserved.`)) return;
        setBusy(true); setMsg("");
        try {
            await api.delete(`/machines/${machine.id}`);
            onChanged();
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
            setBusy(false);
        }
    };

    return (
        <div style={{
            marginTop: "var(--space-4)",
            padding: "var(--space-4)",
            background: "var(--bg-dark)",
            borderRadius: "var(--radius-sm)",
            border: "1px solid var(--border-color)",
            display: "flex",
            flexDirection: "column",
            gap: "var(--space-3)",
        }}>
            <div>
                <label className="text-xs text-muted text-uppercase" style={{ display: "block", marginBottom: "var(--space-2)" }}>
                    Device pairing
                </label>
                <select
                    value={selectedDeviceId}
                    onChange={(e) => setSelectedDeviceId(e.target.value)}
                    disabled={busy}
                    style={{
                        width: "100%",
                        padding: "var(--space-2) var(--space-3)",
                        background: "var(--bg-input)",
                        border: "1px solid var(--border-color)",
                        borderRadius: "var(--radius-sm)",
                        color: "var(--text-primary)",
                        fontFamily: "var(--font-mono)",
                        fontSize: "var(--fs-sm)",
                    }}
                >
                    <option value="">— Select an unpaired device —</option>
                    {availableDevices.map(d => (
                        <option key={d.id} value={d.id}>
                            {d.enrollment_id}
                            {d.machine ? " (currently paired)" : " (available)"}
                        </option>
                    ))}
                </select>
            </div>

            <div className="flex-row gap-2 flex-wrap">
                <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    disabled={busy || !selectedDeviceId || (machine.device && machine.device.id === Number(selectedDeviceId))}
                    onClick={doPair}
                >
                    Pair
                </button>
                {machine.device && (
                    <button
                        type="button"
                        className="btn btn-ghost btn-sm"
                        disabled={busy}
                        onClick={doUnpair}
                    >
                        Unpair
                    </button>
                )}
                <button
                    type="button"
                    className="btn btn-danger btn-sm"
                    style={{ marginLeft: "auto" }}
                    disabled={busy}
                    onClick={doDelete}
                >
                    Delete machine
                </button>
            </div>

            {msg && (
                <p className={msg.startsWith("Error") ? "error-msg" : "success-msg"}>{msg}</p>
            )}
        </div>
    );
}


/* ============================================================
 * New-machine form
 * ============================================================ */
function NewMachineForm({ onCreated }) {
    const [name,   setName]   = useState("");
    const [model,  setModel]  = useState("");
    const [serial, setSerial] = useState("");
    const [desc,   setDesc]   = useState("");
    const [busy,   setBusy]   = useState(false);
    const [err,    setErr]    = useState("");

    const submit = async (e) => {
        e.preventDefault();
        if (!name.trim()) { setErr("Name is required"); return; }
        setErr(""); setBusy(true);
        try {
            await api.post("/machines", {
                name: name.trim(),
                model: model.trim() || null,
                serial_number: serial.trim() || null,
                description: desc.trim() || null,
            });
            setName(""); setModel(""); setSerial(""); setDesc("");
            onCreated();
        } catch (e) {
            setErr(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    return (
        <form onSubmit={submit} className="provisioning-container">
            <div className="form-group" style={{ maxWidth: "480px" }}>
                <label>Machine name *</label>
                <input value={name} onChange={e => setName(e.target.value)} placeholder="Station 3 — Overlock" required />
            </div>
            <div className="form-group" style={{ maxWidth: "480px" }}>
                <label>Model</label>
                <input value={model} onChange={e => setModel(e.target.value)} placeholder="Juki DDL-8700" />
            </div>
            <div className="form-group" style={{ maxWidth: "480px" }}>
                <label>Serial number</label>
                <input value={serial} onChange={e => setSerial(e.target.value)} placeholder="Optional factory serial" />
            </div>
            <div className="form-group" style={{ maxWidth: "480px" }}>
                <label>Description</label>
                <input value={desc} onChange={e => setDesc(e.target.value)} placeholder="Optional notes" />
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Creating…" : "Create Machine"}
            </button>
            {err && <p className="error-msg">{err}</p>}
        </form>
    );
}


/* ============================================================
 * Small helpers
 * ============================================================ */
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
    return Date.now() - new Date(iso).getTime() < 30_000;
}
