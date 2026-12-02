import { useEffect, useState } from "react";
import api from "../api";
import { useAuth } from "../utilities/AuthProvider";
import InviteLink from "../components/InviteLink";

const ROLES = ["admin", "supervisor", "viewer"];
const ROLE_HELP = {
    admin:      "Everything, plus devices and team",
    supervisor: "Edit machines, lines and stations",
    viewer:     "Read-only",
};

export default function TeamPage() {
    const { user } = useAuth();
    const [users, setUsers]     = useState([]);
    const [invites, setInvites] = useState([]);
    const [err, setErr]         = useState("");

    const [version, setVersion] = useState(0);
    const load = () => setVersion(v => v + 1);

    useEffect(() => {
        let alive = true;
        Promise.all([api.get("/org/users"), api.get("/org/invites")])
            .then(([u, i]) => {
                if (!alive) return;
                setUsers(u.data.users ?? []);
                setInvites(i.data.invites ?? []);
            })
            .catch(e => alive && setErr(e.response?.data?.msg || e.message));
        return () => { alive = false; };
    }, [version]);

    const patchUser = async (id, body) => {
        setErr("");
        try {
            const res = await api.patch(`/org/users/${id}`, body);
            setUsers(res.data.users ?? []);
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        }
    };

    const revoke = async (id) => {
        setErr("");
        try {
            await api.delete(`/org/invites/${id}`);
            load();
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        }
    };

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">Team</h1>
                    <p className="page-subtitle">{user?.orgName} · invite people and manage their roles</p>
                </div>
            </header>

            {err && <p className="error-msg">{err}</p>}

            <section className="section">
                <h2 className="section-title">Invite someone</h2>
                <InviteForm onCreated={load} />
            </section>

            <section className="section">
                <h2 className="section-title">Members</h2>
                <table className="data-table">
                    <thead>
                        <tr><th>User</th><th>Email</th><th>Role</th><th>Status</th><th></th></tr>
                    </thead>
                    <tbody>
                        {users.map(u => (
                            <tr key={u.id} className={u.active ? "" : "data-table__row--muted"}>
                                <td>{u.username}{u.id === user?.id && <span className="text-faint"> (you)</span>}</td>
                                <td className="text-mono text-sm">{u.email}</td>
                                <td>
                                    <select className="data-table__select" value={u.role}
                                            onChange={e => patchUser(u.id, { role: e.target.value })}>
                                        {ROLES.map(r => <option key={r} value={r}>{r}</option>)}
                                    </select>
                                </td>
                                <td>
                                    <span className={`badge ${u.active ? "badge-success" : ""}`}>
                                        {u.active ? "Active" : "Deactivated"}
                                    </span>
                                </td>
                                <td className="data-table__actions">
                                    {u.id !== user?.id && (
                                        <button type="button" className={`btn btn-sm ${u.active ? "btn-danger" : "btn-secondary"}`}
                                                onClick={() => patchUser(u.id, { active: !u.active })}>
                                            {u.active ? "Deactivate" : "Reactivate"}
                                        </button>
                                    )}
                                </td>
                            </tr>
                        ))}
                    </tbody>
                </table>
            </section>

            <section className="section">
                <h2 className="section-title">Invites</h2>
                {invites.length === 0 ? (
                    <div className="empty-state"><p>No invites yet.</p></div>
                ) : (
                    <table className="data-table">
                        <thead>
                            <tr><th>Email</th><th>Role</th><th>Status</th><th>Expires</th><th></th></tr>
                        </thead>
                        <tbody>
                            {invites.map(i => {
                                const expired = i.status === "pending" && new Date(i.expires_at) < new Date();
                                return (
                                    <tr key={i.id}>
                                        <td className="text-mono text-sm">{i.email}</td>
                                        <td>{i.role}</td>
                                        <td>
                                            <span className={`badge ${i.status === "accepted" ? "badge-success" : i.status === "pending" && !expired ? "badge-info" : ""}`}>
                                                {expired ? "expired" : i.status}
                                            </span>
                                        </td>
                                        <td className="text-sm text-muted">{new Date(i.expires_at).toLocaleString()}</td>
                                        <td className="data-table__actions">
                                            {i.status === "pending" && !expired && (
                                                <button type="button" className="btn btn-ghost btn-sm" onClick={() => revoke(i.id)}>
                                                    Revoke
                                                </button>
                                            )}
                                        </td>
                                    </tr>
                                );
                            })}
                        </tbody>
                    </table>
                )}
            </section>
        </div>
    );
}


function InviteForm({ onCreated }) {
    const [email, setEmail]   = useState("");
    const [role, setRole]     = useState("viewer");
    const [busy, setBusy]     = useState(false);
    const [err, setErr]       = useState("");
    const [issued, setIssued] = useState(null);

    const submit = async (e) => {
        e.preventDefault();
        setErr(""); setIssued(null); setBusy(true);
        try {
            const res = await api.post("/org/invites", { email: email.trim(), role });
            setIssued(res.data);
            setEmail("");
            onCreated();
        } catch (e) {
            setErr(e.response?.data?.msg || e.message);
        } finally {
            setBusy(false);
        }
    };

    return (
        <form onSubmit={submit} className="provisioning-container">
            <div className="flex-row flex-wrap gap-4">
                <div className="form-group" style={{ maxWidth: "320px" }}>
                    <label htmlFor="inviteEmail">Email</label>
                    <input id="inviteEmail" type="email" value={email} required
                           onChange={e => setEmail(e.target.value)} placeholder="name@factory.com" />
                </div>
                <div className="form-group" style={{ maxWidth: "360px" }}>
                    <label htmlFor="inviteRole">Role</label>
                    <select id="inviteRole" value={role} onChange={e => setRole(e.target.value)}>
                        {ROLES.map(r => <option key={r} value={r}>{r} — {ROLE_HELP[r]}</option>)}
                    </select>
                </div>
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Creating…" : "Create invite link"}
            </button>
            {err && <p className="error-msg">{err}</p>}
            <InviteLink invite={issued} />
        </form>
    );
}
