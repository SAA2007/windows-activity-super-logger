// Interactive OCR Bounding-Box Overlay ("Live Text" copy + search spotlight + region redaction)

export function mountOcrOverlay(layerEl, boxes, { highlightQuery = '', redactMode = false, onCopyText = null, onRedactRect = null } = {}) {
    if (!layerEl) return;
    layerEl.innerHTML = '';
    const words = Array.isArray(boxes) ? boxes : [];
    const tokens = String(highlightQuery || '').toLowerCase().split(/\s+/).filter(t => t.length >= 2);

    words.forEach(b => {
        if (!Array.isArray(b) || b.length < 5) return;
        const [word, x, y, w, h] = b;
        const el = document.createElement('div');
        el.className = 'ocr-word';
        const wl = String(word).toLowerCase();
        if (tokens.some(t => wl.includes(t))) el.classList.add('hit');
        el.style.left = `${x * 100}%`;
        el.style.top = `${y * 100}%`;
        el.style.width = `${w * 100}%`;
        el.style.height = `${h * 100}%`;
        el.title = String(word);
        el.addEventListener('click', (e) => {
            if (redactMode) return;
            e.stopPropagation();
            navigator.clipboard?.writeText(String(word)).catch(() => {});
            if (onCopyText) onCopyText(String(word));
        });
        layerEl.appendChild(el);
    });

    let startX = 0, startY = 0, dragging = false, marquee = null;

    layerEl.onpointerdown = (e) => {
        const rect = layerEl.getBoundingClientRect();
        if (!rect.width || !rect.height) return;
        dragging = true;
        startX = (e.clientX - rect.left) / rect.width;
        startY = (e.clientY - rect.top) / rect.height;
        marquee = document.createElement('div');
        marquee.className = `ocr-marquee ${redactMode ? 'redact' : ''}`;
        layerEl.appendChild(marquee);
        layerEl.setPointerCapture(e.pointerId);
    };

    layerEl.onpointermove = (e) => {
        if (!dragging || !marquee) return;
        const rect = layerEl.getBoundingClientRect();
        const curX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        const curY = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
        const x0 = Math.min(startX, curX), y0 = Math.min(startY, curY);
        marquee.style.left = `${x0 * 100}%`;
        marquee.style.top = `${y0 * 100}%`;
        marquee.style.width = `${Math.abs(curX - startX) * 100}%`;
        marquee.style.height = `${Math.abs(curY - startY) * 100}%`;
    };

    layerEl.onpointerup = (e) => {
        if (!dragging) return;
        dragging = false;
        const rect = layerEl.getBoundingClientRect();
        const endX = Math.max(0, Math.min(1, (e.clientX - rect.left) / rect.width));
        const endY = Math.max(0, Math.min(1, (e.clientY - rect.top) / rect.height));
        if (marquee) { marquee.remove(); marquee = null; }
        const x0 = Math.min(startX, endX), y0 = Math.min(startY, endY);
        const rw = Math.abs(endX - startX), rh = Math.abs(endY - startY);
        if (rw < 0.015 || rh < 0.015) return;

        if (redactMode && onRedactRect) {
            onRedactRect({ x_norm: x0, y_norm: y0, w_norm: rw, h_norm: rh });
            return;
        }
        const selected = words.filter(b => {
            if (!Array.isArray(b) || b.length < 5) return false;
            const cx = Number(b[1]) + Number(b[3]) / 2;
            const cy = Number(b[2]) + Number(b[4]) / 2;
            return cx >= x0 && cx <= x0 + rw && cy >= y0 && cy <= y0 + rh;
        }).map(b => String(b[0])).join(' ');
        if (selected) {
            navigator.clipboard?.writeText(selected).catch(() => {});
            if (onCopyText) onCopyText(selected);
        }
    };
}
