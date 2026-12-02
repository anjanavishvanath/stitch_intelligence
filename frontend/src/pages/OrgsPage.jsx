import { useEffect, useState } from "react";
import api from "../api";
import InviteLink from "../components/InviteLink";

/** Platform admin only: create organizations and hand out the first admin invite. */
export default function OrgsPage() {
    const [orgs, setOrgs] = useState([]);
    const [err, setErr]   = useState("");

    const [version, setVersion] = useState(0);
    const load = () => setVersion(v => v + 1);

    useEffect(() => {
        let alive = true;
        api.get("/admin/orgs")
            .then(res => alive && setOrgs(res.data.organizations ?? []))
            .catch(e => alive && setErr(e.response?.data?.msg || e.message));
        return () => { alive = false; };
    }, [version]);

    return (
        <div className="page">
            <header className="page-header">
                <div>
                    <h1 className="page-title">Organizations</h1>
                    <p className="page-subtitle">Create a customer organization and invite its first admin.</p>
                </div>
            </header>

            {err && <p className="error-msg">{err}</p>}

            <section className="section">
                <h2 className="section-title">New organization</h2>
                <NewOrgForm onCreated={load} />
            </section>

            <section className="section">
                <h2 className="section-title">All organizations</h2>
                {orgs.length === 0 ? (
                    <div className="empty-state"><p>No organizations yet.</p></div>
                ) : (
                    <table className="data-table">
                        <thead>
                            <tr><th>Name</th><th>Slug</th><th>Timezone</th><th>Users</th><th>Devices</th><th>Pending invites</th><th>Created</th></tr>
                        </thead>
                        <tbody>
                            {orgs.map(o => (
                                <tr key={o.id}>
                                    <td>{o.name}</td>
                                    <td className="text-mono text-sm">{o.slug}</td>
                                    <td className="text-sm">{o.timezone}</td>
                                    <td>{o.user_count}</td>
                                    <td>{o.device_count}</td>
                                    <td>{o.pending_invites}</td>
                                    <td className="text-sm text-muted">{new Date(o.created_at).toLocaleDateString()}</td>
                                </tr>
                            ))}
                        </tbody>
                    </table>
                )}
            </section>
        </div>
    );
}


function NewOrgForm({ onCreated }) {
    const [name, setName]       = useState("");
    const [timezone, setTz]     = useState("Asia/Colombo");
    const [adminEmail, setMail] = useState("");
    const [busy, setBusy]       = useState(false);
    const [err, setErr]         = useState("");
    const [issued, setIssued]   = useState(null);

    const submit = async (e) => {
        e.preventDefault();
        setErr(""); setIssued(null); setBusy(true);
        try {
            const res = await api.post("/admin/orgs", {
                name: name.trim(), timezone: timezone.trim(), admin_email: adminEmail.trim(),
            });
            setIssued(res.data.invite);
            setName(""); setMail("");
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
                    <label htmlFor="orgName">Organization name</label>
                    <input id="orgName" value={name} required onChange={e => setName(e.target.value)}
                           placeholder="Acme Garments (Pvt) Ltd" />
                </div>
                <div className="form-group" style={{ maxWidth: "220px" }}>
                    <label htmlFor="orgTz">Timezone (IANA)</label>
                    <input id="orgTz" value={timezone} required onChange={e => setTz(e.target.value)} />
                </div>
                <div className="form-group" style={{ maxWidth: "320px" }}>
                    <label htmlFor="orgAdmin">First admin's email</label>
                    <input id="orgAdmin" type="email" value={adminEmail} required
                           onChange={e => setMail(e.target.value)} placeholder="manager@factory.com" />
                </div>
            </div>
            <button type="submit" className="btn btn-primary" disabled={busy}>
                {busy ? "Creating…" : "Create organization"}
            </button>
            {err && <p className="error-msg">{err}</p>}
            <InviteLink invite={issued} />
        </form>
    );
}
