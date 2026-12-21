import { useState, useEffect } from "react";
import { Link, useParams } from "react-router-dom";
import api from "../api";
import { PageSkeleton } from "../components/Skeleton";
import { useAuth } from "../utilities/AuthProvider";
import { canEdit } from "../utilities/roles";
import { fmtSmv } from "../utilities/format";

const MAX_SECONDS = 3600;
let rowKey = 0;
const toRow = (op) => ({ key: ++rowKey, id: op.id ?? null, name: op.name,
                         seconds: op.standard_time_ms != null ? String(op.standard_time_ms / 1000) : "" });

// One style: details + operation bulletin editor (rows, or pasted from a spreadsheet).
export default function StyleDetail() {
    const editable = canEdit(useAuth().user);
    const { id } = useParams();
    const [style,   setStyle]   = useState(null);
    const [rows,    setRows]    = useState([]);
    const [dirty,   setDirty]   = useState(false);
    const [missing, setMissing] = useState(false);
    const [msg,     setMsg]     = useState("");
    const [busy,    setBusy]    = useState(false);

    const load = async () => {
        try {
            const res = await api.get(`/styles/${id}`);
            setStyle(res.data);
            setRows(res.data.operations.map(toRow));
            setDirty(false);
        } catch (e) {
            if (e.response?.status === 404) setMissing(true);
            else setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        }
    };
    useEffect(() => { load(); /* eslint-disable-next-line react-hooks/exhaustive-deps */ }, [id]);

    if (missing) {
        return (
            <div className="page"><div className="empty-state">
                <h3 className="empty-state__title">Style not found</h3>
                <p><Link to="/styles" className="text-highlight">Back to styles</Link></p>
            </div></div>
        );
    }
    if (!style) return <div className="page"><PageSkeleton rows={false} /></div>;

    const edit = (key, field, value) => {
        setRows(rs => rs.map(r => r.key === key ? { ...r, [field]: value } : r));
        setDirty(true);
    };
    const move = (i, d) => {
        setRows(rs => {
            const next = [...rs];
            [next[i], next[i + d]] = [next[i + d], next[i]];
            return next;
        });
        setDirty(true);
    };
    const remove = (key) => { setRows(rs => rs.filter(r => r.key !== key)); setDirty(true); };
    const add = () => { setRows(rs => [...rs, toRow({ name: "", standard_time_ms: null })]); setDirty(true); };

    // Pasted rows replace the editor rows; a pasted name matching an existing operation keeps
    // that operation's id, so stations mapped to it stay mapped.
    const applyPaste = (parsed) => {
        const byName = new Map(style.operations.map(o => [o.name.trim().toLowerCase(), o.id]));
        const used = new Set();
        setRows(parsed.map(p => {
            const existing = byName.get(p.name.toLowerCase());
            const keepId = existing != null && !used.has(existing) ? existing : null;
            if (keepId != null) used.add(keepId);
            return { key: ++rowKey, id: keepId, name: p.name, seconds: String(p.seconds) };
        }));
        setDirty(true);
    };

    const save = async () => {
        const ops = [];
        for (const [i, r] of rows.entries()) {
            const sec = Number(r.seconds);
            if (!r.name.trim()) { setMsg(`Error: operation ${i + 1} needs a name`); return; }
            if (!(sec > 0 && sec <= MAX_SECONDS)) { setMsg(`Error: operation ${i + 1}: seconds must be 0-${MAX_SECONDS}`); return; }
            ops.push({ id: r.id, name: r.name.trim(), standard_time_ms: Math.round(sec * 1000) });
        }
        setBusy(true); setMsg("");
        try {
            await api.put(`/styles/${id}/operations`, { operations: ops });
            await load();
            setMsg("Saved. Changed standards apply to pieces from now on.");
        } catch (e) {
            setMsg(`Error: ${e.response?.data?.msg || e.message}`);
        } finally {
            setBusy(false);
        }
    };

    const totalMs = rows.reduce((t, r) => t + (Number(r.seconds) > 0 ? Number(r.seconds) * 1000 : 0), 0);

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">{style.code}</h1>
                    <p className="page-subtitle">
                        {style.name || "No name"}
                        {!style.active && <span className="badge" style={{ marginLeft: "var(--space-2)" }}>Deactivated</span>}
                        <span className="text-faint"> · {rows.length} operations · total SMV {fmtSmv(totalMs)}</span>
                    </p>
                </div>
                <div className="page-actions">
                    <Link to="/styles" className="btn btn-ghost btn-sm">← Styles</Link>
                </div>
            </header>

            {editable && <StyleDetailsForm style={style} onSaved={load} />}

            <section className="section">
                <h2 className="section-title">Operation bulletin</h2>
                {rows.length === 0 && !editable && (
                    <div className="empty-state"><p>No operations yet.</p></div>
                )}
                {(rows.length > 0 || editable) && (
                    <table className="data-table bulletin-table">
                        <thead>
                            <tr><th>#</th><th>Operation</th><th>Seconds / piece</th><th>SMV</th>{editable && <th></th>}</tr>
                        </thead>
                        <tbody>
                            {rows.map((r, i) => (
                                <tr key={r.key}>
                                    <td className="text-muted">{i + 1}</td>
                                    <td>{editable
                                        ? <input className="bulletin-table__input" value={r.name}
                                                 onChange={e => edit(r.key, "name", e.target.value)} placeholder="Attach collar" />
                                        : r.name}</td>
                                    <td>{editable
                                        ? <input className="bulletin-table__input bulletin-table__input--num" type="number"
                                                 min="0.1" step="0.1" value={r.seconds}
                                                 onChange={e => edit(r.key, "seconds", e.target.value)} />
                                        : `${Number(r.seconds).toFixed(1)} s`}</td>
                                    <td className="text-mono">{Number(r.seconds) > 0 ? fmtSmv(Number(r.seconds) * 1000) : "—"}</td>
                                    {editable && <td className="data-table__actions">
                                        <button className="btn btn-ghost btn-sm" onClick={() => move(i, -1)} disabled={i === 0}>↑</button>
                                        <button className="btn btn-ghost btn-sm" onClick={() => move(i, 1)} disabled={i === rows.length - 1}>↓</button>
                                        <button className="btn btn-danger btn-sm" onClick={() => remove(r.key)}>Remove</button>
                                    </td>}
                                </tr>
                            ))}
                        </tbody>
                    </table>
                )}
                {editable && (
                    <div className="card-actions" style={{ marginTop: "var(--space-3)" }}>
                        <button className="btn btn-ghost btn-sm" onClick={add}>+ Add operation</button>
                        <button className="btn btn-primary btn-sm" onClick={save} disabled={busy || !dirty}>
                            {busy ? "Saving…" : "Save bulletin"}
                        </button>
                        {dirty && <span className="text-sm text-warning">Unsaved changes</span>}
                    </div>
                )}
                {msg && <p className={msg.startsWith("Error") ? "error-msg" : "success-msg"}>{msg}</p>}
                <p className="text-xs text-faint mt-2">
                    Pieces keep the standard they were sewn under, so re-timing an operation never
                    changes past efficiency. Removing an operation that pieces already used hides it
                    instead of deleting it.
                </p>
            </section>

            {editable && <PasteBulletin onApply={applyPaste} />}
        </div>
    );
}

