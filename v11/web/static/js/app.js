// Super Logger v11 — Unified 9-Tab Fleet Command Center SPA

import {
    apiFetch, escapeHtml, formatBytes, formatDuration, localDateStr, nodeUrl, registerAuthHandlers,
} from './api.js';
import {
    renderDualTrackHeatbar, renderDvrMouseOverlay, renderKeyboardHeatmap, renderMouseHeatmap,
} from './canvas_viz.js';
import { mountOcrOverlay } from './ocr_overlay.js';

const state = {
    nodeId: 'local',
    nodes: [],
    consolePage: 0,
    consoleLimit: 36,
    consoleFrames: [],
    consoleSel: 0,
    dvrFrames: [],
    dvrBuckets: [],
    dvrIdx: 0,
    dvrTimer: null,
    dvrOverlay: null,
    modalFrame: null,
    modalBoxes: [],
    modalQuery: '',
    modalRedact: false,
    kvmTimer: null,
    ws: null,
    paused: false,
    mouseHeatmapData: null,
    authMode: 'login', // 'login' | 'setup' | 'step_up'
    authResolve: null,
};

const $ = (id) => document.getElementById(id);

// Initialize local-timezone date inputs
const today = localDateStr();
['consoleDateFilter', 'sessionsDateInput', 'searchStartDate', 'searchEndDate', 'zipStartDate', 'zipEndDate'].forEach(id => {
    if ($(id)) $(id).value = today;
});

// Theme switcher
function applyTheme(t) {
    const valid = ['tui', 'stealth', 'ops'].includes(t) ? t : 'tui';
    document.body.className = `theme-${valid}`;
    localStorage.setItem('sl11_theme', valid);
    document.querySelectorAll('.seg-btn[data-theme]').forEach(b => b.classList.toggle('active', b.dataset.theme === valid));
}
applyTheme(localStorage.getItem('sl11_theme') || 'tui');
document.querySelectorAll('.seg-btn[data-theme]').forEach(b => b.addEventListener('click', () => applyTheme(b.dataset.theme)));

// Auth / Step-Up Modal Wiring
function openAuthModal(mode = 'login') {
    state.authMode = mode;
    $('authModal').classList.remove('hidden');
    $('authError').classList.add('hidden');
    $('authPass').value = '';
    $('authTotp').value = '';
    if (mode === 'setup') {
        $('authModalTitle').innerHTML = 'SL//<span>v11</span>_SETUP_OWNER';
        $('authModalSub').textContent = 'Create Master Owner Password (optional TOTP 2FA enabled on submit)';
        $('authUserGroup').classList.remove('hidden');
        $('authTotpGroup').classList.add('hidden');
        $('authSubmitBtn').textContent = '[SAVE MASTER PASSWORD]';
    } else if (mode === 'step_up') {
        $('authModalTitle').innerHTML = 'SL//<span>v11</span>_STEP_UP';
        $('authModalSub').textContent = 'Re-enter Owner Password to unlock Admin Shell / Live KVM (15 min)';
        $('authUserGroup').classList.add('hidden');
        $('authTotpGroup').classList.remove('hidden');
        $('authSubmitBtn').textContent = '[UNLOCK PRIVILEGED OPS]';
    } else {
        $('authModalTitle').innerHTML = 'SL//<span>v11</span>_AUTH';
        $('authModalSub').textContent = 'Owner credentials required';
        $('authUserGroup').classList.remove('hidden');
        $('authTotpGroup').classList.remove('hidden');
        $('authSubmitBtn').textContent = '[AUTHENTICATE]';
    }
    return new Promise((resolve) => { state.authResolve = resolve; });
}

registerAuthHandlers({
    onLoginRequired: () => openAuthModal('login'),
    onStepUpRequired: () => openAuthModal('step_up'),
});

