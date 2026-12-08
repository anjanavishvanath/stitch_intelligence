// Small display formatters shared by the operator pages.

export function fmtMs(v) {
    if (v == null) return "—";
    if (v < 1000) return `${Math.round(v)} ms`;
    return `${(v / 1000).toFixed(1)} s`;
}

export function fmtPct(ratio) {
    if (ratio == null) return "—";
    return `${(ratio * 100).toFixed(1)}%`;
}

// "04A1B2C3" -> "04A1 B2C3" for reading; the API always uses the plain form.
export function fmtBadge(uid) {
    if (!uid) return "—";
    return uid.match(/.{1,4}/g).join(" ");
}

export function fmtAgo(iso) {
    if (!iso) return "never";
    const s = Math.max(0, (Date.now() - new Date(iso).getTime()) / 1000);
    if (s < 60) return "just now";
    if (s < 3600) return `${Math.floor(s / 60)} min ago`;
    if (s < 86400) return `${Math.floor(s / 3600)} h ago`;
    return new Date(iso).toLocaleDateString();
}

// Same rule as backend/utilities/badge_uid.py: 4-10 bytes of hex, separators ignored.
export function normalizeBadge(raw) {
    const uid = (raw || "").replace(/[\s:-]/g, "").toUpperCase();
    return /^(?:[0-9A-F]{2}){4,10}$/.test(uid) ? uid : null;
}
