import { useState, useEffect } from "react";
import { Link, useNavigate } from "react-router-dom";
import api from "../api";
import { PageSkeleton } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";
import { fmtSmv } from "../utilities/format";

// Phase 4.1: garment styles and their operation bulletins (standard time per operation).
export default function StylesPage() {
    const editable = canEdit(useAuth().user);
    const navigate = useNavigate();
    const [styles,  setStyles]  = useState(null);
    const [err,     setErr]     = useState("");
    const [showNew, setShowNew] = useState(false);

    const refresh = async () => {
        try {
            const res = await api.get("/styles");
            setStyles(res.data);
            setErr("");
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        }
    };
    useEffect(() => { refresh(); }, []);

    if (styles == null && !err) return <div className="page"><PageSkeleton rows={false} /></div>;
    const active = (styles ?? []).filter(s => s.active).length;

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">Styles</h1>
                    <p className="page-subtitle">
                        Garment styles and their operation bulletin. A line runs one style; each
                        station does one operation, and every piece is compared with that standard.
                    </p>
                </div>
                {editable && (
                    <div className="page-actions">
                        <button className="btn btn-primary" onClick={() => setShowNew(v => !v)}>
                            {showNew ? "Cancel" : "+ New style"}
                        </button>
                    </div>
                )}
            </header>

            {showNew && <NewStyleForm onCreated={(st) => navigate(`/styles/${st.id}`)} />}
            {err && <p className="error-msg">{err}</p>}

            <section className="section">
                <h2 className="section-title">
                    Styles <span className="badge" style={{ marginLeft: "var(--space-3)" }}>{active} active</span>
                </h2>
                {(styles ?? []).length === 0 ? (
                    <div className="empty-state">
                        <h3 className="empty-state__title">No styles yet</h3>
                        <p>Create a style, paste its operation bulletin, then pick it on a line.</p>
                    </div>
                ) : (
                    <table className="data-table style-table">
                        <thead>
                            <tr><th>Code</th><th>Name</th><th>Operations</th><th>Total SMV</th><th>Running on</th><th>Status</th></tr>
                        </thead>
                        <tbody>
                            {styles.map(s => (
                                <tr key={s.id}>
                                    <td><Link to={`/styles/${s.id}`} className="text-highlight">{s.code}</Link></td>
                                    <td>{s.name ?? <span className="text-faint">—</span>}</td>
                                    <td>{s.operation_count}</td>
                                    <td className="text-mono">{s.operation_count ? fmtSmv(s.total_standard_ms) : "—"}</td>
                                    <td>{s.running_on.length
                                        ? s.running_on.map(l => <Link key={l.id} to={`/lines/${l.id}`} className="style-table__line">{l.name}</Link>)
                                        : <span className="text-faint">—</span>}</td>
                                    <td>{s.active ? <span className="badge badge-success">Active</span> : <span className="badge">Deactivated</span>}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                )}
            </section>
        </div>
    );
}

function NewStyleForm({ onCreated }) {
    const [code, setCode] = useState("");
    const [name, setName] = useState("");
    const [busy, setBusy] = useState(false);
    const [err,  setErr]  = useState("");

    const submit = async (e) => {
        e.preventDefault();
        if (!code.trim()) { setErr("Code is required"); return; }
        setBusy(true); setErr("");
        try {
            const res = await api.post("/styles", { code: code.trim(), name: name.trim() || null });
            onCreated(res.data);
        } catch (e) {
            setErr(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    return (
        <form onSubmit={submit} className="provisioning-container operator-form">
            <div className="form-group operator-form__field">
                <label>Style code *</label>
                <input value={code} onChange={e => setCode(e.target.value)} placeholder="PO-4471" required autoFocus />
            </div>
            <div className="form-group operator-form__field">
                <label>Name</label>
                <input value={name} onChange={e => setName(e.target.value)} placeholder="Polo shirt, short sleeve" />
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Creating…" : "Create style"}
            </button>
            {err && <p className="error-msg">{err}</p>}
        </form>
    );
}