$('authForm').addEventListener('submit', async (e) => {
    e.preventDefault();
    const err = $('authError');
    err.classList.add('hidden');
    const url = state.authMode === 'setup' ? '/api/v11/auth/setup_password'
        : (state.authMode === 'step_up' ? '/api/v11/auth/step_up' : '/api/v11/auth/login');
    const body = state.authMode === 'step_up'
        ? { password: $('authPass').value, totp_code: $('authTotp').value }
        : { username: $('authUser').value, password: $('authPass').value, totp_code: $('authTotp').value };
    const res = await fetch(url, { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (res.ok) {
        $('authModal').classList.add('hidden');
        if (state.authResolve) { state.authResolve(true); state.authResolve = null; }
        refreshAuthStatus();
        connectWS();
    } else {
        const d = await res.json().catch(() => ({}));
        err.textContent = d.detail || 'Authentication failed';
        err.classList.remove('hidden');
    }
});

$('stepUpBadge').addEventListener('click', () => openAuthModal('step_up'));
$('setupMasterAuthBtn').addEventListener('click', () => openAuthModal('setup'));
$('logoutBtn').addEventListener('click', async () => {
    await fetch('/api/v11/auth/logout', { method: 'POST' });
    refreshAuthStatus();
});

async function refreshAuthStatus() {
    try {
        const res = await fetch('/api/v11/auth/status');
        const d = await res.json();
        $('logoutBtn').classList.toggle('hidden', !d.auth_required);
        $('stepUpBadge').textContent = d.step_up_active ? 'STEP_UP: UNLOCKED' : 'STEP_UP: LOCKED';
        $('stepUpBadge').className = `badge ${d.step_up_active ? 'online' : ''}`;
        if (d.auth_required && !d.authenticated) {
            await openAuthModal('login');
        }
    } catch (_) {}
}

// Navigation & Scope Switcher
function switchTab(tab) {
    document.querySelectorAll('.nav-tab').forEach(b => b.classList.toggle('active', b.dataset.tab === tab));
    document.querySelectorAll('.tab-view').forEach(v => v.classList.toggle('active', v.id === `tab-${tab}`));
    if (tab !== 'dvr') stopDvrPlay();
    if (tab !== 'kvm') stopKvmStream();

    if (tab === 'fleet') loadFleetNodes();
    if (tab === 'console') loadConsole();
    if (tab === 'dvr' && state.dvrFrames.length === 0) loadDvrRecent();
    if (tab === 'sessions') loadSessions(false);
    if (tab === 'input') loadInputHeatmaps();
    if (tab === 'ops') { loadQuickActions(); loadProcesses(); loadGitHistory(); }
    if (tab === 'config') { loadNodeConfig(); loadNodeStatus(); }
}
document.querySelectorAll('.nav-tab').forEach(b => b.addEventListener('click', () => switchTab(b.dataset.tab)));

$('deviceScopeSelect').addEventListener('change', (e) => {
    state.nodeId = e.target.value;
    state.consolePage = 0;
    state.dvrFrames = [];
    loadNodeStatus();
    const activeTab = document.querySelector('.nav-tab.active')?.dataset.tab || 'fleet';
    switchTab(activeTab);
});

// Multiplexed UI WebSocket (zero polling)
function connectWS() {
    if (state.ws && state.ws.readyState <= 1) return;
    const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
    const ws = new WebSocket(`${proto}//${location.host}/api/v11/ws`);
    state.ws = ws;
    ws.onopen = () => { $('wsStatusText').textContent = 'WS: LIVE'; };
    ws.onclose = () => {
        $('wsStatusText').textContent = 'WS: RECONNECTING...';
        state.ws = null;
        setTimeout(connectWS, 3000);
    };
    ws.onmessage = (ev) => {
        try {
            const msg = JSON.parse(ev.data);
            if (msg.type === 'telemetry.tick' && state.nodeId === 'local') {
                $('mApp').textContent = msg.data.active_app || '--';
                $('mDisk').textContent = `${msg.data.metrics?.disk_free_gb ?? '--'} GB`;
            } else if (msg.type === 'frame.stored' && state.nodeId === 'local') {
                if (document.getElementById('tab-console').classList.contains('active') && state.consolePage === 0) {
                    loadConsole();
                }
            }
        } catch (_) {}
    };
}

// Node Status & Capture Controls
async function loadNodeStatus() {
    try {
        const res = await apiFetch(nodeUrl(state.nodeId, '/status'));
        const d = await res.json();
        $('mNodeName').textContent = d.node_name || state.nodeId;
        $('mFrames').textContent = d.storage?.total_frames ?? 0;
        $('mOcr').textContent = `${d.ocr?.indexed_frames ?? 0}/${d.ocr?.total_frames ?? 0}`;
        $('mDisk').textContent = `${d.storage?.free_disk_gb ?? '--'} GB`;
        $('mApp').textContent = d.active_app || '--';
        state.paused = !!d.capture?.paused;
        $('btnPauseResume').textContent = state.paused ? '[RESUME]' : '[PAUSE]';

        // Quota panel sync
        const st = d.storage || {};
        $('quotaStatsBox').textContent = `Media: ${st.total_media_mb ?? 0} MB | Free: ${st.free_disk_gb ?? 0} GB | Hot: ${st.hot_count ?? 0} | Warm: ${st.warm_count ?? 0} | Cold(FTS kept): ${st.cold_count ?? 0}`;
        const pct = Math.min(100, Math.round(((st.total_media_mb || 0) / (30 * 1024)) * 100));
        $('quotaBar').style.width = `${Math.max(2, pct)}%`;
    } catch (_) {}
}

$('btnCaptureNow').addEventListener('click', async () => {
    await apiFetch(nodeUrl(state.nodeId, '/capture/capture_now'), { method: 'POST' });
    loadNodeStatus();
    if ($('tab-console').classList.contains('active')) loadConsole();
});
$('btnPauseResume').addEventListener('click', async () => {
    await apiFetch(nodeUrl(state.nodeId, state.paused ? '/capture/resume' : '/capture/pause'), { method: 'POST' });
    loadNodeStatus();
});
$('btnSuspend10').addEventListener('click', async () => {
    await apiFetch(nodeUrl(state.nodeId, '/capture/suspend'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ minutes: 10 }) });
    loadNodeStatus();
});
$('btnSuspend60').addEventListener('click', async () => {
    await apiFetch(nodeUrl(state.nodeId, '/capture/suspend'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ minutes: 60 }) });
    loadNodeStatus();
});

