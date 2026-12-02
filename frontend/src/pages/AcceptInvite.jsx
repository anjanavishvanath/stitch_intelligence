import { useEffect, useState } from "react";
import { Link, useNavigate, useSearchParams } from "react-router-dom";
import api from "../api";

/**
 * /accept-invite?token=…  — the only way to create an account.
 * The org and role come from the invite on the server; this page just shows them.
 */
export default function AcceptInvite() {
    const [params] = useSearchParams();
    const token = params.get("token") || "";
    const nav = useNavigate();

    const [invite, setInvite]     = useState(null);   // {email, role, org_name}
    const [checking, setChecking] = useState(true);
    const [username, setUsername] = useState("");
    const [password, setPassword] = useState("");
    const [confirm, setConfirm]   = useState("");
    const [err, setErr]           = useState("");
    const [busy, setBusy]         = useState(false);

    useEffect(() => {
        if (!token) {
            setErr("This page needs an invite link from your organization admin.");
            setChecking(false);
            return;
        }
        api.get("/auth/invite", { params: { token } })
            .then(res => setInvite(res.data))
            .catch(e => setErr(e.response?.data?.msg || "This invite link is not valid."))
            .finally(() => setChecking(false));
    }, [token]);

    async function onSubmit(e) {
        e.preventDefault();
        setErr("");
        const user = username.trim();
        if (!/^[a-zA-Z0-9_.-]{3,30}$/.test(user)) {
            setErr("Username must be 3-30 characters: letters, numbers, _ . -");
            return;
        }
        if (password.length < 8) {
            setErr("Password must be at least 8 characters.");
            return;
        }
        if (password !== confirm) {
            setErr("Passwords do not match.");
            return;
        }
        setBusy(true);
        try {
            await api.post("/auth/accept-invite", {
                token, email: invite.email, username: user, password,
            });
            nav("/login", { replace: true });
        } catch (e) {
            setErr(e.response?.data?.msg || e.message || "Could not create account");
        } finally {
            setBusy(false);
        }
    }

    return (
        <div className="form-container">
            <div className="buffer-pane">
                <img src="" alt="background" />
            </div>
            <form onSubmit={onSubmit}>
                <div className="form-topic">
                    <h2>Join {invite?.org_name ?? "your organization"}</h2>
                    {invite && (
                        <h3>
                            You were invited as <strong>{invite.role}</strong> with{" "}
                            <span className="text-mono">{invite.email}</span>
                        </h3>
                    )}
                </div>

                {checking && <p className="text-muted">Checking invite…</p>}

                {invite && (
                    <>
                        <div className="form-group">
                            <label htmlFor="usernameInput">Username</label>
                            <input id="usernameInput" type="text" placeholder="e.g., john_doe"
                                   value={username} onChange={e => setUsername(e.target.value)} required />
                        </div>
                        <div className="form-group">
                            <label htmlFor="passInput">Password</label>
                            <input id="passInput" type="password" placeholder="At least 8 characters"
                                   value={password} onChange={e => setPassword(e.target.value)} required />
                        </div>
                        <div className="form-group">
                            <label htmlFor="confirmInput">Repeat password</label>
                            <input id="confirmInput" type="password"
                                   value={confirm} onChange={e => setConfirm(e.target.value)} required />
                        </div>
                    </>
                )}

                {err && <div className="error-msg">{err}</div>}
                {invite && (
                    <button type="submit" className="btn submit" disabled={busy}>
                        {busy ? "Creating account…" : "Create account"}
                    </button>
                )}
                <h3>Already have an account? <Link to="/login">Log in</Link></h3>
            </form>
        </div>
    );
}
