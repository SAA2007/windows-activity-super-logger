document.addEventListener('DOMContentLoaded', () => {
    // -----------------------------------------------------------------
    // State
    // -----------------------------------------------------------------
    let dashPage = 0;
    const dashLimit = 36;
    let dashTotal = 0;
    let dashLogs = [];
    let selectedDashIdx = 0;
    let dashViewMode = localStorage.getItem('sl10_dash_mode') || 'split'; // 'split' | 'grid'

    let viewerFrames = [];
    let viewerIndex = -1;
    let viewerTimer = null;
    let dvrActivePreset = 'all'; // '15m' | '1h' | '6h' | '24h' | 'all' | 'custom'
    const preloadCache = new Map();

    let searchPage = 1;
    let searchTotalPages = 1;
    let searchHistory = JSON.parse(localStorage.getItem('sl10_search_history') || '[]');

    let currentModalTs = null;
    let isPaused = false;

    // Live Auto-Refresh Tracking
    let autoRefreshEnabled = localStorage.getItem('sl10_auto_refresh') !== 'false';
    let lastSeenCaptureTs = 0;
    let lastSeenTotalShots = -1;
    let lastSeenOcrIndexed = -1;
    let currentLanUrl = '';

    const todayStr = new Date().toISOString().split('T')[0];

    ['timelineDateInput', 'viewerStartDate', 'viewerEndDate', 'exportStartDate', 'exportEndDate'].forEach(id => {
        const el = document.getElementById(id);
        if (el) el.value = todayStr;
    });

    // -----------------------------------------------------------------
    // 1. Hacker / Minimalist 3-Theme Switcher (TUI / STEALTH / OPS)
    // -----------------------------------------------------------------
    function applyTheme(themeName) {
        const valid = ['tui', 'stealth', 'ops'].includes(themeName) ? themeName : 'tui';
        document.body.className = `theme-${valid}`;
        localStorage.setItem('sl10_theme_preset', valid);
        document.querySelectorAll('.theme-btn[data-theme]').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.theme === valid);
        });
    }
    applyTheme(localStorage.getItem('sl10_theme_preset') || 'tui');

    document.querySelectorAll('.theme-btn[data-theme]').forEach(btn => {
        btn.addEventListener('click', () => applyTheme(btn.dataset.theme));
    });

    // -----------------------------------------------------------------
    // 2. Dashboard View Mode Toggle (SPLIT_INSPECTOR vs THUMB_GRID)
    // -----------------------------------------------------------------
    function applyDashViewMode(mode) {
        dashViewMode = mode === 'grid' ? 'grid' : 'split';
        localStorage.setItem('sl10_dash_mode', dashViewMode);
        document.getElementById('modeSplitBtn').classList.toggle('active', dashViewMode === 'split');
        document.getElementById('modeGridBtn').classList.toggle('active', dashViewMode === 'grid');
        document.getElementById('dashSplitView').classList.toggle('hidden', dashViewMode !== 'split');
        document.getElementById('logGrid').classList.toggle('hidden', dashViewMode !== 'grid');
    }
    applyDashViewMode(dashViewMode);

    document.getElementById('modeSplitBtn').addEventListener('click', () => applyDashViewMode('split'));
    document.getElementById('modeGridBtn').addEventListener('click', () => applyDashViewMode('grid'));

    // Auto-Refresh Toggle
    const autoRefreshBtn = document.getElementById('autoRefreshBtn');
    function updateAutoRefreshButton() {
        if (!autoRefreshBtn) return;
        autoRefreshBtn.textContent = autoRefreshEnabled ? 'AUTO_SYNC: ON' : 'AUTO_SYNC: OFF';
        autoRefreshBtn.className = autoRefreshEnabled ? 'btn secondary small' : 'btn ghost small';
    }
    updateAutoRefreshButton();
    if (autoRefreshBtn) {
        autoRefreshBtn.addEventListener('click', () => {
            autoRefreshEnabled = !autoRefreshEnabled;
            localStorage.setItem('sl10_auto_refresh', String(autoRefreshEnabled));
            updateAutoRefreshButton();
            if (autoRefreshEnabled) {
                refreshSystemStatus();
                fetchLogs();
            }
        });
    }

    // Remote LAN URL Copy Badge
    const remoteUrlBadge = document.getElementById('remoteUrlBadge');
    if (remoteUrlBadge) {
        remoteUrlBadge.addEventListener('click', async () => {
            if (!currentLanUrl) return;
            try {
                await navigator.clipboard.writeText(currentLanUrl);
                const prev = remoteUrlBadge.textContent;
                remoteUrlBadge.textContent = 'COPIED_LAN_URL!';
                setTimeout(() => { remoteUrlBadge.textContent = prev; }, 1800);
            } catch (_) {
                prompt('Copy Remote LAN URL:', currentLanUrl);
            }
        });
    }

    // -----------------------------------------------------------------
    // Helpers
    // -----------------------------------------------------------------
    function escapeHtml(unsafe) {
        if (unsafe === null || unsafe === undefined) return '';
        return String(unsafe)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    }

    function formatDuration(sec) {
        const s = Math.max(0, Math.round(sec));
        if (s < 60) return `${s}s`;
        const m = Math.floor(s / 60);
        if (m < 60) return `${m}m ${s % 60}s`;
        const h = Math.floor(m / 60);
        return `${h}h ${m % 60}m`;
    }

    function appColor(procName) {
        const palette = [
            '#00ff66', '#38bdf8', '#f59e0b', '#a855f7',
            '#ec4899', '#14b8a6', '#eab308', '#f97316', '#6366f1'
        ];
        const str = String(procName || 'unknown');
        let hash = 0;
        for (let i = 0; i < str.length; i++) {
            hash = str.charCodeAt(i) + ((hash << 5) - hash);
        }
        return palette[Math.abs(hash) % palette.length];
    }

    async function apiFetch(url, options = {}) {
        const res = await fetch(url, options);
        if (res.status === 401) {
            document.getElementById('loginOverlay').classList.remove('hidden');
            throw new Error('Unauthorized');
        }
        return res;
    }

    function copyTextWithFeedback(text, btnEl, defaultLabel) {
        if (!text) return;
        navigator.clipboard.writeText(text).then(() => {
            btnEl.textContent = '[COPIED!]';
            setTimeout(() => { btnEl.textContent = defaultLabel; }, 1500);
        }).catch(() => {});
    }

    // -----------------------------------------------------------------
    // Tab Navigation
    // -----------------------------------------------------------------
    function switchTab(tabName) {
        document.querySelectorAll('.nav-tab').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.tab === tabName);
        });
        document.querySelectorAll('.tab-view').forEach(view => {
            view.classList.toggle('active', view.id === `tab-${tabName}`);
        });

        if (tabName !== 'viewer') stopViewerPlayback();

        if (tabName === 'dashboard') fetchLogs();
        if (tabName === 'viewer') {
            if (viewerFrames.length === 0) loadDvrByPreset(dvrActivePreset);
        }
        if (tabName === 'timeline') fetchTimeline(false);
        if (tabName === 'search') refreshOcrStatus();
        if (tabName === 'summary') fetchSummary();
        if (tabName === 'settings') loadConfigForm();
    }

    document.querySelectorAll('.nav-tab').forEach(btn => {
        btn.addEventListener('click', () => switchTab(btn.dataset.tab));
    });

    // -----------------------------------------------------------------
    // Authentication
    // -----------------------------------------------------------------
    async function checkAuth() {
        try {
            const res = await fetch('/api/auth/status');
            const data = await res.json();
            const logoutBtn = document.getElementById('logoutBtn');
            logoutBtn.classList.toggle('hidden', !data.auth_enabled);
            if (data.auth_enabled && !data.authenticated) {
                document.getElementById('loginOverlay').classList.remove('hidden');
                return false;
            }
            document.getElementById('loginOverlay').classList.add('hidden');
            return true;
        } catch (e) {
            return true;
        }
    }

    document.getElementById('loginForm').addEventListener('submit', async (e) => {
        e.preventDefault();
        const username = document.getElementById('loginUser').value;
        const password = document.getElementById('loginPass').value;
        const errEl = document.getElementById('loginError');
        errEl.classList.add('hidden');

        const res = await fetch('/api/auth/login', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ username, password })
        });
        if (res.ok) {
            document.getElementById('loginOverlay').classList.add('hidden');
            refreshSystemStatus();
            fetchLogs();
        } else {
            errEl.classList.remove('hidden');
        }
    });

    document.getElementById('logoutBtn').addEventListener('click', async () => {
        await fetch('/api/auth/logout', { method: 'POST' });
        checkAuth();
    });

    // -----------------------------------------------------------------
    // System Status & Reactive Auto-Refresh
    // -----------------------------------------------------------------
    async function refreshSystemStatus() {
        try {
            const res = await apiFetch('/api/status');
            const data = await res.json();

            const cap = data.capture;
            const ocr = data.ocr;

            document.getElementById('headerFolderInfo').textContent = `PATH: ${data.base_folder}`;
            document.getElementById('metricTotalCaptures').textContent = ocr.total_screenshots;
            document.getElementById('metricOcrIndexed').textContent = `${ocr.total_indexed} / ${ocr.total_screenshots}`;
            document.getElementById('metricFreeDisk').textContent = `${cap.free_space_gb} GB`;
            document.getElementById('metricLastApp').textContent = cap.last_process_name || 'IDLE';

            if (remoteUrlBadge) {
                if (data.network_urls && data.network_urls.length > 0) {
                    currentLanUrl = data.network_urls[0];
                    remoteUrlBadge.textContent = `LAN: ${currentLanUrl.replace('http://', '')}`;
                    remoteUrlBadge.title = `Remote Access Active (${data.webui_host}:${data.webui_port}). Click to copy ${currentLanUrl}`;
                } else {
                    currentLanUrl = data.local_url || window.location.origin;
                    remoteUrlBadge.textContent = `LOCAL: ${currentLanUrl.replace('http://', '')}`;
                }
            }

            const encBadge = document.getElementById('encryptionBadge');
            if (data.encryption_enabled) {
                encBadge.textContent = 'AES-256_ENC';
                encBadge.className = 'badge badge-encrypted';
            } else {
                encBadge.textContent = 'STD_FTS';
                encBadge.className = 'badge';
            }

            const dot = document.getElementById('statusDot');
            const label = document.getElementById('statusLabel');
            const pauseBtn = document.getElementById('pauseResumeBtn');

            isPaused = cap.paused || cap.suspended_remaining_sec > 0;
            if (cap.low_disk_paused) {
                dot.className = 'dot';
                label.textContent = 'LOW_DISK_PAUSED';
                pauseBtn.textContent = '[RESUME]';
            } else if (cap.suspended_remaining_sec > 0) {
                dot.className = 'dot paused';
                label.textContent = `SUSPENDED (${formatDuration(cap.suspended_remaining_sec)})`;
                pauseBtn.textContent = '[RESUME]';
            } else if (cap.paused) {
                dot.className = 'dot paused';
                label.textContent = 'PAUSED';
                pauseBtn.textContent = '[RESUME]';
            } else if (cap.display_locked) {
                dot.className = 'dot paused';
                label.textContent = 'LOCKED_OR_UAC';
                pauseBtn.textContent = '[PAUSE]';
            } else {
                dot.className = 'dot active';
                label.textContent = `LIVE (${cap.capture_interval_sec}s)`;
                pauseBtn.textContent = '[PAUSE]';
            }

            const captureChanged = (
                (cap.last_capture_ts && cap.last_capture_ts > lastSeenCaptureTs) ||
                (ocr.total_screenshots !== lastSeenTotalShots && lastSeenTotalShots !== -1)
            );
            const ocrChanged = (ocr.total_indexed !== lastSeenOcrIndexed && lastSeenOcrIndexed !== -1);

            if (cap.last_capture_ts) lastSeenCaptureTs = cap.last_capture_ts;
            lastSeenTotalShots = ocr.total_screenshots;
            lastSeenOcrIndexed = ocr.total_indexed;

            if (autoRefreshEnabled && (captureChanged || ocrChanged)) {
                if (document.getElementById('tab-dashboard').classList.contains('active') && dashPage === 0) {
                    fetchLogs(true);
                } else if (document.getElementById('tab-timeline').classList.contains('active')) {
                    fetchTimeline(false);
                } else if (document.getElementById('tab-summary').classList.contains('active')) {
                    fetchSummary();
                }
            }

            if (document.getElementById('tab-search').classList.contains('active')) {
                updateOcrStatusUI(ocr);
            }
        } catch (e) {
            console.debug('Status poll skipped:', e.message);
        }
    }

    document.getElementById('captureNowBtn').addEventListener('click', async () => {
        const btn = document.getElementById('captureNowBtn');
        btn.disabled = true;
        btn.textContent = '[CAPTURING...]';
        try {
            await apiFetch('/api/control/capture_now', { method: 'POST' });
            await refreshSystemStatus();
            await fetchLogs();
        } catch (e) {
            // Handled if screen locked
        } finally {
            btn.disabled = false;
            btn.textContent = '[+ CAPTURE_NOW]';
        }
    });

    document.getElementById('pauseResumeBtn').addEventListener('click', async () => {
        const endpoint = isPaused ? '/api/control/resume' : '/api/control/pause';
        await apiFetch(endpoint, { method: 'POST' });
        refreshSystemStatus();
    });

    document.getElementById('suspend10Btn').addEventListener('click', async () => {
        await apiFetch('/api/control/suspend', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ minutes: 10 })
        });
        refreshSystemStatus();
    });

    document.getElementById('suspend60Btn').addEventListener('click', async () => {
        await apiFetch('/api/control/suspend', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ minutes: 60 })
        });
        refreshSystemStatus();
    });

    document.getElementById('shutdownBtn').addEventListener('click', async () => {
        if (!confirm('Terminate Super Logger v10 server process?')) return;
        await apiFetch('/api/control/shutdown', { method: 'POST' });
        document.body.innerHTML = '<div class="empty-state"><h2>PROCESS_TERMINATED // Super Logger v10 stopped.</h2></div>';
    });

    // -----------------------------------------------------------------
    // Tab 1: Dual-Mode Dashboard (SPLIT_TUI + THUMB_GRID)
    // -----------------------------------------------------------------
    async function fetchLogs(isAutoRefresh = false) {
        try {
            const proc = document.getElementById('dashAppFilter').value.trim();
            const date = document.getElementById('dashDateFilter').value;
            const offset = dashPage * dashLimit;

            const prevSelectedId = (dashLogs[selectedDashIdx] && selectedDashIdx > 0)
                ? dashLogs[selectedDashIdx].id
                : null;

            const params = new URLSearchParams({ limit: dashLimit, offset });
            if (proc) params.set('process', proc);
            if (date) params.set('date', date);

            const res = await apiFetch(`/api/logs?${params.toString()}`);
            const data = await res.json();
            dashTotal = data.total || 0;
            dashLogs = data.logs || [];

            if (prevSelectedId !== null && isAutoRefresh) {
                const foundIdx = dashLogs.findIndex(l => l.id === prevSelectedId);
                selectedDashIdx = foundIdx >= 0 ? foundIdx : 0;
            } else if (selectedDashIdx >= dashLogs.length) {
                selectedDashIdx = 0;
            }

            renderSplitTable(dashLogs);
            renderThumbGrid(dashLogs);
            updateInspectorHud();

            const totalPages = Math.max(1, Math.ceil(dashTotal / dashLimit));
            document.getElementById('dashCountLabel').textContent = `${dashTotal} records (↑/↓ or J/K to step)`;
            document.getElementById('dashPageInfo').textContent = `PAGE ${dashPage + 1} / ${totalPages}`;
            document.getElementById('dashPrevBtn').disabled = dashPage <= 0;
            document.getElementById('dashNextBtn').disabled = (dashPage + 1) >= totalPages;
        } catch (e) {
            console.error('Error loading logs:', e);
        }
    }

    function selectDashLog(idx) {
        if (dashLogs.length === 0) return;
        selectedDashIdx = Math.max(0, Math.min(dashLogs.length - 1, idx));
        document.querySelectorAll('#tuiLogTableBody .tui-row').forEach((row, i) => {
            row.classList.toggle('selected', i === selectedDashIdx);
            if (i === selectedDashIdx) {
                row.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }
        });
        updateInspectorHud();
    }

    function updateInspectorHud() {
        const log = dashLogs[selectedDashIdx];
        const imgEl = document.getElementById('inspImage');
        const emptyEl = document.getElementById('inspEmptyShot');

        if (!log) {
            document.getElementById('inspBadgeId').textContent = '#--';
            document.getElementById('inspProcess').textContent = 'NO_DATA';
            document.getElementById('inspTitle').textContent = 'No captures recorded yet.';
            document.getElementById('inspTime').textContent = '--:--:--';
            imgEl.classList.add('hidden');
            emptyEl.classList.remove('hidden');
            document.getElementById('inspOcrText').textContent = 'Click [+ CAPTURE_NOW] to record an immediate snapshot.';
            return;
        }

        const timeStr = new Date(log.timestamp * 1000).toLocaleTimeString();
        document.getElementById('inspBadgeId').textContent = `#${String(log.id).padStart(4, '0')}`;
        document.getElementById('inspProcess').textContent = log.process_name || 'Unknown';
        document.getElementById('inspTitle').textContent = log.title || 'Unknown Window';
        document.getElementById('inspTime').textContent = timeStr;

        const shotUrl = log.image_url || `/api/image/${log.id}`;
        if (imgEl.dataset.src !== shotUrl) {
            imgEl.src = shotUrl;
            imgEl.dataset.src = shotUrl;
        }
        imgEl.classList.remove('hidden');
        emptyEl.classList.add('hidden');

        document.getElementById('inspOcrText').textContent = log.ocr_text
            ? log.ocr_text
            : (log.ocr_processed ? '[OCR_EMPTY: No readable text detected on screen]' : '[OCR_PENDING: Click INDEX_UNPROCESSED in OCR Search tab]');
    }

    function renderSplitTable(logs) {
        const tbody = document.getElementById('tuiLogTableBody');
        tbody.innerHTML = '';
        if (logs.length === 0) {
            tbody.innerHTML = '<tr><td colspan="5" class="empty-state">NO_RECORDS_FOUND // Click [+ CAPTURE_NOW] above.</td></tr>';
            return;
        }

        logs.forEach((log, idx) => {
            const tr = document.createElement('tr');
            tr.className = `tui-row ${idx === selectedDashIdx ? 'selected' : ''}`;
            const tStr = new Date(log.timestamp * 1000).toLocaleTimeString();
            const ocrTag = log.ocr_text
                ? `<span style="color:var(--accent-primary);">[${log.ocr_text.length}c]</span>`
                : `<span class="muted-text">--</span>`;

            tr.innerHTML = `
                <td class="mono-text">#${String(log.id).padStart(4, '0')} ${log.is_encrypted ? '🔒' : ''}</td>
                <td class="muted-text">${escapeHtml(tStr)}</td>
                <td><span class="proc-tag">${escapeHtml(log.process_name || 'Unknown')}</span></td>
                <td title="${escapeHtml(log.title)}">${escapeHtml(log.title || 'Unknown')}</td>
                <td>${ocrTag}</td>
            `;
            tr.addEventListener('click', () => selectDashLog(idx));
            tr.addEventListener('dblclick', () => openModal(log));
            tbody.appendChild(tr);
        });
    }

    function renderThumbGrid(logs) {
        const grid = document.getElementById('logGrid');
        grid.innerHTML = '';
        if (logs.length === 0) {
            grid.innerHTML = '<div class="empty-state" style="grid-column:1/-1;">NO_RECORDS_FOUND // Click [+ CAPTURE_NOW] to record a snapshot.</div>';
            return;
        }

        logs.forEach((log, idx) => {
            const card = document.createElement('div');
            card.className = 'log-card';
            const dtStr = new Date(log.timestamp * 1000).toLocaleTimeString();
            const shotUrl = log.image_url || `/api/image/${log.id}`;
            const ocrBlock = log.ocr_text
                ? `<div class="log-ocr">${escapeHtml(log.ocr_text.slice(0, 140))}</div>`
                : '';

            card.innerHTML = `
                <div class="thumb-wrap">
                    <img loading="lazy" src="${shotUrl}" alt="#${log.id}">
                    <div class="thumb-overlay-top">
                        <span class="thumb-badge">#${String(log.id).padStart(4, '0')} ${log.is_encrypted ? '🔒' : ''}</span>
                        <span class="thumb-badge">${escapeHtml(dtStr)}</span>
                    </div>
                </div>
                <div class="card-body">
                    <div style="display:flex; justify-content:space-between; align-items:center; gap:0.4rem;">
                        <span class="proc-tag">${escapeHtml(log.process_name || 'Unknown')}</span>
                        <button class="btn ghost tiny card-dvr-btn" title="Scrub in DVR">[▶ DVR]</button>
                    </div>
                    <div class="log-title" title="${escapeHtml(log.title)}">${escapeHtml(log.title || 'Unknown')}</div>
                    ${ocrBlock}
                </div>
            `;

            card.querySelector('.thumb-wrap').addEventListener('click', () => {
                selectedDashIdx = idx;
                openModal(log);
            });
            card.querySelector('.card-dvr-btn').addEventListener('click', (e) => {
                e.stopPropagation();
                jumpToViewerAtTimestamp(log.timestamp);
            });
            grid.appendChild(card);
        });
    }

    // Inspector HUD Buttons
    document.getElementById('inspShotFrame').addEventListener('click', () => {
        if (dashLogs[selectedDashIdx]) openModal(dashLogs[selectedDashIdx]);
    });
    document.getElementById('inspFullscreenBtn').addEventListener('click', () => {
        if (dashLogs[selectedDashIdx]) openModal(dashLogs[selectedDashIdx]);
    });
    document.getElementById('inspOpenDvrBtn').addEventListener('click', () => {
        if (dashLogs[selectedDashIdx]) jumpToViewerAtTimestamp(dashLogs[selectedDashIdx].timestamp);
    });
    document.getElementById('inspCopyOcrBtn').addEventListener('click', (e) => {
        const log = dashLogs[selectedDashIdx];
        if (log && log.ocr_text) copyTextWithFeedback(log.ocr_text, e.currentTarget, '[COPY_OCR]');
    });

    document.getElementById('refreshLogsBtn').addEventListener('click', () => fetchLogs(false));
    document.getElementById('dashFilterBtn').addEventListener('click', () => {
        dashPage = 0;
        selectedDashIdx = 0;
        fetchLogs(false);
    });
    document.getElementById('dashClearFilterBtn').addEventListener('click', () => {
        document.getElementById('dashAppFilter').value = '';
        document.getElementById('dashDateFilter').value = '';
        dashPage = 0;
        selectedDashIdx = 0;
        fetchLogs(false);
    });
    document.getElementById('dashAppFilter').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') {
            dashPage = 0;
            selectedDashIdx = 0;
            fetchLogs(false);
        }
    });
    document.getElementById('dashPrevBtn').addEventListener('click', () => {
        if (dashPage > 0) { dashPage--; selectedDashIdx = 0; fetchLogs(false); }
    });
    document.getElementById('dashNextBtn').addEventListener('click', () => {
        dashPage++;
        selectedDashIdx = 0;
        fetchLogs(false);
    });

    // -----------------------------------------------------------------
    // Screenshot Modal
    // -----------------------------------------------------------------
    const modal = document.getElementById('imageModal');
    function openModal(log) {
        currentModalTs = log.timestamp;
        document.getElementById('modalTitle').textContent = `#${log.id} // ${log.process_name} — ${log.title}`;
        document.getElementById('modalSubtitle').textContent = new Date(log.timestamp * 1000).toLocaleString();
        const imgEl = document.getElementById('modalImage');
        imgEl.src = log.image_url || `/api/image/${log.id}`;

        const ocrBox = document.getElementById('modalOcrBox');
        if (log.ocr_text) {
            ocrBox.textContent = `EXTRACTED_OCR:\n${log.ocr_text}`;
            ocrBox.classList.remove('hidden');
        } else {
            ocrBox.classList.add('hidden');
        }
        modal.classList.remove('hidden');
    }

    function closeModal() {
        modal.classList.add('hidden');
        document.getElementById('modalImage').src = '';
    }

    document.getElementById('closeModalBtn').addEventListener('click', closeModal);
    document.getElementById('modalBackdrop').addEventListener('click', closeModal);
    document.getElementById('modalOpenViewerBtn').addEventListener('click', () => {
        const ts = currentModalTs;
        closeModal();
        if (ts) jumpToViewerAtTimestamp(ts);
    });

    // -----------------------------------------------------------------
    // Tab 2: DVR / Rewind-Style Replay Viewer
    // -----------------------------------------------------------------
    function getCustomViewerTimestamps() {
        const sDate = document.getElementById('viewerStartDate').value;
        const sTime = document.getElementById('viewerStartTime').value || '00:00';
        const eDate = document.getElementById('viewerEndDate').value;
        let eTime = document.getElementById('viewerEndTime').value || '23:59';
        if (eTime.length === 5) eTime += ':59';

        const startTs = new Date(`${sDate}T${sTime}`).getTime() / 1000;
        const endTs = new Date(`${eDate}T${eTime}`).getTime() / 1000;
        return { startTs, endTs };
    }

    async function loadDvrByPreset(preset, targetTimestamp = null) {
        dvrActivePreset = preset;
        document.querySelectorAll('#dvrPresetGroup .theme-btn').forEach(btn => {
            btn.classList.toggle('active', btn.dataset.range === preset);
        });
        const customBox = document.getElementById('dvrCustomRangeBox');
        customBox.classList.toggle('hidden', preset !== 'custom');

        const nowSec = Date.now() / 1000;
        let url = '/api/screenshots?limit=600';
        if (preset === '15m') {
            url = `/api/screenshots?start=${nowSec - 900}&end=${nowSec + 5}&limit=600`;
        } else if (preset === '1h') {
            url = `/api/screenshots?start=${nowSec - 3600}&end=${nowSec + 5}&limit=600`;
        } else if (preset === '6h') {
            url = `/api/screenshots?start=${nowSec - 21600}&end=${nowSec + 5}&limit=800`;
        } else if (preset === '24h') {
            url = `/api/screenshots?start=${nowSec - 86400}&end=${nowSec + 5}&limit=1000`;
        } else if (preset === 'custom') {
            const { startTs, endTs } = getCustomViewerTimestamps();
            url = `/api/screenshots?start=${startTs}&end=${endTs}&limit=1000`;
        }

        await fetchAndRenderDvrFrames(url, targetTimestamp);
    }

    async function fetchAndRenderDvrFrames(url, targetTimestamp = null) {
        stopViewerPlayback();
        const listEl = document.getElementById('viewerFrameList');
        const heatbar = document.getElementById('dvrHeatbar');
        listEl.innerHTML = '<div class="empty-state">LOADING_FRAMES...</div>';

        try {
            const res = await apiFetch(url);
            const data = await res.json();
            viewerFrames = data.screenshots || [];
            document.getElementById('viewerFrameCount').textContent = viewerFrames.length;

            const scrubber = document.getElementById('viewerScrubber');
            scrubber.max = Math.max(0, viewerFrames.length - 1);

            if (viewerFrames.length === 0) {
                listEl.innerHTML = '<div class="empty-state">NO_FRAMES_IN_RANGE // Click [ALL_LATEST] above.</div>';
                heatbar.innerHTML = '';
                document.getElementById('viewerImage').src = '';
                document.getElementById('viewerPositionLabel').textContent = '0 / 0';
                document.getElementById('viewerOverlayMeta').textContent = 'NO_SIGNAL';
                document.getElementById('dvrFrameOcrBox').textContent = 'No frames in selected range.';
                return;
            }

            // Render Frame Index List
            listEl.innerHTML = '';
            viewerFrames.forEach((f, idx) => {
                const div = document.createElement('div');
                div.className = 'frame-item';
                div.id = `viewer-frame-${idx}`;
                const tStr = new Date(f.timestamp * 1000).toLocaleTimeString();
                div.innerHTML = `
                    <span class="mono-text">#${String(f.id).padStart(4, '0')} ${tStr}</span>
                    <span style="color:${appColor(f.process_name)}; overflow:hidden; text-overflow:ellipsis; white-space:nowrap;">${escapeHtml(f.process_name)}</span>
                `;
                div.addEventListener('click', () => selectViewerFrame(idx));
                listEl.appendChild(div);
            });

            // Render Activity Heatbar Scrubber
            heatbar.innerHTML = '';
            let isDraggingHeatbar = false;
            viewerFrames.forEach((f, idx) => {
                const seg = document.createElement('div');
                seg.className = 'heatbar-seg';
                seg.id = `heat-seg-${idx}`;
                seg.style.backgroundColor = appColor(f.process_name);
                const tStr = new Date(f.timestamp * 1000).toLocaleTimeString();

                seg.addEventListener('mouseenter', () => {
                    document.getElementById('heatbarHoverInfo').textContent =
                        `[${tStr}] #${f.id} // ${f.process_name} — ${f.title}`;
                    if (isDraggingHeatbar) selectViewerFrame(idx);
                });
                seg.addEventListener('mousedown', () => {
                    isDraggingHeatbar = true;
                    selectViewerFrame(idx);
                });
                heatbar.appendChild(seg);
            });
            window.addEventListener('mouseup', () => { isDraggingHeatbar = false; }, { once: false });

            const firstT = new Date(viewerFrames[0].timestamp * 1000).toLocaleTimeString();
            const lastT = new Date(viewerFrames[viewerFrames.length - 1].timestamp * 1000).toLocaleTimeString();
            document.getElementById('heatbarTimeSpan').textContent = `${firstT} → ${lastT}`;

            if (targetTimestamp !== null) {
                let bestIdx = 0;
                let bestDiff = Infinity;
                viewerFrames.forEach((f, idx) => {
                    const d = Math.abs(f.timestamp - targetTimestamp);
                    if (d < bestDiff) { bestDiff = d; bestIdx = idx; }
                });
                selectViewerFrame(bestIdx);
            } else {
                selectViewerFrame(viewerFrames.length - 1);
            }
        } catch (e) {
            listEl.innerHTML = '<div class="empty-state">ERROR_LOADING_FRAMES</div>';
        }
    }

    function preloadAdjacentFrames(centerIdx) {
        const start = Math.max(0, centerIdx - 2);
        const end = Math.min(viewerFrames.length - 1, centerIdx + 6);
        for (let i = start; i <= end; i++) {
            const f = viewerFrames[i];
            if (!f) continue;
            const url = f.image_url || `/api/image/${f.id}`;
            if (!preloadCache.has(url)) {
                const img = new Image();
                img.src = url;
                preloadCache.set(url, img);
                if (preloadCache.size > 60) {
                    const oldestKey = preloadCache.keys().next().value;
                    preloadCache.delete(oldestKey);
                }
            }
        }
    }

    function selectViewerFrame(idx) {
        if (viewerFrames.length === 0) return;
        const clamped = Math.max(0, Math.min(viewerFrames.length - 1, idx));
        viewerIndex = clamped;
        const frame = viewerFrames[clamped];

        document.querySelectorAll('.frame-item.active').forEach(el => el.classList.remove('active'));
        const activeEl = document.getElementById(`viewer-frame-${clamped}`);
        if (activeEl) {
            activeEl.classList.add('active');
            activeEl.scrollIntoView({ block: 'nearest' });
        }

        document.querySelectorAll('.heatbar-seg.active').forEach(el => el.classList.remove('active'));
        const activeSeg = document.getElementById(`heat-seg-${clamped}`);
        if (activeSeg) activeSeg.classList.add('active');

        const url = frame.image_url || `/api/image/${frame.id}`;
        document.getElementById('viewerImage').src = url;
        document.getElementById('viewerScrubber').value = clamped;
        document.getElementById('viewerPositionLabel').textContent = `FRAME ${clamped + 1} / ${viewerFrames.length}`;

        const meta = document.getElementById('viewerOverlayMeta');
        meta.textContent = `#${frame.id} | ${new Date(frame.timestamp * 1000).toLocaleTimeString()} | ${frame.process_name} — ${frame.title}`;

        const ocrEl = document.getElementById('dvrFrameOcrBox');
        ocrEl.textContent = frame.ocr_text
            ? frame.ocr_text
            : (frame.ocr_processed ? '[No text detected on this frame]' : '[Unindexed frame]');

        preloadAdjacentFrames(clamped);
    }

    function startViewerPlayback() {
        if (viewerFrames.length === 0) return;
        if (viewerIndex >= viewerFrames.length - 1) {
            selectViewerFrame(0);
        }
        const fps = Math.max(1, Math.min(60, parseInt(document.getElementById('viewerFps').value) || 8));
        document.getElementById('viewerPlayBtn').textContent = '⏸ PAUSE';
        if (viewerTimer) clearInterval(viewerTimer);
        viewerTimer = setInterval(() => {
            if (viewerIndex < viewerFrames.length - 1) {
                selectViewerFrame(viewerIndex + 1);
            } else if (document.getElementById('viewerLoop').checked) {
                selectViewerFrame(0);
            } else {
                stopViewerPlayback();
            }
        }, 1000 / fps);
    }

    function stopViewerPlayback() {
        if (viewerTimer) {
            clearInterval(viewerTimer);
            viewerTimer = null;
        }
        const btn = document.getElementById('viewerPlayBtn');
        if (btn) btn.textContent = '▶ PLAY';
    }

    function jumpToViewerAtTimestamp(ts) {
        switchTab('viewer');
        loadDvrByPreset('all', ts);
    }

    document.querySelectorAll('#dvrPresetGroup .theme-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            const preset = btn.dataset.range;
            if (preset === 'custom') {
                dvrActivePreset = 'custom';
                document.querySelectorAll('#dvrPresetGroup .theme-btn').forEach(b => b.classList.toggle('active', b === btn));
                document.getElementById('dvrCustomRangeBox').classList.remove('hidden');
            } else {
                loadDvrByPreset(preset);
            }
        });
    });

    document.querySelectorAll('#dvrSpeedGroup .speed-btn').forEach(btn => {
        btn.addEventListener('click', () => {
            document.querySelectorAll('#dvrSpeedGroup .speed-btn').forEach(b => b.classList.remove('active'));
            btn.classList.add('active');
            document.getElementById('viewerFps').value = btn.dataset.fps;
            if (viewerTimer) startViewerPlayback();
        });
    });

    document.getElementById('viewerLoadBtn').addEventListener('click', () => loadDvrByPreset('custom'));
    document.getElementById('viewerPlayBtn').addEventListener('click', () => {
        if (viewerTimer) stopViewerPlayback();
        else startViewerPlayback();
    });
    document.getElementById('viewerFirstBtn').addEventListener('click', () => selectViewerFrame(0));
    document.getElementById('viewerPrevBtn').addEventListener('click', () => selectViewerFrame(viewerIndex - 1));
    document.getElementById('viewerNextBtn').addEventListener('click', () => selectViewerFrame(viewerIndex + 1));
    document.getElementById('viewerLastBtn').addEventListener('click', () => selectViewerFrame(viewerFrames.length - 1));
    document.getElementById('viewerScrubber').addEventListener('input', (e) => selectViewerFrame(parseInt(e.target.value)));
    document.getElementById('viewerFullscreenBtn').addEventListener('click', () => {
        const wrap = document.getElementById('dvrCanvasWrap');
        if (!document.fullscreenElement) wrap.requestFullscreen().catch(() => {});
        else document.exitFullscreen().catch(() => {});
    });
    document.getElementById('dvrCopyOcrBtn').addEventListener('click', (e) => {
        const frame = viewerFrames[viewerIndex];
        if (frame && frame.ocr_text) copyTextWithFeedback(frame.ocr_text, e.currentTarget, '[COPY]');
    });
    document.getElementById('viewerExportMp4Btn').addEventListener('click', () => {
        if (viewerFrames.length === 0) {
            alert('No frames loaded to export.');
            return;
        }
        const startTs = viewerFrames[0].timestamp - 1;
        const endTs = viewerFrames[viewerFrames.length - 1].timestamp + 1;
        const fps = parseInt(document.getElementById('viewerFps').value) || 8;
        window.open(`/api/export/video?start=${startTs}&end=${endTs}&fps=${fps}`, '_blank');
    });

    // -----------------------------------------------------------------
    // Global Keyboard Shortcuts (Console & DVR Navigation)
    // -----------------------------------------------------------------
    document.addEventListener('keydown', (e) => {
        const tag = (e.target && e.target.tagName) ? e.target.tagName.toLowerCase() : '';
        const isInput = tag === 'input' || tag === 'textarea' || tag === 'select';

        if (e.key === 'Escape' && !modal.classList.contains('hidden')) {
            closeModal();
            return;
        }
        if (isInput) return;

        if (e.key === '/') {
            const dashActive = document.getElementById('tab-dashboard').classList.contains('active');
            const searchActive = document.getElementById('tab-search').classList.contains('active');
            if (dashActive) {
                e.preventDefault();
                document.getElementById('dashAppFilter').focus();
            } else if (searchActive) {
                e.preventDefault();
                document.getElementById('searchQueryInput').focus();
            }
            return;
        }

        // Dashboard Split-Inspector keyboard navigation
        if (document.getElementById('tab-dashboard').classList.contains('active') && modal.classList.contains('hidden')) {
            if (e.key === 'ArrowDown' || e.key === 'j') {
                e.preventDefault();
                selectDashLog(selectedDashIdx + 1);
            } else if (e.key === 'ArrowUp' || e.key === 'k') {
                e.preventDefault();
                selectDashLog(selectedDashIdx - 1);
            } else if (e.key === 'Enter' && dashLogs[selectedDashIdx]) {
                openModal(dashLogs[selectedDashIdx]);
            }
        }

        // DVR Replay keyboard navigation
        if (document.getElementById('tab-viewer').classList.contains('active') && modal.classList.contains('hidden')) {
            if (e.code === 'Space') {
                e.preventDefault();
                if (viewerTimer) stopViewerPlayback();
                else startViewerPlayback();
            } else if (e.key === 'ArrowLeft' || e.key === 'j') {
                e.preventDefault();
                stopViewerPlayback();
                selectViewerFrame(viewerIndex - 1);
            } else if (e.key === 'ArrowRight' || e.key === 'k') {
                e.preventDefault();
                stopViewerPlayback();
                selectViewerFrame(viewerIndex + 1);
            } else if (e.key === 'Home') {
                e.preventDefault();
                selectViewerFrame(0);
            } else if (e.key === 'End') {
                e.preventDefault();
                selectViewerFrame(viewerFrames.length - 1);
            } else if (e.key === 'f' || e.key === 'F') {
                e.preventDefault();
                const wrap = document.getElementById('dvrCanvasWrap');
                if (!document.fullscreenElement) wrap.requestFullscreen().catch(() => {});
                else document.exitFullscreen().catch(() => {});
            }
        }
    });

    // -----------------------------------------------------------------
    // Tab 3: Activity Timeline
    // -----------------------------------------------------------------
    async function fetchTimeline(useDate = false) {
        const container = document.getElementById('timelineContainer');
        try {
            let url = '/api/timeline?hours=24';
            if (useDate) {
                const d = document.getElementById('timelineDateInput').value;
                if (d) url = `/api/timeline?date=${encodeURIComponent(d)}`;
            }
            const res = await apiFetch(url);
            const data = await res.json();
            const blocks = data.timeline || [];

            if (blocks.length === 0) {
                container.innerHTML = '<div class="empty-state">NO_ACTIVITY_BLOCKS_IN_WINDOW</div>';
                return;
            }

            container.innerHTML = '';
            blocks.forEach(b => {
                const item = document.createElement('div');
                item.className = 'timeline-item';
                const tStart = new Date(b.start * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
                const tEnd = new Date(b.end * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });

                item.innerHTML = `
                    <div class="timeline-time">${tStart} → ${tEnd}</div>
                    <div class="timeline-info">
                        <div class="timeline-app">${escapeHtml(b.app)} <span class="muted-text">[${b.count} frames]</span></div>
                        <div class="timeline-window">${escapeHtml(b.title)}</div>
                    </div>
                    <div class="timeline-duration">${formatDuration(b.duration)}</div>
                `;
                item.addEventListener('click', () => jumpToViewerAtTimestamp(b.start));
                container.appendChild(item);
            });
        } catch (e) {
            container.innerHTML = '<div class="empty-state">TIMELINE_QUERY_FAILED</div>';
        }
    }

    document.getElementById('timelineLoadDateBtn').addEventListener('click', () => fetchTimeline(true));
    document.getElementById('timelineLast24Btn').addEventListener('click', () => fetchTimeline(false));

    // -----------------------------------------------------------------
    // Tab 4: OCR Search, Auto-Installer & Batch Indexing
    // -----------------------------------------------------------------
    function renderSearchHistory() {
        const wrap = document.getElementById('searchHistoryPills');
        wrap.innerHTML = '';
        searchHistory.forEach(q => {
            const pill = document.createElement('span');
            pill.className = 'history-pill';
            pill.textContent = q;
            pill.addEventListener('click', () => {
                document.getElementById('searchQueryInput').value = q;
                runSearch(1);
            });
            wrap.appendChild(pill);
        });
    }

    function saveSearchHistory(q) {
        if (!q || searchHistory.includes(q)) return;
        searchHistory.unshift(q);
        if (searchHistory.length > 8) searchHistory.pop();
        localStorage.setItem('sl10_search_history', JSON.stringify(searchHistory));
        renderSearchHistory();
    }

    function updateOcrStatusUI(data) {
        document.getElementById('ocrRealtimeToggle').checked = !!data.realtime_enabled;
        const statusText = document.getElementById('ocrEngineStatusText');
        const bar = document.getElementById('ocrProgressBar');
        const startBtn = document.getElementById('ocrStartBatchBtn');
        const stopBtn = document.getElementById('ocrStopBatchBtn');
        const installBtn = document.getElementById('ocrInstallBtn');

        if (installBtn) {
            installBtn.classList.toggle('hidden', !!data.tesseract_available);
            installBtn.disabled = !!data.installing_tesseract;
            installBtn.textContent = data.installing_tesseract
                ? '[⏳ INSTALLING_TESSERACT...]'
                : '[⬇️ AUTO_INSTALL_TESSERACT]';
        }

        if (data.installing_tesseract) {
            statusText.textContent = data.install_message || 'Downloading and installing Tesseract-OCR...';
            bar.style.width = '50%';
            startBtn.disabled = true;
        } else if (data.indexing) {
            const pct = data.batch_total > 0 ? Math.round((data.batch_current / data.batch_total) * 100) : 0;
            statusText.textContent = `BATCH_INDEXING: ${data.batch_current} / ${data.batch_total} (${pct}%) — TOTAL_INDEXED: ${data.total_indexed} / ${data.total_screenshots}`;
            bar.style.width = `${pct}%`;
            startBtn.classList.add('hidden');
            stopBtn.classList.remove('hidden');
        } else {
            const engineInfo = data.tesseract_available
                ? `ONLINE (${data.tesseract_path})`
                : `MISSING ${data.install_message ? '— ' + data.install_message : ''}`;
            statusText.textContent = `ENGINE: ${engineInfo} // INDEXED: ${data.total_indexed} / ${data.total_screenshots}`;
            bar.style.width = '0%';
            startBtn.classList.remove('hidden');
            stopBtn.classList.add('hidden');
            startBtn.disabled = !data.tesseract_available;
        }
    }

    async function refreshOcrStatus() {
        try {
            const res = await apiFetch('/api/ocr/status');
            const data = await res.json();
            updateOcrStatusUI(data);
        } catch (e) {}
    }

    const ocrInstallBtn = document.getElementById('ocrInstallBtn');
    if (ocrInstallBtn) {
        ocrInstallBtn.addEventListener('click', async () => {
            ocrInstallBtn.disabled = true;
            ocrInstallBtn.textContent = '[⏳ STARTING...]';
            await apiFetch('/api/ocr/install', { method: 'POST' });
            await refreshOcrStatus();
        });
    }

    async function runSearch(page = 1) {
        const q = document.getElementById('searchQueryInput').value.trim();
        if (!q) return;

        searchPage = page;
        const sDate = document.getElementById('searchStartDate').value;
        const eDate = document.getElementById('searchEndDate').value;

        const params = new URLSearchParams({ q, page, per_page: 20 });
        if (sDate) params.set('start', new Date(`${sDate}T00:00:00`).getTime() / 1000);
        if (eDate) params.set('end', new Date(`${eDate}T23:59:59`).getTime() / 1000);

        const res = await apiFetch(`/api/search?${params.toString()}`);
        const data = await res.json();

        saveSearchHistory(q);
        document.getElementById('searchStatsText').textContent = `MATCHES: ${data.total} (${data.time_sec}s)`;

        const list = document.getElementById('searchResultsList');
        list.innerHTML = '';

        if (!data.results || data.results.length === 0) {
            list.innerHTML = '<div class="empty-state glass-panel">ZERO_MATCHES_FOUND</div>';
            document.getElementById('searchPagination').classList.add('hidden');
            return;
        }

        data.results.forEach(item => {
            const card = document.createElement('div');
            card.className = 'search-result-card';
            const dtStr = new Date(item.timestamp * 1000).toLocaleString();
            const shotUrl = item.image_url || `/api/image/${item.id}`;
            card.innerHTML = `
                <img loading="lazy" src="${shotUrl}" alt="#${item.id}" style="width:128px; height:80px; object-fit:cover; border:1px solid var(--border-color); cursor:pointer;" class="sr-thumb">
                <div style="flex:1; min-width:0;">
                    <div style="display:flex; justify-content:space-between; margin-bottom:4px;">
                        <span class="proc-tag">#${item.id} // ${escapeHtml(item.process_name)}</span>
                        <span class="muted-text">${escapeHtml(dtStr)}</span>
                    </div>
                    <div class="log-title">${escapeHtml(item.title)}</div>
                    ${item.ocr_text ? `<div class="log-ocr" style="margin-top:6px;">${escapeHtml(item.ocr_text)}</div>` : ''}
                </div>
                <div class="filter-group">
                    <button class="btn secondary small sr-view-btn">[⛶ VIEW]</button>
                    <button class="btn primary small sr-replay-btn">[▶ DVR]</button>
                </div>
            `;
            card.querySelector('.sr-thumb').addEventListener('click', () => openModal(item));
            card.querySelector('.sr-view-btn').addEventListener('click', () => openModal(item));
            card.querySelector('.sr-replay-btn').addEventListener('click', () => jumpToViewerAtTimestamp(item.timestamp));
            list.appendChild(card);
        });

        searchTotalPages = data.pages || 1;
        const pag = document.getElementById('searchPagination');
        pag.classList.toggle('hidden', searchTotalPages <= 1);
        document.getElementById('searchPageInfo').textContent = `PAGE ${data.page} OF ${searchTotalPages}`;
        document.getElementById('searchPrevPageBtn').disabled = data.page <= 1;
        document.getElementById('searchNextPageBtn').disabled = data.page >= searchTotalPages;
    }

    document.getElementById('ocrStartBatchBtn').addEventListener('click', async () => {
        await apiFetch('/api/ocr/index', { method: 'POST' });
        refreshOcrStatus();
    });
    document.getElementById('ocrStopBatchBtn').addEventListener('click', async () => {
        await apiFetch('/api/ocr/stop', { method: 'POST' });
        refreshOcrStatus();
    });
    document.getElementById('ocrRealtimeToggle').addEventListener('change', async (e) => {
        await apiFetch('/api/ocr/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ realtime: e.target.checked })
        });
    });
    document.getElementById('searchRunBtn').addEventListener('click', () => runSearch(1));
    document.getElementById('searchQueryInput').addEventListener('keydown', (e) => {
        if (e.key === 'Enter') runSearch(1);
    });
    document.getElementById('searchClearHistoryBtn').addEventListener('click', () => {
        searchHistory = [];
        localStorage.removeItem('sl10_search_history');
        renderSearchHistory();
    });
    document.getElementById('searchPrevPageBtn').addEventListener('click', () => {
        if (searchPage > 1) runSearch(searchPage - 1);
    });
    document.getElementById('searchNextPageBtn').addEventListener('click', () => {
        if (searchPage < searchTotalPages) runSearch(searchPage + 1);
    });
    renderSearchHistory();

    // -----------------------------------------------------------------
    // Tab 5: Summary & Telemetry
    // -----------------------------------------------------------------
    async function fetchSummary() {
        const days = document.getElementById('summaryDaysSelect').value || 7;
        const res = await apiFetch(`/api/summary?days=${days}`);
        const data = await res.json();

        document.getElementById('summaryStorageStats').textContent =
            `ACTIVE_TIME: ${formatDuration(data.estimated_active_seconds)} | CAPTURES: ${data.period_screenshots} | DISK_USED: ${data.storage_mb} MB (${data.file_count} files)`;

        const appsEl = document.getElementById('summaryAppsChart');
        appsEl.innerHTML = '';
        const maxAppCnt = data.top_apps.length > 0 ? data.top_apps[0].count : 1;
        if (data.top_apps.length === 0) {
            appsEl.innerHTML = '<div class="empty-state">NO_TELEMETRY_DATA</div>';
        } else {
            data.top_apps.forEach(item => {
                const pct = Math.max(4, Math.round((item.count / maxAppCnt) * 100));
                appsEl.innerHTML += `
                    <div class="bar-row">
                        <div class="bar-label-line">
                            <strong>${escapeHtml(item.process_name)}</strong>
                            <span class="muted-text">${formatDuration(item.estimated_seconds)} (${item.count})</span>
                        </div>
                        <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
                    </div>
                `;
            });
        }

        const winEl = document.getElementById('summaryWindowsList');
        winEl.innerHTML = '';
        const maxWinCnt = data.top_windows.length > 0 ? data.top_windows[0].count : 1;
        if (data.top_windows.length === 0) {
            winEl.innerHTML = '<div class="empty-state">NO_WINDOW_DATA</div>';
        } else {
            data.top_windows.forEach(item => {
                const pct = Math.max(4, Math.round((item.count / maxWinCnt) * 100));
                winEl.innerHTML += `
                    <div class="bar-row">
                        <div class="bar-label-line">
                            <span>${escapeHtml(item.window)}</span>
                            <span class="muted-text">${formatDuration(item.estimated_seconds)}</span>
                        </div>
                        <div class="bar-track"><div class="bar-fill" style="width:${pct}%"></div></div>
                    </div>
                `;
            });
        }

        const hourlyEl = document.getElementById('summaryHourlyChart');
        hourlyEl.innerHTML = '';
        const maxHour = Math.max(1, ...data.hourly_activity.map(h => h.count));
        data.hourly_activity.forEach(h => {
            const pct = Math.round((h.count / maxHour) * 100);
            hourlyEl.innerHTML += `
                <div class="hour-col" title="${h.hour}: ${h.count} captures">
                    <div class="hour-bar" style="height:${Math.max(4, pct)}%"></div>
                    <span class="hour-label">${h.hour.slice(0, 2)}</span>
                </div>
            `;
        });
    }

    document.getElementById('summaryRefreshBtn').addEventListener('click', fetchSummary);
    document.getElementById('summaryDaysSelect').addEventListener('change', fetchSummary);

    // -----------------------------------------------------------------
    // Tab 6: Export & Retention Cleanup
    // -----------------------------------------------------------------
    document.getElementById('exportDownloadZipBtn').addEventListener('click', () => {
        const s = document.getElementById('exportStartDate').value;
        const e = document.getElementById('exportEndDate').value;
        const inc = document.getElementById('exportIncludeDb').checked;
        if (!s || !e) {
            alert('Select both Start Date and End Date.');
            return;
        }
        window.open(`/api/export/zip?start_date=${s}&end_date=${e}&include_db=${inc}`, '_blank');
    });

    document.getElementById('runCleanupBtn').addEventListener('click', async () => {
        const days = parseInt(document.getElementById('cleanupDaysInput').value) || 30;
        if (!confirm(`Purge all screenshot folders and database rows older than ${days} days?`)) return;
        const res = await apiFetch('/api/export/cleanup', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ retention_days: days })
        });
        const data = await res.json();
        document.getElementById('cleanupResultMsg').textContent =
            `PURGE_COMPLETE: Removed ${data.deleted_folders} day folders and ${data.deleted_rows} database records.`;
        refreshSystemStatus();
    });

    // -----------------------------------------------------------------
    // Tab 7: Live Settings / Configuration
    // -----------------------------------------------------------------
    async function loadConfigForm() {
        const res = await apiFetch('/api/config');
        const data = await res.json();
        const cfg = data.config || {};
        const desc = data.descriptions || {};

        const form = document.getElementById('configForm');
        form.innerHTML = '';

        Object.keys(desc).forEach(key => {
            const val = cfg[key];
            const hint = desc[key] || '';
            const group = document.createElement('div');
            group.className = 'form-group';

            if (key === 'base_folder') {
                group.innerHTML = `
                    <label>${escapeHtml(key)}</label>
                    <div style="display:flex; gap:0.4rem;">
                        <input type="text" name="${key}" value="${escapeHtml(val)}" style="flex:1;">
                        <button type="button" id="browseFolderBtn" class="btn secondary small">[BROWSE]</button>
                    </div>
                    <span class="help-hint">${escapeHtml(hint)}</span>
                `;
            } else if (typeof val === 'boolean') {
                group.innerHTML = `
                    <label class="checkbox-label" style="margin-top:0.35rem;">
                        <input type="checkbox" name="${key}" ${val ? 'checked' : ''}>
                        <span>${escapeHtml(key)}</span>
                    </label>
                    <span class="help-hint">${escapeHtml(hint)}</span>
                `;
            } else if (typeof val === 'number') {
                group.innerHTML = `
                    <label>${escapeHtml(key)}</label>
                    <input type="number" step="any" name="${key}" value="${val}">
                    <span class="help-hint">${escapeHtml(hint)}</span>
                `;
            } else {
                const inputType = key.includes('password') ? 'password' : 'text';
                group.innerHTML = `
                    <label>${escapeHtml(key)}</label>
                    <input type="${inputType}" name="${key}" value="${escapeHtml(val || '')}">
                    <span class="help-hint">${escapeHtml(hint)}</span>
                `;
            }
            form.appendChild(group);
        });

        const browseBtn = document.getElementById('browseFolderBtn');
        if (browseBtn) {
            browseBtn.addEventListener('click', async () => {
                const r = await apiFetch('/api/config/browse_folder', { method: 'POST' });
                const d = await r.json();
                if (d.base_folder) {
                    form.querySelector('input[name="base_folder"]').value = d.base_folder;
                    refreshSystemStatus();
                }
            });
        }
    }

    document.getElementById('saveConfigBtn').addEventListener('click', async () => {
        const form = document.getElementById('configForm');
        const payload = {};
        form.querySelectorAll('input').forEach(inp => {
            if (!inp.name) return;
            if (inp.type === 'checkbox') payload[inp.name] = inp.checked;
            else if (inp.type === 'number') payload[inp.name] = Number(inp.value);
            else payload[inp.name] = inp.value;
        });

        const res = await apiFetch('/api/config', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(payload)
        });
        if (res.ok) {
            const banner = document.getElementById('configSaveBanner');
            banner.classList.remove('hidden');
            setTimeout(() => banner.classList.add('hidden'), 3000);
            await checkAuth();
            await refreshSystemStatus();
        }
    });

    // -----------------------------------------------------------------
    // Initial Boot & Fast Reactive Polling (3s)
    // -----------------------------------------------------------------
    (async () => {
        const authed = await checkAuth();
        if (authed) {
            await refreshSystemStatus();
            await fetchLogs();
        }
        setInterval(refreshSystemStatus, 3000);
    })();
});