// TAB 0: FLEET WALL & ENROLLMENT
async function loadFleetNodes() {
    try {
        const res = await apiFetch('/api/v11/fleet/nodes');
        const d = await res.json();
        state.nodes = d.nodes || [];
        const sel = $('deviceScopeSelect');
        const prev = state.nodeId;
        sel.innerHTML = state.nodes.map(n => `<option value="${escapeHtml(n.node_id)}">${n.status === 'online' ? '●' : '○'} ${escapeHtml(n.node_name)} (${escapeHtml(n.node_id)})</option>`).join('');
        sel.value = state.nodes.some(n => n.node_id === prev) ? prev : 'local';

        const rel = d.relay || {};
        const tun = d.tunnel || {};
        if (rel.connected) {
            $('tunnelBadge').textContent = `RELAY (PERMANENT): ${rel.relay_wss_url || 'LIVE'}`;
            $('tunnelBadge').className = 'badge online';
        } else if (rel.configured) {
            $('tunnelBadge').textContent = `RELAY: RECONNECTING...`;
            $('tunnelBadge').className = 'badge offline';
        } else {
            const tunLabel = tun.mode === 'named' && tun.permanent
                ? 'TUNNEL (PERM)'
                : (tun.locator_url ? 'TUNNEL (AUTO-LOCATOR)' : 'TUNNEL (TEMP)');
            $('tunnelBadge').textContent = tun.running ? `${tunLabel}: ${tun.public_url || 'ACTIVE'}` : 'TUNNEL: OFF';
            $('tunnelBadge').className = `badge ${tun.running ? 'online' : ''}`;
        }

        $('fleetWallGrid').innerHTML = state.nodes.map(n => `
            <div class="fleet-card">
                <div class="row-between">
                    <strong>${escapeHtml(n.node_name)}</strong>
                    <span class="badge ${n.status === 'online' ? 'online' : 'offline'}">${n.status.toUpperCase()}</span>
                </div>
                <div class="muted">${escapeHtml(n.role)} | ${escapeHtml((n.git_commit || '').slice(0, 8) || 'local')}</div>
                <div class="muted">Active: ${escapeHtml(n.active_app || '--')}</div>
                <div class="row-gap">
                    <button class="btn primary small fleet-open-btn" data-nid="${escapeHtml(n.node_id)}">[OPEN_CONSOLE]</button>
                    <button class="btn secondary small fleet-kvm-btn" data-nid="${escapeHtml(n.node_id)}">[LIVE_KVM]</button>
                    <button class="btn secondary small fleet-ops-btn" data-nid="${escapeHtml(n.node_id)}">[ADMIN_OPS]</button>
                </div>
            </div>
        `).join('');

        document.querySelectorAll('.fleet-open-btn').forEach(b => b.addEventListener('click', () => { state.nodeId = b.dataset.nid; sel.value = state.nodeId; switchTab('console'); }));
        document.querySelectorAll('.fleet-kvm-btn').forEach(b => b.addEventListener('click', () => { state.nodeId = b.dataset.nid; sel.value = state.nodeId; switchTab('kvm'); }));
        document.querySelectorAll('.fleet-ops-btn').forEach(b => b.addEventListener('click', () => { state.nodeId = b.dataset.nid; sel.value = state.nodeId; switchTab('ops'); }));
    } catch (_) {}
}

$('fleetRefreshBtn').addEventListener('click', loadFleetNodes);
$('tunnelToggleBtn').addEventListener('click', async () => {
    const running = $('tunnelBadge').classList.contains('online');
    await apiFetch('/api/v11/fleet/tunnel', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ enable: !running }) });
    loadFleetNodes();
});

$('fleetSearchBtn').addEventListener('click', async () => {
    const q = $('fleetSearchInput').value.trim();
    if (!q) return;
    const res = await apiFetch(`/api/v11/fleet/search?q=${encodeURIComponent(q)}`);
    const d = await res.json();
    $('fleetSearchResultsWrap').classList.remove('hidden');
    $('fleetSearchTitle').textContent = `Cross-Fleet Results: ${d.total} matches (${d.elapsed_sec}s)`;
    $('fleetSearchResults').innerHTML = (d.results || []).map(item => `
        <div class="search-item">
            <img loading="lazy" src="${nodeUrl(item.node_id, `/image/${item.id}?thumb=1`)}" alt="#${item.id}">
            <div style="flex:1; min-width:0;">
                <div><span class="badge online">${escapeHtml(item.node_name)}</span> <strong>${escapeHtml(item.process_name)}</strong> — ${escapeHtml(item.title)}</div>
                <div class="muted">${escapeHtml((item.ocr_text || '').slice(0, 180))}</div>
            </div>
        </div>
    `).join('') || '<div class="muted">Zero matches across online fleet.</div>';
});
$('clearFleetSearchBtn').addEventListener('click', () => $('fleetSearchResultsWrap').classList.add('hidden'));

// Enrollment Modal
$('openEnrollBtn').addEventListener('click', async () => {
    $('enrollModal').classList.remove('hidden');
    await generateEnrollCmd();
});
$('closeEnrollBtn').addEventListener('click', () => $('enrollModal').classList.add('hidden'));
$('enrollBackdrop').addEventListener('click', () => $('enrollModal').classList.add('hidden'));
$('genEnrollBtn').addEventListener('click', generateEnrollCmd);
async function generateEnrollCmd() {
    const res = await apiFetch('/api/v11/fleet/enroll', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ public_hub_wss_url: $('enrollHubUrl').value.trim() }),
    });
    const d = await res.json();
    $('enrollKsaCmd').value = d.unattended_ksa_pc_cmd || '';
    $('enrollStdCmd').value = d.one_line_exe_cmd || d.standard_install_cmd || '';
    const un = $('enrollUninstallCmd');
    if (un) un.value = d.uninstall_cmd || '';
    const lx = $('enrollLinuxCmd');
    if (lx) lx.value = d.linux_install_cmd || '';
    const lxs = $('enrollLinuxSysCmd');
    if (lxs) lxs.value = d.linux_system_cmd || '';
    const lxu = $('enrollLinuxUninstallCmd');
    if (lxu) lxu.value = d.linux_uninstall_cmd || '';
}
document.querySelectorAll('.copy-btn').forEach(b => b.addEventListener('click', () => {
    const ta = $(b.dataset.target);
    if (ta) navigator.clipboard?.writeText(ta.value).catch(() => {});
}));

