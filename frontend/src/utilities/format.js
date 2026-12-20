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

// 22_320_000 -> "6 h 12 min"; under an hour "37 min"; under a minute "45 s".
export function fmtDuration(ms) {
    if (ms == null) return "—";
    const totalMin = Math.floor(ms / 60000);
    if (totalMin < 1) return `${Math.max(0, Math.round(ms / 1000))} s`;
    const h = Math.floor(totalMin / 60), m = totalMin % 60;
    return h ? `${h} h ${m} min` : `${m} min`;
}

// ISO timestamp -> "08:14" in the browser's time zone.
export function fmtClock(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

// ISO timestamp -> "Fri 19 Dec" in the browser's time zone.
export function fmtDay(iso) {
    if (!iso) return "—";
    return new Date(iso).toLocaleDateString([], { weekday: "short", day: "numeric", month: "short" });
}

// Standard time (ms per piece) as SMV, the "standard minute value" IE staff quote: 30000 -> "0.50".
export function fmtSmv(ms) {
    if (ms == null) return "—";
    return (ms / 60000).toFixed(2);
}

// Seconds with one decimal: 30000 -> "30.0 s".
export function fmtSec(ms) {
    if (ms == null) return "—";
    return `${(ms / 1000).toFixed(1)} s`;
}
