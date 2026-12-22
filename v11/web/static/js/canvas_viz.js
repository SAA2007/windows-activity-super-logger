// High-performance DPR-scaled Canvas visualizations:
// Dual-track DVR heatbar, smooth DVR mouse trail overlay, 6-row ANSI keyboard heatmap & 2D mouse heatmap.

import { appColor, escapeHtml } from './api.js';

export function renderDualTrackHeatbar(canvas, frames, buckets, activeIdx, onSelectIdx) {
    if (!canvas) return;
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.getBoundingClientRect();
    const w = Math.max(200, Math.floor(rect.width || canvas.parentElement.clientWidth || 600));
    const h = 58;
    canvas.width = w * dpr;
    canvas.height = h * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.fillStyle = '#020403';
    ctx.fillRect(0, 0, w, h);

    if (!frames || frames.length === 0) return;
    const tMin = frames[0].timestamp;
    const tMax = Math.max(tMin + 1, frames[frames.length - 1].end_ts || frames[frames.length - 1].timestamp + 1);
    const span = tMax - tMin;

    // Top track (0..38px): app-colored time blocks
    frames.forEach((f, i) => {
        const x0 = ((f.timestamp - tMin) / span) * w;
        const x1 = (((f.end_ts || f.timestamp + 2) - tMin) / span) * w;
        ctx.fillStyle = appColor(f.process_name);
        ctx.globalAlpha = i === activeIdx ? 1.0 : 0.62;
        ctx.fillRect(x0, 2, Math.max(2, x1 - x0), 34);
    });
    ctx.globalAlpha = 1.0;

    // Bottom track (40..56px): activity bucket sparkline
    if (buckets && buckets.length > 0) {
        const maxAct = Math.max(1, ...buckets.map(b => (b.key_count || 0) + (b.click_count || 0) * 3));
        ctx.fillStyle = '#38bdf8';
        buckets.forEach(b => {
            const bx = ((b.bucket_ts - tMin) / span) * w;
            const val = (b.key_count || 0) + (b.click_count || 0) * 3;
            const bh = Math.max(1, (val / maxAct) * 15);
            if (bx >= 0 && bx <= w) ctx.fillRect(bx, h - bh - 1, Math.max(2, w / 90), bh);
        });
    }

    // Active playhead
    const af = frames[Math.max(0, Math.min(frames.length - 1, activeIdx))];
    if (af) {
        const px = ((af.timestamp - tMin) / span) * w;
        ctx.strokeStyle = '#ffffff';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.moveTo(px, 0);
        ctx.lineTo(px, h);
        ctx.stroke();
    }

    const pickAtClientX = (clientX) => {
        const r = canvas.getBoundingClientRect();
        const ratio = Math.max(0, Math.min(1, (clientX - r.left) / Math.max(1, r.width)));
        const targetTs = tMin + ratio * span;
        let best = 0;
        let bestD = Infinity;
        for (let i = 0; i < frames.length; i++) {
            const d = Math.abs(frames[i].timestamp - targetTs);
            if (d < bestD) { bestD = d; best = i; }
        }
        onSelectIdx(best);
    };

    let dragging = false;
    canvas.onpointerdown = (e) => { dragging = true; canvas.setPointerCapture(e.pointerId); pickAtClientX(e.clientX); };
    canvas.onpointermove = (e) => { if (dragging) pickAtClientX(e.clientX); };
    canvas.onpointerup = () => { dragging = false; };
    canvas.onpointercancel = () => { dragging = false; };
}