// TAB 1: CONSOLE & SPLIT INSPECTOR
async function loadConsole() {
    const p = new URLSearchParams({ limit: state.consoleLimit, offset: state.consolePage * state.consoleLimit });
    if ($('consoleProcFilter').value.trim()) p.set('process', $('consoleProcFilter').value.trim());
    if ($('consoleDateFilter').value) p.set('date', $('consoleDateFilter').value);
    const res = await apiFetch(nodeUrl(state.nodeId, `/frames?${p}`));
    const d = await res.json();
    state.consoleFrames = d.logs || [];
    state.consoleSel = Math.min(state.consoleSel, Math.max(0, state.consoleFrames.length - 1));
    $('consoleCount').textContent = `${d.total || 0} frames`;

    $('consoleTableBody').innerHTML = state.consoleFrames.map((f, i) => `
        <tr class="${i === state.consoleSel ? 'sel' : ''}" data-idx="${i}">
            <td>#${f.id}</td>
            <td class="muted">${new Date(f.timestamp * 1000).toLocaleTimeString()}</td>
            <td>${escapeHtml(f.process_name)}</td>
            <td title="${escapeHtml(f.title)}">${escapeHtml(f.title)}</td>
            <td class="muted">${f.repeat_count}×</td>
            <td>${f.ocr_status === 1 ? 'OK' : '--'}</td>
        </tr>
    `).join('');

    document.querySelectorAll('#consoleTableBody tr').forEach(tr => {
        tr.addEventListener('click', () => { state.consoleSel = Number(tr.dataset.idx); renderConsoleInspector(); });
        tr.addEventListener('dblclick', () => openShotModal(state.consoleFrames[Number(tr.dataset.idx)]));
    });
    renderConsoleInspector();
}

async function renderConsoleInspector() {
    document.querySelectorAll('#consoleTableBody tr').forEach((tr, i) => tr.classList.toggle('sel', i === state.consoleSel));
    const f = state.consoleFrames[state.consoleSel];
    if (!f) {
        $('inspImg').classList.add('hidden');
        $('inspEmpty').classList.remove('hidden');
        $('inspHeader').textContent = 'NO_SELECTION';
        $('inspOcrBox').textContent = 'No frames recorded.';
        return;
    }
    $('inspHeader').textContent = `#${f.id} // ${f.process_name}`;
    $('inspTime').textContent = new Date(f.timestamp * 1000).toLocaleTimeString();
    $('inspUrl').textContent = f.url || '';
    $('inspOcrBox').textContent = f.ocr_text || '[No OCR text yet]';
    if (f.filepath) {
        $('inspImg').src = nodeUrl(state.nodeId, `/image/${f.id}?thumb=1`);
        $('inspImg').classList.remove('hidden');
        $('inspEmpty').classList.add('hidden');
    } else {
        $('inspImg').classList.add('hidden');
        $('inspEmpty').classList.remove('hidden');
        $('inspEmpty').textContent = 'COLD_PRUNED (Metadata & FTS5 preserved)';
    }
    try {
        const bRes = await apiFetch(nodeUrl(state.nodeId, `/frames/${f.id}/ocr-boxes`));
        const bData = await bRes.json();
        mountOcrOverlay($('inspOcrLayer'), bData.boxes || [], {});
    } catch (_) {}
}

$('consoleFilterBtn').addEventListener('click', () => { state.consolePage = 0; loadConsole(); });
$('consoleResetBtn').addEventListener('click', () => { $('consoleProcFilter').value = ''; $('consoleDateFilter').value = ''; state.consolePage = 0; loadConsole(); });
$('consolePrevBtn').addEventListener('click', () => { if (state.consolePage > 0) { state.consolePage--; loadConsole(); } });
$('consoleNextBtn').addEventListener('click', () => { state.consolePage++; loadConsole(); });
$('inspOpenModalBtn').addEventListener('click', () => { if (state.consoleFrames[state.consoleSel]) openShotModal(state.consoleFrames[state.consoleSel]); });
$('inspOpenDvrBtn').addEventListener('click', () => { if (state.consoleFrames[state.consoleSel]) jumpDvrTo(state.consoleFrames[state.consoleSel].timestamp); });

// Fullscreen Screenshot + Live Text + Redact Modal
async function openShotModal(frame, query = '') {
    state.modalFrame = frame;
    state.modalQuery = query;
    state.modalRedact = false;
    $('modalRedactToggleBtn').textContent = '[REDACT_REGION: OFF]';
    $('shotModalTitle').textContent = `#${frame.id} // ${frame.process_name} — ${frame.title}`;
    $('shotModalMeta').textContent = new Date(frame.timestamp * 1000).toLocaleString();
    $('shotModalImg').src = nodeUrl(state.nodeId, `/image/${frame.id}`);
    $('shotModal').classList.remove('hidden');

    const bRes = await apiFetch(nodeUrl(state.nodeId, `/frames/${frame.id}/ocr-boxes`));
    const bData = await bRes.json();
    state.modalBoxes = bData.boxes || [];
    refreshModalOverlay();
}

