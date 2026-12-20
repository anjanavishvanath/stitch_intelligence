import { useState, useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import api from "../api";
import { SkeletonCards } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";

const REFRESH_MS = 5000;

export default function LinesPage() {
    const editable = canEdit(useAuth().user);
    const [lines, setLines]     = useState([]);
    const [loading, setLoading] = useState(true);
    const [showForm, setShowForm] = useState(false);
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const res = await api.get("/lines");
            setLines(res.data.lines ?? []);
        } catch (e) {
            console.log("lines refresh failed:", e);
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
                    <h1 className="page-title">Production Lines</h1>
                    <p className="page-subtitle">
                        Assemble machines into ordered stations. Live per-station stats and bottleneck detection.
                    </p>
                </div>
                <div className="page-actions">
                    <Link to="/dashboard" className="btn btn-ghost btn-sm">← Dashboard</Link>
                    <Link to="/machines"  className="btn btn-ghost btn-sm">Machines</Link>
                    {editable && (
                        <button
                            type="button"
                            className={showForm ? "btn btn-secondary" : "btn btn-primary"}
                            onClick={() => setShowForm(prev => !prev)}
                        >
                            {showForm ? "Cancel" : "+ New Line"}
                        </button>
                    )}
                </div>
            </header>

            {showForm && (
                <section className="section">
                    <h2 className="section-title">Register a new line</h2>
                    <NewLineForm onCreated={() => { setShowForm(false); refresh(); }} />
                </section>
            )}

            <section className="section">
                <h2 className="section-title">
                    Lines
                    {!loading && (
                        <span className="badge" style={{ marginLeft: "var(--space-3)" }}>
                            {lines.length}
                        </span>
                    )}
                </h2>

                <div className="grid-view">
                    {loading ? (
                        <SkeletonCards />
                    ) : lines.length === 0 ? (
                        <div className="empty-state">
                            <h3 className="empty-state__title">No lines yet</h3>
                            <p>Register a line, then assemble machines into ordered stations.</p>
                        </div>
                    ) : (
                        lines.map(l => <LineCard key={l.id} line={l} />)
                    )}
                </div>
            </section>
        </div>
    );
}


function LineCard({ line }) {
    const roll = line.rollup ?? {};
    const online = isFresh(roll.last_piece_at);

    const ratio = roll.avg_stitching_ratio != null
        ? (roll.avg_stitching_ratio * 100).toFixed(1) + "%"
        : "—";

    return (
        <article className="sensor-card">
            <div className="sensor-card__head">
                <h3>{line.name}</h3>
                <span className={`badge ${online ? "badge-success" : ""}`}>
                    <span className={`status-dot ${online ? "status-dot--online" : "status-dot--offline"}`} aria-hidden="true"></span>
                    {online ? "Producing" : "Idle"}
                </span>
            </div>

            <p className="text-sm" style={{ marginTop: "calc(-1 * var(--space-1))" }}>
                <span className="text-muted">Style: </span>
                {line.style ? <Link to={`/styles/${line.style.id}`} className="text-highlight">{line.style.code}</Link>
                            : <span className="text-faint">none</span>}
            </p>

            {line.description && (
                <p className="text-sm text-muted" style={{ marginTop: "calc(-1 * var(--space-1))" }}>
                    {line.description}
                </p>
            )}

            <div className="stat-grid">
                <Stat label="Stations"      value={line.station_count ?? 0} />
                <Stat label="Pieces today"  value={roll.pieces_today ?? 0} />
                <Stat label="Avg cycle"     value={fmtMs(roll.avg_cycle_time_ms)} />
                <Stat label="Stitch ratio"  value={ratio} />
            </div>

            <div className="card-actions" style={{ marginTop: "var(--space-4)" }}>
                <Link to={`/lines/${line.id}`} className="btn btn-primary btn-sm">
                    Open line
                </Link>
            </div>
        </article>
    );
}


function NewLineForm({ onCreated }) {
    const [name, setName] = useState("");
    const [desc, setDesc] = useState("");
    const [busy, setBusy] = useState(false);
    const [err, setErr]   = useState("");

    const submit = async (e) => {
        e.preventDefault();
        if (!name.trim()) { setErr("Name is required"); return; }
        setErr(""); setBusy(true);
        try {
            await api.post("/lines", { name: name.trim(), description: desc.trim() || null });
            setName(""); setDesc("");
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
                <label>Line name *</label>
                <input value={name} onChange={e => setName(e.target.value)} placeholder="Front Line — Shirts" required />
            </div>
            <div className="form-group" style={{ maxWidth: "480px" }}>
                <label>Description</label>
                <input value={desc} onChange={e => setDesc(e.target.value)} placeholder="Optional" />
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Creating…" : "Create Line"}
            </button>
            {err && <p className="error-msg">{err}</p>}
        </form>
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

function isFresh(iso) {
    if (!iso) return false;
    return Date.now() - new Date(iso).getTime() < 60_000;
}