export function renderDvrMouseOverlay(canvas, imgEl, overlayData, enabled) {
    if (!canvas || !imgEl) return;
    const ctx = canvas.getContext('2d');
    const r = imgEl.getBoundingClientRect();
    canvas.width = Math.max(1, Math.floor(r.width));
    canvas.height = Math.max(1, Math.floor(r.height));
    canvas.style.left = `${imgEl.offsetLeft}px`;
    canvas.style.top = `${imgEl.offsetTop}px`;
    canvas.style.width = `${r.width}px`;
    canvas.style.height = `${r.height}px`;
    ctx.clearRect(0, 0, canvas.width, canvas.height);
    if (!enabled || !overlayData) return;

    const trail = overlayData.mouse_trail || [];
    if (trail.length > 1) {
        ctx.lineWidth = 2.5;
        for (let i = 1; i < trail.length; i++) {
            const alpha = 0.2 + 0.75 * (i / trail.length);
            ctx.strokeStyle = `rgba(0, 255, 102, ${alpha.toFixed(2)})`;
            ctx.beginPath();
            ctx.moveTo(trail[i - 1][1] * canvas.width, trail[i - 1][2] * canvas.height);
            ctx.lineTo(trail[i][1] * canvas.width, trail[i][2] * canvas.height);
            ctx.stroke();
        }
    }

    (overlayData.clicks || []).forEach(c => {
        ctx.strokeStyle = c.button === 'right' ? '#ffb000' : '#ff4545';
        ctx.lineWidth = 2;
        ctx.beginPath();
        ctx.arc(c.x_norm * canvas.width, c.y_norm * canvas.height, 9, 0, Math.PI * 2);
        ctx.stroke();
    });
}

export function renderKeyboardHeatmap(container, keyCounts) {
    if (!container) return;
    const rows = [
        ['Esc', 'F1', 'F2', 'F3', 'F4', 'F5', 'F6', 'F7', 'F8', 'F9', 'F10', 'F11', 'F12'],
        ['`', '1', '2', '3', '4', '5', '6', '7', '8', '9', '0', '-', '=', 'Backspace'],
        ['Tab', 'Q', 'W', 'E', 'R', 'T', 'Y', 'U', 'I', 'O', 'P', '[', ']', '\\'],
        ['CapsLock', 'A', 'S', 'D', 'F', 'G', 'H', 'J', 'K', 'L', ';', "'", 'Enter'],
        ['Shift', 'Z', 'X', 'C', 'V', 'B', 'N', 'M', ',', '.', '/', 'Del'],
        ['Ctrl', 'Win', 'Alt', 'Space'],
    ];
    const counts = keyCounts || {};
    const maxC = Math.max(1, ...Object.values(counts).map(Number));
    const widthMap = { Backspace: 74, Tab: 52, CapsLock: 62, Enter: 68, Shift: 82, Space: 260, Ctrl: 52, Alt: 52, Win: 52 };

    container.innerHTML = rows.map(row => {
        const keysHtml = row.map(k => {
            const c = Number(counts[k] || counts[k.toUpperCase()] || 0);
            const ratio = c > 0 ? Math.min(1, c / maxC) : 0;
            const bg = c > 0 ? `rgba(0, 255, 102, ${(0.14 + ratio * 0.72).toFixed(2)})` : 'var(--bg)';
            const fg = ratio > 0.55 ? '#000' : 'var(--text)';
            const w = widthMap[k] || 38;
            return `<div class="kb-key" style="min-width:${w}px; background:${bg}; color:${fg};" title="${escapeHtml(k)}: ${c}"><strong>${escapeHtml(k)}</strong><span>${c}</span></div>`;
        }).join('');
        return `<div class="kb-row">${keysHtml}</div>`;
    }).join('');
}

export function renderMouseHeatmap(canvas, data, mode = 'both') {
    if (!canvas || !data) return;
    const ctx = canvas.getContext('2d');
    const gw = data.grid_w || 64;
    const gh = data.grid_h || 36;
    const cw = canvas.width / gw;
    const ch = canvas.height / gh;
    ctx.fillStyle = '#020403';
    ctx.fillRect(0, 0, canvas.width, canvas.height);

    let maxV = 1;
    const sample = (x, y) => {
        const mv = (mode === 'both' || mode === 'move') ? ((data.move_grid?.[y]?.[x]) || 0) : 0;
        const cl = (mode === 'both' || mode === 'click') ? ((data.click_grid?.[y]?.[x]) || 0) * 4 : 0;
        return mv + cl;
    };
    for (let y = 0; y < gh; y++) for (let x = 0; x < gw; x++) maxV = Math.max(maxV, sample(x, y));

    for (let y = 0; y < gh; y++) {
        for (let x = 0; x < gw; x++) {
            const v = sample(x, y);
            if (v <= 0) continue;
            const r = Math.min(1, v / maxV);
            const hue = Math.round(140 - r * 140);
            ctx.fillStyle = `hsla(${hue}, 100%, 50%, ${(0.22 + r * 0.72).toFixed(2)})`;
            ctx.fillRect(x * cw, y * ch, Math.ceil(cw), Math.ceil(ch));
        }
    }
}