function refreshModalOverlay() {
    mountOcrOverlay($('modalOcrLayer'), state.modalBoxes, {
        highlightQuery: state.modalQuery,
        redactMode: state.modalRedact,
        onCopyText: (txt) => { $('modalSelectionHint').textContent = `COPIED: "${txt.slice(0, 80)}"`; },
        onRedactRect: async (rect) => {
            if (!state.modalFrame || !confirm('Permanently black-out this region on disk and scrub OCR/FTS5?')) return;
            await apiFetch(nodeUrl(state.nodeId, `/frames/${state.modalFrame.id}/redact`), {
                method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(rect),
            });
            $('shotModalImg').src = `${nodeUrl(state.nodeId, `/image/${state.modalFrame.id}`)}?t=${Date.now()}`;
            const bRes = await apiFetch(nodeUrl(state.nodeId, `/frames/${state.modalFrame.id}/ocr-boxes`));
            state.modalBoxes = (await bRes.json()).boxes || [];
            refreshModalOverlay();
        },
    });
}
$('modalRedactToggleBtn').addEventListener('click', () => {
    state.modalRedact = !state.modalRedact;
    $('modalRedactToggleBtn').textContent = state.modalRedact ? '[REDACT_REGION: ON]' : '[REDACT_REGION: OFF]';
    refreshModalOverlay();
});
$('closeShotModalBtn').addEventListener('click', () => $('shotModal').classList.add('hidden'));
$('shotBackdrop').addEventListener('click', () => $('shotModal').classList.add('hidden'));
$('modalJumpDvrBtn').addEventListener('click', () => { $('shotModal').classList.add('hidden'); if (state.modalFrame) jumpDvrTo(state.modalFrame.timestamp); });

// TAB 2: DVR REPLAY & CANVAS HEATBAR
async function loadDvrRecent(targetTs = null) {
    const res = await apiFetch(nodeUrl(state.nodeId, '/frames?limit=250&offset=0'));
    const d = await res.json();
    state.dvrFrames = (d.logs || []).reverse();
    if (state.dvrFrames.length === 0) return;
    const t0 = state.dvrFrames[0].timestamp;
    const t1 = state.dvrFrames[state.dvrFrames.length - 1].end_ts || state.dvrFrames[state.dvrFrames.length - 1].timestamp + 5;
    const bRes = await apiFetch(nodeUrl(state.nodeId, `/dvr/buckets?start=${t0}&end=${t1}`));
    state.dvrBuckets = (await bRes.json()).buckets || [];
    $('dvrHeatbarSpan').textContent = `${new Date(t0 * 1000).toLocaleTimeString()} → ${new Date(t1 * 1000).toLocaleTimeString()}`;

    let idx = state.dvrFrames.length - 1;
    if (targetTs !== null) {
        let bestD = Infinity;
        state.dvrFrames.forEach((f, i) => { const diff = Math.abs(f.timestamp - targetTs); if (diff < bestD) { bestD = diff; idx = i; } });
    }
    selectDvrFrame(idx);
}

async function selectDvrFrame(idx) {
    if (!state.dvrFrames.length) return;
    state.dvrIdx = Math.max(0, Math.min(state.dvrFrames.length - 1, idx));
    const f = state.dvrFrames[state.dvrIdx];
    $('dvrPosLabel').textContent = `${state.dvrIdx + 1} / ${state.dvrFrames.length}`;
    $('dvrHudPill').textContent = `#${f.id} | ${new Date(f.timestamp * 1000).toLocaleTimeString()} | ${f.process_name} — ${f.title}`;
    $('dvrImg').src = nodeUrl(state.nodeId, `/image/${f.id}`);
    renderDualTrackHeatbar($('dvrHeatbarCanvas'), state.dvrFrames, state.dvrBuckets, state.dvrIdx, selectDvrFrame);

    if ($('dvrTrailToggle').checked) {
        const oRes = await apiFetch(nodeUrl(state.nodeId, `/dvr/overlay?start=${f.timestamp - 5}&end=${(f.end_ts || f.timestamp) + 2}`));
        state.dvrOverlay = await oRes.json();
        const kText = (state.dvrOverlay.keystrokes || []).map(k => k.text).join(' ').trim();
        $('dvrKeysSub').textContent = kText;
        $('dvrKeysSub').classList.toggle('hidden', !kText);
    } else {
        state.dvrOverlay = null;
        $('dvrKeysSub').classList.add('hidden');
    }
    $('dvrImg').onload = () => renderDvrMouseOverlay($('dvrOverlayCanvas'), $('dvrImg'), state.dvrOverlay, $('dvrTrailToggle').checked);
}

function stopDvrPlay() { if (state.dvrTimer) { clearInterval(state.dvrTimer); state.dvrTimer = null; } $('dvrPlayBtn').textContent = '[▶ PLAY]'; }
function jumpDvrTo(ts) { switchTab('dvr'); loadDvrRecent(ts); }
$('dvrLoadRecentBtn').addEventListener('click', () => loadDvrRecent());
$('dvrPrevBtn').addEventListener('click', () => selectDvrFrame(state.dvrIdx - 1));
$('dvrNextBtn').addEventListener('click', () => selectDvrFrame(state.dvrIdx + 1));
$('dvrPlayBtn').addEventListener('click', () => {
    if (state.dvrTimer) { stopDvrPlay(); return; }
    const fps = Number($('dvrFpsSelect').value || 5);
    $('dvrPlayBtn').textContent = '[⏸ PAUSE]';
    state.dvrTimer = setInterval(() => {
        if (state.dvrIdx < state.dvrFrames.length - 1) selectDvrFrame(state.dvrIdx + 1);
        else selectDvrFrame(0);
    }, 1000 / fps);
});
$('dvrExportMp4Btn').addEventListener('click', () => {
    if (!state.dvrFrames.length) return;
    const s = state.dvrFrames[0].timestamp - 1;
    const e = (state.dvrFrames[state.dvrFrames.length - 1].end_ts || state.dvrFrames[state.dvrFrames.length - 1].timestamp) + 1;
    window.open(`/api/v11/nodes/local/export/video?start=${s}&end=${e}&fps=${$('dvrFpsSelect').value}`, '_blank');
});