function StyleDetailsForm({ style, onSaved }) {
    const [code, setCode] = useState(style.code);
    const [name, setName] = useState(style.name ?? "");
    const [err,  setErr]  = useState("");

    const patch = async (body) => {
        setErr("");
        try { await api.patch(`/styles/${style.id}`, body); onSaved(); }
        catch (e) { setErr(`Error: ${e.response?.data?.msg || e.message}`); }
    };

    return (
        <section className="section">
            <form className="provisioning-container style-form"
                  onSubmit={e => { e.preventDefault(); patch({ code: code.trim(), name: name.trim() || null }); }}>
                <div className="form-group style-form__field">
                    <label>Style code</label>
                    <input value={code} onChange={e => setCode(e.target.value)} required />
                </div>
                <div className="form-group style-form__field">
                    <label>Name</label>
                    <input value={name} onChange={e => setName(e.target.value)} />
                </div>
                <button type="submit" className="btn btn-ghost btn-sm">Save details</button>
                <button type="button" className={`btn btn-sm ${style.active ? "btn-danger" : "btn-primary"}`}
                        onClick={() => patch({ active: !style.active })}>
                    {style.active ? "Deactivate" : "Reactivate"}
                </button>
                {err && <p className="error-msg" style={{ flex: "1 1 100%" }}>{err}</p>}
            </form>
        </section>
    );
}

/* Paste two columns (operation, time) from Excel / Google Sheets. A leading sequence-number
 * column and a header row are ignored. Time is seconds per piece, or SMV minutes. */
function parseBulletin(textIn, unit) {
    const out = [];
    for (const line of textIn.split(/\r?\n/)) {
        if (!line.trim()) continue;
        let cells = line.split("\t");
        if (cells.length === 1) cells = line.split(/[;,](?=[^;,]*$)/);   // "Hem, 15" or "Hem;15"
        cells = cells.map(c => c.trim()).filter(Boolean);
        if (cells.length < 2) continue;
        const value = Number(cells[cells.length - 1].replace(",", "."));
        const name = [...cells.slice(0, -1)].reverse().find(c => !/^\d+([.,]\d+)?$/.test(c));
        if (!name || !(value > 0)) continue;                             // header or junk row
        const seconds = unit === "smv" ? value * 60 : value;
        if (seconds > MAX_SECONDS) continue;
        out.push({ name: name.slice(0, 100), seconds: Math.round(seconds * 10) / 10 });
    }
    return out;
}

function PasteBulletin({ onApply }) {
    const [textIn, setTextIn] = useState("");
    const [unit,   setUnit]   = useState("sec");
    const parsed = parseBulletin(textIn, unit);

    return (
        <section className="section">
            <h2 className="section-title">Paste from a spreadsheet</h2>
            <div className="provisioning-container paste-bulletin">
                <div className="form-group">
                    <label>Copy the operation and time columns from Excel and paste them here</label>
                    <textarea rows={6} value={textIn} onChange={e => setTextIn(e.target.value)}
                              className="text-mono" placeholder={"Attach collar\t30\nTopstitch collar\t22.5\nHem\t15"} />
                </div>
                <div className="paste-bulletin__controls">
                    <label className="operator-form__check text-sm">
                        <input type="radio" name="unit" checked={unit === "sec"} onChange={() => setUnit("sec")} /> seconds per piece
                    </label>
                    <label className="operator-form__check text-sm">
                        <input type="radio" name="unit" checked={unit === "smv"} onChange={() => setUnit("smv")} /> SMV (minutes)
                    </label>
                    <button className="btn btn-primary btn-sm" disabled={parsed.length === 0}
                            onClick={() => { onApply(parsed); setTextIn(""); }}>
                        Use these {parsed.length || ""} rows
                    </button>
                </div>
                <p className="text-xs text-faint">
                    This replaces the rows in the editor above (matching names keep their station
                    mappings). Check them, then press Save bulletin.
                </p>
            </div>
        </section>
    );
}
