import { useState } from "react";

/**
 * Shows a freshly issued invite link once, with a copy button.
 * The raw token is never retrievable again (the server stores only its hash).
 */
export default function InviteLink({ invite }) {
    const [copied, setCopied] = useState(false);
    if (!invite?.invite_path) return null;
    const url = `${window.location.origin}${invite.invite_path}`;

    const copy = async () => {
        try {
            await navigator.clipboard.writeText(url);
            setCopied(true);
            setTimeout(() => setCopied(false), 2000);
        } catch {
            setCopied(false);
        }
    };

    return (
        <div className="invite-link">
            <p className="text-sm">
                Send this link to <strong>{invite.email}</strong> ({invite.role}).
                It works once and expires {new Date(invite.expires_at).toLocaleString()}.
                It won't be shown again.
            </p>
            <div className="invite-link__row">
                <code className="invite-link__url">{url}</code>
                <button type="button" className="btn btn-secondary btn-sm" onClick={copy}>
                    {copied ? "Copied" : "Copy link"}
                </button>
            </div>
        </div>
    );
}