// TAB 3: SESSIONS TIMELINE
async function loadSessions(useDate) {
    const q = useDate && $('sessionsDateInput').value ? `date=${encodeURIComponent($('sessionsDateInput').value)}` : 'hours=24';
    const res = await apiFetch(nodeUrl(state.nodeId, `/timeline?${q}`));
    const blocks = (await res.json()).timeline || [];
    $('sessionsList').innerHTML = blocks.map(b => `
        <div class="row-between" style="padding:6px 8px; border-bottom:1px solid var(--border);">
            <div><strong style="color:${b.is_afk ? 'var(--muted)' : 'var(--accent)'}">${escapeHtml(b.app)}</strong> — ${escapeHtml(b.title)} ${b.url ? `<span class="muted">(${escapeHtml(b.url)})</span>` : ''}</div>
            <div class="muted">${new Date(b.start * 1000).toLocaleTimeString()} • ${formatDuration(b.duration)}</div>
        </div>
    `).join('') || '<div class="muted" style="padding:12px;">No sessions recorded.</div>';
}
$('sessionsLoadDateBtn').addEventListener('click', () => loadSessions(true));
$('sessionsLast24Btn').addEventListener('click', () => loadSessions(false));

// TAB 4: INPUT & HEATMAPS
async function loadInputHeatmaps() {
    const [kbRes, mRes] = await Promise.all([
        apiFetch(nodeUrl(state.nodeId, '/heatmaps/keyboard')),
        apiFetch(nodeUrl(state.nodeId, '/heatmaps/mouse')),
    ]);
    const kb = await kbRes.json();
    const mm = await mRes.json();
    state.mouseHeatmapData = mm;
    $('inputStatsSummary').textContent = `Keys: ${kb.total_keys || 0} | Clicks: ${mm.total_clicks || 0} | Moves: ${mm.total_moves || 0} | Scrolls: ${mm.total_scrolls || 0}`;
    renderKeyboardHeatmap($('keyboardHeatmapWrap'), kb.key_counts);
    renderMouseHeatmap($('mouseHeatmapCanvas'), mm, $('mouseMapMode').value);

    const apps = kb.top_typing_apps || [];
    const maxK = apps[0]?.keys || 1;
    $('topTypingAppsList').innerHTML = apps.map(a => `
        <div>
            <div class="row-between"><span>${escapeHtml(a.process_name)}</span><span class="muted">${a.keys} keys</span></div>
            <div class="bar-track"><div class="bar-fill" style="width:${Math.max(4, Math.round((a.keys / maxK) * 100))}%"></div></div>
        </div>
    `).join('') || '<div class="muted">No typing data yet.</div>';
}
$('inputRefreshBtn').addEventListener('click', loadInputHeatmaps);
$('mouseMapMode').addEventListener('change', () => renderMouseHeatmap($('mouseHeatmapCanvas'), state.mouseHeatmapData, $('mouseMapMode').value));

// TAB 5: FTS5 SEARCH
$('searchRunBtn').addEventListener('click', async () => {
    const q = $('searchQueryInput').value.trim();
    if (!q) return;
    const mode = $('searchModeSelect').value;
    const p = new URLSearchParams({ q, mode });
    if ($('searchStartDate').value) p.set('start', new Date(`${$('searchStartDate').value}T00:00:00`).getTime() / 1000);
    if ($('searchEndDate').value) p.set('end', new Date(`${$('searchEndDate').value}T23:59:59`).getTime() / 1000);
    const res = await apiFetch(nodeUrl(state.nodeId, `/search?${p}`));
    const d = await res.json();
    $('searchStatsLabel').textContent = `${d.total || 0} matches (${d.time_sec || 0}s)`;
    const list = $('searchResultsList');
    if (mode === 'keystrokes') {
        list.innerHTML = (d.results || []).map(r => `
            <div class="panel" style="padding:8px;">
                <div><strong>${escapeHtml(r.process_name)}</strong> — ${escapeHtml(r.window_title)} <span class="muted">${new Date(r.start_ts * 1000).toLocaleString()}</span></div>
                <pre class="ocr-box" style="margin-top:4px;">${escapeHtml(r.text_content)}</pre>
            </div>
        `).join('') || '<div class="muted">No keystroke matches.</div>';
        return;
    }
    list.innerHTML = (d.results || []).map((f, i) => `
        <div class="search-item" data-i="${i}">
            <img loading="lazy" src="${nodeUrl(state.nodeId, `/image/${f.id}?thumb=1`)}" alt="#${f.id}">
            <div style="flex:1; min-width:0;">
                <div><strong>#${f.id} ${escapeHtml(f.process_name)}</strong> — ${escapeHtml(f.title)}</div>
                <div class="muted">${escapeHtml((f.ocr_text || '').slice(0, 200))}</div>
            </div>
            <button class="btn primary small sr-open">[LIVE TEXT]</button>
        </div>
    `).join('') || '<div class="muted">No frame matches.</div>';
    list.querySelectorAll('.search-item').forEach(el => {
        const f = d.results[Number(el.dataset.i)];
        el.querySelector('img').addEventListener('click', () => openShotModal(f, q));
        el.querySelector('.sr-open').addEventListener('click', () => openShotModal(f, q));
    });
});

