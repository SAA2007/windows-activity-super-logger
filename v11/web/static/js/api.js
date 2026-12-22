// Shared helpers, local-timezone dates (fixes v10 UTC midnight bug), and Auth/Step-Up fetch wrapper

export function localDateStr(d = new Date()) {
    const y = d.getFullYear();
    const m = String(d.getMonth() + 1).padStart(2, '0');
    const day = String(d.getDate()).padStart(2, '0');
    return `${y}-${m}-${day}`;
}

export function escapeHtml(val) {
    if (val === null || val === undefined) return '';
    return String(val)
        .replace(/&/g, '&amp;')
        .replace(/</g, '&lt;')
        .replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;')
        .replace(/'/g, '&#39;');
}

export function formatDuration(sec) {
    const s = Math.max(0, Math.round(Number(sec) || 0));
    if (s < 60) return `${s}s`;
    const m = Math.floor(s / 60);
    if (m < 60) return `${m}m ${s % 60}s`;
    const h = Math.floor(m / 60);
    return `${h}h ${m % 60}m`;
}

export function formatBytes(bytes) {
    const b = Number(bytes) || 0;
    if (b < 1024) return `${b} B`;
    if (b < 1024 * 1024) return `${(b / 1024).toFixed(1)} KB`;
    if (b < 1024 ** 3) return `${(b / (1024 * 1024)).toFixed(2)} MB`;
    return `${(b / (1024 ** 3)).toFixed(2)} GB`;
}

export function appColor(procName) {
    const palette = ['#00ff66', '#38bdf8', '#f59e0b', '#a855f7', '#ec4899', '#14b8a6', '#eab308', '#f97316', '#6366f1'];
    const s = String(procName || 'unknown');
    let h = 0;
    for (let i = 0; i < s.length; i++) h = s.charCodeAt(i) + ((h << 5) - h);
    return palette[Math.abs(h) % palette.length];
}

export function nodeUrl(nodeId, subPath) {
    const clean = subPath.startsWith('/') ? subPath : `/${subPath}`;
    return `/api/v11/nodes/${encodeURIComponent(nodeId || 'local')}${clean}`;
}

let authHandler = null;
let stepUpHandler = null;

export function registerAuthHandlers({ onLoginRequired, onStepUpRequired }) {
    authHandler = onLoginRequired;
    stepUpHandler = onStepUpRequired;
}

export async function apiFetch(url, options = {}, allowRetry = true) {
    const res = await fetch(url, { credentials: 'same-origin', ...options });
    if (res.status === 401 && authHandler) {
        const ok = await authHandler();
        if (ok && allowRetry) return apiFetch(url, options, false);
        throw new Error('Authentication required');
    }
    if (res.status === 403 && stepUpHandler) {
        const ok = await stepUpHandler();
        if (ok && allowRetry) return apiFetch(url, options, false);
        throw new Error('Step-up elevation required');
    }
    return res;
}
