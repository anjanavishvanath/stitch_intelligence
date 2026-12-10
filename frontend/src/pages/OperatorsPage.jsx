import { useState, useEffect, useRef } from "react";
import { Link } from "react-router-dom";
import api from "../api";
import { SkeletonRows } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";
import { fmtMs, fmtPct, fmtBadge, fmtAgo, normalizeBadge } from "../utilities/format";

const REFRESH_MS = 10000;
const BACKFILL_DAYS = 7;

export default function OperatorsPage() {
    const editable = canEdit(useAuth().user);
    const [operators, setOperators] = useState([]);
    const [unknown,   setUnknown]   = useState([]);
    const [loading,   setLoading]   = useState(true);
    const [form,      setForm]      = useState(null);   // null | {} (new) | operator (edit) | {badge_uid} (register)
    const [err,       setErr]       = useState("");
    const pollRef = useRef(null);

    const refresh = async () => {
        try {
            const reqs = [api.get("/operators")];
            if (editable) reqs.push(api.get(`/operators/unknown-badges?days=${BACKFILL_DAYS}`));
            const [oRes, uRes] = await Promise.all(reqs);
            setOperators(oRes.data ?? []);
            setUnknown(uRes?.data ?? []);
        } catch (e) {
            console.log("operators refresh failed:", e);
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

    const setActive = async (op, active) => {
        if (!active && !confirm(`Deactivate ${op.name}? Their badge stops logging pieces to them and can be reissued.`)) return;
        setErr("");
        try {
            await api.patch(`/operators/${op.id}`, { active });
            refresh();
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        }
    };

    const active = operators.filter(o => o.active).length;

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">Operators</h1>
                    <p className="page-subtitle">
                        People on the line, identified by the NFC badge they tap on a machine.
                    </p>
                </div>
                <div className="page-actions">
                    {editable && (
                        <button type="button"
                                className={form ? "btn btn-secondary" : "btn btn-primary"}
                                onClick={() => setForm(form ? null : {})}>
                            {form ? "Cancel" : "+ New Operator"}
                        </button>
                    )}
                </div>
            </header>

            {err && <p className="error-msg">{err}</p>}

            {form && (
                <section className="section">
                    <h2 className="section-title">
                        {form.id ? `Edit ${form.name}` : form.badge_uid ? "Register badge" : "New operator"}
                    </h2>
                    <OperatorForm key={form.id ?? form.badge_uid ?? "new"} initial={form}
                                  onSaved={() => { setForm(null); refresh(); }} />
                </section>
            )}

            {editable && unknown.length > 0 && (
                <section className="section unknown-badges">
                    <h2 className="section-title">
                        Unknown badges
                        <span className="badge badge-warning" style={{ marginLeft: "var(--space-3)" }}>{unknown.length}</span>
                    </h2>
                    <p className="text-sm text-muted mb-4">
                        Badges tapped in the last {BACKFILL_DAYS} days that no active operator holds.
                        Their pieces are kept and can be attributed when you register the badge.
                    </p>
                    <table className="data-table">
                        <thead>
                            <tr><th>Badge</th><th>Pieces</th><th>Last machine</th><th>Last seen</th><th></th></tr>
                        </thead>
                        <tbody>
                            {unknown.map(u => (
                                <tr key={u.badge_uid}>
                                    <td><span className="badge-chip">{fmtBadge(u.badge_uid)}</span></td>
                                    <td>{u.piece_count}</td>
                                    <td>{u.last_machine_name || <span className="text-faint">—</span>}</td>
                                    <td className="text-sm text-muted">{fmtAgo(u.last_seen_at)}</td>
                                    <td className="data-table__actions">
                                        <button type="button" className="btn btn-primary btn-sm"
                                                onClick={() => setForm({ badge_uid: u.badge_uid, unknownPieces: u.piece_count })}>
                                            Register
                                        </button>
                                    </td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                </section>
            )}

            <section className="section">
                <h2 className="section-title">
                    Roster
                    {!loading && <span className="badge" style={{ marginLeft: "var(--space-3)" }}>{active} active</span>}
                </h2>
                {loading ? (
                    <SkeletonRows />
                ) : operators.length === 0 ? (
                    <div className="empty-state">
                        <h3 className="empty-state__title">No operators yet</h3>
                        <p>Add an operator with their badge UID, or have them tap a badge on a machine and register it from the Unknown badges list.</p>
                    </div>
                ) : (
                    <table className="data-table operator-table">
                        <thead>
                            <tr>
                                <th>Name</th><th>Code</th><th>Badge</th>
                                <th>Pieces today</th><th>Avg cycle</th><th>Stitching</th>
                                <th>Last machine</th><th>Status</th>{editable && <th></th>}
                            </tr>
                        </thead>
                        <tbody>
                            {operators.map(o => (
                                <tr key={o.id} className={o.active ? "" : "data-table__row--muted"}>
                                    <td><Link to={`/operators/${o.id}`} className="text-highlight">{o.name}</Link></td>
                                    <td className="text-sm text-muted">{o.employee_code || "—"}</td>
                                    <td>{o.badge_uid ? <span className="badge-chip">{fmtBadge(o.badge_uid)}</span>
                                                      : <span className="text-faint">no badge</span>}</td>
                                    <td>{o.pieces_today}</td>
                                    <td>{fmtMs(o.avg_cycle_time_ms)}</td>
                                    <td>{fmtPct(o.avg_stitching_ratio)}</td>
                                    <td className="text-sm">
                                        {o.last_machine ? <>{o.last_machine.name} <span className="text-faint">· {fmtAgo(o.last_seen_at)}</span></>
                                                        : <span className="text-faint">—</span>}
                                    </td>
                                    <td>
                                        <span className={`badge ${o.active ? "badge-success" : ""}`}>
                                            {o.active ? "Active" : "Deactivated"}
                                        </span>
                                    </td>
                                    {editable && (
                                        <td className="data-table__actions">
                                            <button type="button" className="btn btn-ghost btn-sm" onClick={() => setForm(o)}>Edit</button>
                                            <button type="button"
                                                    className={`btn btn-sm ${o.active ? "btn-danger" : "btn-secondary"}`}
                                                    onClick={() => setActive(o, !o.active)}>
                                                {o.active ? "Deactivate" : "Reactivate"}
                                            </button>
                                        </td>
                                    )}
                                </tr>
                            ))}
                        </tbody>
                    </table>
                )}
                <p className="text-xs text-faint mt-2">
                    Attribution is badge-based: a badge UID can be copied, so treat these numbers as
                    production analytics, not proof of who sewed a piece.
                </p>
            </section>
        </div>
    );
}


/* ============================================================
 * Create / edit / register-badge form
 * ============================================================ */
function OperatorForm({ initial, onSaved }) {
    const isEdit = !!initial.id;
    const [name,     setName]     = useState(initial.name ?? "");
    const [code,     setCode]     = useState(initial.employee_code ?? "");
    const [badge,    setBadge]    = useState(initial.badge_uid ?? "");
    const [backfill, setBackfill] = useState(true);
    const [busy,     setBusy]     = useState(false);
    const [err,      setErr]      = useState("");

    const badgeChanged = (normalizeBadge(badge) ?? "") !== (initial.badge_uid ?? "");

    const submit = async (e) => {
        e.preventDefault();
        if (!name.trim()) { setErr("Name is required"); return; }
        const uid = badge.trim() ? normalizeBadge(badge) : null;
        if (badge.trim() && !uid) { setErr("Badge UID must be 4-10 bytes of hex, e.g. 04A1B2C3"); return; }
        setErr(""); setBusy(true);
        const body = {
            name: name.trim(),
            employee_code: code.trim() || null,
            badge_uid: uid,
            backfill_days: uid && badgeChanged && backfill ? BACKFILL_DAYS : 0,
        };
        try {
            const res = isEdit ? await api.patch(`/operators/${initial.id}`, body)
                               : await api.post("/operators", body);
            const n = res.data?.backfilled_pieces ?? 0;
            if (n > 0) alert(`${n} earlier piece${n === 1 ? "" : "s"} from this badge attributed to ${body.name}.`);
            onSaved();
        } catch (e) {
            setErr(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    return (
        <form onSubmit={submit} className="provisioning-container operator-form">
            <div className="form-group operator-form__field">
                <label>Name *</label>
                <input value={name} onChange={e => setName(e.target.value)} placeholder="Nimali Perera" required autoFocus />
            </div>
            <div className="form-group operator-form__field">
                <label>Employee code</label>
                <input value={code} onChange={e => setCode(e.target.value)} placeholder="Optional, e.g. EMP-0142" />
            </div>
            <div className="form-group operator-form__field">
                <label>Badge UID</label>
                <input className="text-mono" value={badge} onChange={e => setBadge(e.target.value)}
                       placeholder="04A1B2C3 (shown on the machine LCD when tapped)" />
            </div>
            {normalizeBadge(badge) && badgeChanged && (
                <label className="operator-form__check text-sm">
                    <input type="checkbox" checked={backfill} onChange={e => setBackfill(e.target.checked)} />
                    Also attribute unassigned pieces from this badge in the last {BACKFILL_DAYS} days
                    {initial.unknownPieces ? ` (${initial.unknownPieces})` : ""}
                </label>
            )}
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Saving…" : isEdit ? "Save" : "Create operator"}
            </button>
            {err && <p className="error-msg">{err}</p>}
        </form>
    );
}