// TAB 6: LIVE KVM
function stopKvmStream() { if (state.kvmTimer) { clearInterval(state.kvmTimer); state.kvmTimer = null; } $('kvmStatusPill').textContent = 'STOPPED'; }
async function grabKvmFrame(force = false) {
    try {
        const res = await apiFetch(nodeUrl(state.nodeId, `/peek?monitor_id=${$('kvmMonitorSelect').value}&force_full=${force ? 1 : 0}`));
        const d = await res.json();
        if (!d.ok) { $('kvmStatusPill').textContent = d.error || 'PEEK ERROR'; return; }
        if (!d.unchanged && d.webp_b64) {
            $('kvmImg').src = `data:image/webp;base64,${d.webp_b64}`;
            $('kvmStatusPill').textContent = `LIVE ${d.stream_width}x${d.stream_height} (${formatBytes(d.byte_size)})`;
        }
    } catch (e) { $('kvmStatusPill').textContent = 'DISCONNECTED'; }
}
$('kvmStartBtn').addEventListener('click', () => {
    stopKvmStream();
    grabKvmFrame(true);
    state.kvmTimer = setInterval(() => grabKvmFrame(false), 1000 / Number($('kvmFpsSelect').value || 2));
});
$('kvmStopBtn').addEventListener('click', stopKvmStream);

$('kvmImg').addEventListener('click', async (e) => {
    if (!$('kvmInputEnabled').checked) return;
    const r = e.target.getBoundingClientRect();
    await apiFetch(nodeUrl(state.nodeId, '/kvm/input'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({
            type: 'mouse_click', button: 'left',
            monitor_id: Number($('kvmMonitorSelect').value),
            x_norm: (e.clientX - r.left) / Math.max(1, r.width),
            y_norm: (e.clientY - r.top) / Math.max(1, r.height),
        }),
    });
});
document.querySelectorAll('.kvm-hotkey').forEach(b => b.addEventListener('click', async () => {
    await apiFetch(nodeUrl(state.nodeId, '/kvm/input'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ type: 'hotkey', keys: b.dataset.keys.split(',') }),
    });
}));

$('kvmUploadBtn').addEventListener('click', async () => {
    const file = $('kvmUploadFile').files?.[0];
    if (!file) return;
    const buf = await file.arrayBuffer();
    const b64 = btoa(String.fromCharCode(...new Uint8Array(buf)));
    const res = await apiFetch(nodeUrl(state.nodeId, '/files/upload'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ filename: file.name, data_b64: b64 }),
    });
    const d = await res.json();
    $('kvmFileMsg').textContent = d.ok ? `Uploaded: ${d.path} (${formatBytes(d.byte_size)})` : (d.error || 'Upload failed');
});
$('kvmDownloadBtn').addEventListener('click', async () => {
    const p = $('kvmDownloadPath').value.trim();
    if (!p) return;
    const res = await apiFetch(nodeUrl(state.nodeId, `/files/download?path=${encodeURIComponent(p)}`));
    const d = await res.json();
    if (!d.ok) { $('kvmFileMsg').textContent = d.error || 'Download failed'; return; }
    const link = document.createElement('a');
    link.href = `data:application/octet-stream;base64,${d.data_b64}`;
    link.download = d.filename;
    link.click();
});

// TAB 7: ADMIN OPS, SHELL, PROCESSES, POWER & GIT ROLLBACK
async function loadQuickActions() {
    const res = await apiFetch(nodeUrl(state.nodeId, '/shell/quick_actions'));
    const actions = (await res.json()).actions || {};
    $('quickActionsBar').innerHTML = Object.entries(actions).map(([k, a]) =>
        `<button class="btn secondary tiny qa-btn" data-key="${escapeHtml(k)}">${escapeHtml(a.label)}</button>`
    ).join('');
    document.querySelectorAll('.qa-btn').forEach(b => b.addEventListener('click', () => {
        const a = actions[b.dataset.key];
        $('shellTypeSelect').value = a.shell;
        $('shellCmdInput').value = a.command;
    }));
}

$('shellExecBtn').addEventListener('click', async () => {
    const cmd = $('shellCmdInput').value.trim();
    if (!cmd) return;
    $('shellMeta').textContent = 'Running...';
    const res = await apiFetch(nodeUrl(state.nodeId, '/shell/exec'), {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ command: cmd, shell: $('shellTypeSelect').value }),
    });
    const d = await res.json();
    $('shellMeta').textContent = `exit=${d.exit_code} (${d.duration_ms}ms)`;
    $('shellOutput').textContent = `${d.stdout || ''}${d.stderr ? `\n[STDERR]\n${d.stderr}` : ''}` || '(no output)';
});

document.querySelectorAll('.power-btn').forEach(b => b.addEventListener('click', async () => {
    const act = b.dataset.action;
    if (!confirm(`Execute "${act}" on node "${state.nodeId}"?`)) return;
    const res = await apiFetch(nodeUrl(state.nodeId, `/power/${act}`), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: '{}' });
    const d = await res.json();
    $('powerStatusMsg').textContent = d.ok ? `Executed ${act}` : (d.error || 'Failed');
}));

async function loadProcesses() {
    const res = await apiFetch(nodeUrl(state.nodeId, '/processes?limit=50'));
    const procs = (await res.json()).processes || [];
    $('procTableBody').innerHTML = procs.map(p => `
        <tr>
            <td>${p.pid}</td>
            <td>${escapeHtml(p.name)}</td>
            <td>${p.cpu_pct}</td>
            <td>${p.memory_mb}</td>
            <td>${p.protected ? '<span class="muted">PROTECTED</span>' : `<button class="btn danger-outline tiny kill-btn" data-pid="${p.pid}">KILL</button>`}</td>
        </tr>
    `).join('');
    document.querySelectorAll('.kill-btn').forEach(b => b.addEventListener('click', async () => {
        if (!confirm(`Terminate PID ${b.dataset.pid}?`)) return;
        await apiFetch(nodeUrl(state.nodeId, `/processes/${b.dataset.pid}/kill`), { method: 'POST' });
        loadProcesses();
    }));
}
$('procRefreshBtn').addEventListener('click', loadProcesses);

async function loadGitHistory() {
    const res = await apiFetch(nodeUrl(state.nodeId, '/git/history?limit=15'));
    const d = await res.json();
    const cur = d.current_commit || '';
    $('gitHistoryWrap').innerHTML = (d.history || []).map(c => `
        <div class="row-between" style="padding:4px 6px; border-bottom:1px solid var(--border); font-size:11px;">
            <span title="${escapeHtml(c.commit)}"><strong>${escapeHtml(c.short)}</strong> ${escapeHtml(c.subject.slice(0, 42))}</span>
            ${c.commit === cur ? '<span class="badge online">ACTIVE</span>' : `<button class="btn accent tiny ota-btn" data-ref="${escapeHtml(c.commit)}">[REVERT]</button>`}
        </div>
    `).join('') || '<div class="muted">No git history.</div>';
    document.querySelectorAll('.ota-btn').forEach(b => b.addEventListener('click', async () => {
        if (!confirm(`Switch node "${state.nodeId}" to commit ${b.dataset.ref.slice(0, 8)} (auto-rollbacks if health check fails)?`)) return;
        await apiFetch(nodeUrl(state.nodeId, '/ota/apply'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ target_ref: b.dataset.ref, fetch_remote: false }) });
        loadGitHistory();
    }));
}
$('gitRefreshBtn').addEventListener('click', loadGitHistory);

// TAB 8: QUOTA, BACKUP & CONFIG
$('enforceQuotaBtn').addEventListener('click', async () => {
    const res = await apiFetch(nodeUrl(state.nodeId, '/quota/enforce'), { method: 'POST' });
    const d = await res.json();
    $('quotaStatsBox').textContent = `Cleaned! Downsampled: ${d.downsampled} | Pruned: ${d.pruned} | Reclaimed: ${formatBytes(d.reclaimed_bytes)}`;
    loadNodeStatus();
});
$('zipDownloadBtn').addEventListener('click', () => {
    window.open(`/api/v11/nodes/local/export/zip?start_date=${$('zipStartDate').value}&end_date=${$('zipEndDate').value}&include_db=true`, '_blank');
});

let loadedConfig = {};
async function loadNodeConfig() {
    const res = await apiFetch(nodeUrl(state.nodeId, '/config'));
    loadedConfig = (await res.json()).config || {};
    $('cfgFormGrid').innerHTML = Object.entries(loadedConfig).filter(([k, v]) => typeof v === 'object' && k !== 'secret_flags').map(([sec, obj]) => {
        const fields = Object.entries(obj).map(([k, v]) => {
            if (typeof v === 'boolean') return `<label class="chk"><input type="checkbox" data-key="${sec}.${k}" ${v ? 'checked' : ''}> ${escapeHtml(k)}</label>`;
            if (typeof v === 'number') return `<div class="form-group"><label>${escapeHtml(k)}</label><input type="number" step="any" data-key="${sec}.${k}" value="${v}"></div>`;
            if (typeof v === 'string') return `<div class="form-group"><label>${escapeHtml(k)}</label><input type="text" data-key="${sec}.${k}" value="${escapeHtml(v)}"></div>`;
            return '';
        }).join('');
        return `<div class="cfg-section"><h4>${escapeHtml(sec)}</h4>${fields}</div>`;
    }).join('');
}
$('saveCfgBtn').addEventListener('click', async () => {
    const patch = {};
    $('cfgFormGrid').querySelectorAll('input[data-key]').forEach(inp => {
        if (inp.type === 'checkbox') patch[inp.dataset.key] = inp.checked;
        else if (inp.type === 'number') patch[inp.dataset.key] = Number(inp.value);
        else if (inp.value !== '********') patch[inp.dataset.key] = inp.value;
    });
    const res = await apiFetch(nodeUrl(state.nodeId, '/config'), { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(patch) });
    if (res.ok) {
        $('cfgSaveMsg').classList.remove('hidden');
        setTimeout(() => $('cfgSaveMsg').classList.add('hidden'), 2500);
        loadNodeStatus();
    }
});

// Keyboard shortcuts
document.addEventListener('keydown', (e) => {
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(document.activeElement?.tagName)) return;
    if (e.key === 'Escape') { $('shotModal').classList.add('hidden'); $('enrollModal').classList.add('hidden'); }
    if ($('tab-console').classList.contains('active')) {
        if (e.key === 'ArrowDown' || e.key === 'j') { state.consoleSel = Math.min(state.consoleFrames.length - 1, state.consoleSel + 1); renderConsoleInspector(); }
        if (e.key === 'ArrowUp' || e.key === 'k') { state.consoleSel = Math.max(0, state.consoleSel - 1); renderConsoleInspector(); }
    }
});

// Boot
(async () => {
    await refreshAuthStatus();
    await loadFleetNodes();
    await loadNodeStatus();
    connectWS();
})();
