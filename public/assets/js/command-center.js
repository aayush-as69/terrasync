/* CivicSync Municipal Command Center Controller */
(function () {
  const CS = window.CivicSync;
  CS.initDemoBar('demo-banner-host');

  let currentStaff = null;
  let kpiData = null;
  let workOrders = [];
  let selectedWoId = null;
  let opsMiniMap = null;
  let opsMiniMarker = null;
  let geoMap = null;
  let geoClusterLayer = null;
  let geoHeatLayer = null;
  let geoAssetsLayer = null;

  function switchView(view) {
    document.querySelectorAll('.nav-item').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
    document.querySelectorAll('.cmd-view').forEach((v) => v.classList.toggle('active', v.id === 'view-' + view));
    if (view === 'workspace') {
      loadWorkOrders();
      setTimeout(() => { if (opsMiniMap) opsMiniMap.invalidateSize(); }, 60);
    }
    if (view === 'geospatial') setTimeout(loadGeospatial, 60);
    if (view === 'ai-trust') loadAiTrustCenter();
    if (view === 'pulse') loadCityPulseAndRisk();
    if (view === 'assets') loadAssetsAndMaint();
    if (view === 'workforce') loadWorkforceAndBroadcasts();
    if (view === 'audit') loadAuditLog();
    if (view === 'settings') loadSettings();
  }

  document.querySelectorAll('.nav-item').forEach((b) => b.addEventListener('click', () => switchView(b.dataset.view)));
  document.getElementById('btn-toggle-sidebar').addEventListener('click', () => {
    document.getElementById('cmd-layout').classList.toggle('collapsed');
  });

  CS.initCommandPalette([
    { title: 'Command Overview', subtitle: 'City-wide KPIs & escalations', code: 'VIEW', onSelect: () => switchView('overview') },
    { title: 'Operations Workspace', subtitle: 'Split-panel queue & inspector', code: 'VIEW', onSelect: () => switchView('workspace') },
    { title: 'Geospatial Intelligence', subtitle: '8 map modes, heatmaps & clusters', code: 'MAP', onSelect: () => switchView('geospatial') },
    { title: 'AI Trust Center', subtitle: 'Gemini decisions & override logs', code: 'AI', onSelect: () => switchView('ai-trust') },
    { title: 'CivicSync Copilot', subtitle: 'Ask grounded operational questions', code: 'AI', onSelect: () => switchView('copilot') },
    { title: 'Assets & Maintenance', subtitle: 'Asset registry & schedules', code: 'OPS', onSelect: () => switchView('assets') },
    { title: 'City Pulse & Risk', subtitle: 'Composite health & hotspots', code: 'DATA', onSelect: () => switchView('pulse') },
  ]);

  /* ---------------- 01. Overview & Drill-Down ---------------- */
  async function loadOverview() {
    try {
      const [me, kpis, wards, depts] = await Promise.all([
        CS.apiFetch('/api/staff/me'),
        CS.apiFetch('/api/staff/dashboard-kpis'),
        CS.apiFetch('/api/wards'),
        CS.apiFetch('/api/departments'),
      ]);
      currentStaff = me;
      document.getElementById('staff-role-sub').textContent = `${me.full_name} · ${me.role} · ${me.dept_name || 'All Depts'}`;

      const wSel = document.getElementById('f-ward');
      const bcSel = document.getElementById('bc-ward');
      const wOpts = wards.map((w) => `<option value="${w.ward_id}">${CS.escapeHtml(w.ward_name)}</option>`).join('');
      wSel.innerHTML = '<option value="">All Wards</option>' + wOpts;
      bcSel.innerHTML = '<option value="">City-wide</option>' + wOpts;
      document.getElementById('f-dept').innerHTML = '<option value="">All Departments</option>' +
        depts.map((d) => `<option value="${d.dept_id}">${CS.escapeHtml(d.dept_name)}</option>`).join('');

      kpiData = kpis;
      const wo = kpis.work_orders || {};
      const t = kpis.totals || {};
      document.getElementById('ov-kpis').innerHTML = `
        <div class="panel kpi-box"><div class="val">${wo.open_wo ?? 0}</div><div class="lbl">Open Work Orders</div></div>
        <div class="panel kpi-box crit"><div class="val">${wo.critical_wo ?? 0}</div><div class="lbl">Critical / High</div></div>
        <div class="panel kpi-box crit"><div class="val">${wo.overdue_wo ?? 0}</div><div class="lbl">SLA Breached</div></div>
        <div class="panel kpi-box warn"><div class="val">${wo.unassigned_wo ?? 0}</div><div class="lbl">Unassigned WOs</div></div>
        <div class="panel kpi-box ok"><div class="val">${kpis.workforce?.available_workers ?? 0}</div><div class="lbl">Available Crew</div></div>
        <div class="panel kpi-box ok"><div class="val">${t.sla_performance_pct != null ? t.sla_performance_pct + '%' : '—'}</div><div class="lbl">SLA Compliance</div></div>`;

      const escs = kpis.escalations || [];
      document.getElementById('ov-esc-count').textContent = escs.length;
      document.getElementById('ov-escalations').innerHTML = escs.map((e) => `
        <div style="padding:8px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;gap:8px;align-items:center;">
          <div>
            <strong class="mono" style="font-size:12px;">${CS.escapeHtml(e.work_order_code)} · L${e.level}</strong>
            <div style="font-size:12.5px;">${CS.escapeHtml(e.title)}</div>
            <div style="font-size:11.5px;color:var(--crit-ink);">${CS.escapeHtml(e.reason)} → ${CS.escapeHtml(e.escalated_to_name || e.escalated_to_role)}</div>
          </div>
          <button type="button" class="btn btn-outline btn-sm" data-jump-wo="${e.work_order_id}">Inspect</button>
        </div>`).join('') || '<div style="color:var(--ink-muted);font-size:13px;">No open SLA escalations.</div>';
      document.querySelectorAll('[data-jump-wo]').forEach((b) => b.addEventListener('click', () => {
        selectedWoId = Number(b.dataset.jumpWo);
        switchView('workspace');
      }));

      document.getElementById('ov-wards').innerHTML = (kpis.wards || []).map((w) => `
        <tr style="cursor:pointer;" data-drill-ward="${w.ward_id}" data-drill-name="${CS.escapeHtml(w.ward_name)}">
          <td><strong>${CS.escapeHtml(w.ward_name)}</strong></td>
          <td class="mono">${(w.total_issues || 0) - (w.resolved || 0)}</td>
          <td class="mono">${w.resolved || 0}</td>
          <td class="mono">${w.sla_performance_pct != null ? w.sla_performance_pct + '%' : '—'}</td>
        </tr>`).join('');
      document.querySelectorAll('[data-drill-ward]').forEach((tr) => tr.addEventListener('click', () => {
        document.getElementById('f-ward').value = tr.dataset.drillWard;
        document.getElementById('drilldown-breadcrumb').textContent = `Scope: City → ${tr.dataset.drillName}`;
        switchView('workspace');
      }));

      document.getElementById('ov-depts').innerHTML = (kpis.departments || []).map((d) => `
        <tr style="cursor:pointer;" data-drill-dept="${d.dept_id}">
          <td><strong>${CS.escapeHtml(d.dept_name)}</strong></td>
          <td class="mono">${d.total_issues || 0}</td>
          <td class="mono">${d.reported || 0}</td>
          <td class="mono">${d.in_progress || 0}</td>
          <td class="mono">${d.resolved || 0}</td>
          <td class="mono">${d.verified || 0}</td>
        </tr>`).join('');
      document.querySelectorAll('[data-drill-dept]').forEach((tr) => tr.addEventListener('click', () => {
        document.getElementById('f-dept').value = tr.dataset.drillDept;
        switchView('workspace');
      }));
    } catch (err) {
      if (err.status === 401) location.href = '/staff/login';
      else CS.toast(err.message, 'err');
    }
  }

  /* ---------------- 02. Split-Panel Operations Workspace ---------------- */
  async function loadSavedFilters() {
    try {
      const list = await CS.apiFetch('/api/staff/filters');
      const sel = document.getElementById('saved-filters-select');
      sel.innerHTML = '<option value="">Saved Presets...</option>' + list.map((f) => `<option value="${f.filter_id}">${CS.escapeHtml(f.name)}</option>`).join('');
      sel.onchange = () => {
        const f = list.find((x) => String(x.filter_id) === sel.value);
        if (!f || !f.filters) return;
        document.getElementById('f-q').value = f.filters.q || '';
        document.getElementById('f-ward').value = f.filters.ward_id || '';
        document.getElementById('f-dept').value = f.filters.dept_id || '';
        document.getElementById('f-status').value = f.filters.status || '';
        document.getElementById('f-priority').value = f.filters.priority || '';
        document.getElementById('f-sla').value = f.filters.sla_status || '';
        document.getElementById('f-review').checked = !!f.filters.needs_review;
        loadWorkOrders();
      };
    } catch (_) {}
  }

  document.getElementById('btn-save-filter').addEventListener('click', async () => {
    const name = prompt('Name this filter preset:');
    if (!name) return;
    await CS.apiFetch('/api/staff/filters', {
      method: 'POST',
      body: JSON.stringify({
        name,
        filters: {
          q: document.getElementById('f-q').value,
          ward_id: document.getElementById('f-ward').value,
          dept_id: document.getElementById('f-dept').value,
          status: document.getElementById('f-status').value,
          priority: document.getElementById('f-priority').value,
          sla_status: document.getElementById('f-sla').value,
          needs_review: document.getElementById('f-review').checked,
        }
      })
    });
    CS.toast('Filter preset saved');
    loadSavedFilters();
  });

  async function loadWorkOrders() {
    const params = new URLSearchParams();
    const q = document.getElementById('f-q').value.trim();
    const ward = document.getElementById('f-ward').value;
    const dept = document.getElementById('f-dept').value;
    const st = document.getElementById('f-status').value;
    const pri = document.getElementById('f-priority').value;
    const sla = document.getElementById('f-sla').value;
    const rev = document.getElementById('f-review').checked;
    if (q) params.set('q', q);
    if (ward) params.set('ward_id', ward);
    if (dept) params.set('dept_id', dept);
    if (st) params.set('status', st);
    if (pri) params.set('priority', pri);
    if (sla) params.set('sla_status', sla);
    if (rev) params.set('needs_review', 'true');

    const res = await CS.apiFetch('/api/staff/work-orders?' + params.toString());
    workOrders = res.items || [];
    document.getElementById('wo-queue-count').textContent = `${workOrders.length} work orders`;
    document.getElementById('wo-table-body').innerHTML = workOrders.map((w) => `
      <tr class="${w.work_order_id === selectedWoId ? 'selected' : ''}" data-wo-id="${w.work_order_id}" style="cursor:pointer;">
        <td>
          <div style="font-weight:600;">${CS.escapeHtml(w.title)}</div>
          <div class="mono" style="font-size:11px;color:var(--ink-muted);">${CS.escapeHtml(w.work_order_code)} · ${CS.escapeHtml(w.issue_code || '')} ${w.ai_needs_review ? '· ⚠ Review' : ''}</div>
        </td>
        <td><div style="font-size:12px;">${CS.escapeHtml(w.ward_name || '—')}</div><div style="font-size:11px;color:var(--ink-muted);">${CS.escapeHtml(w.dept_name || '—')}</div></td>
        <td>${CS.statusPill(w.priority)}</td>
        <td>${CS.statusPill(w.status)}</td>
        <td>${w.sla ? CS.statusPill(w.sla.key) : '—'}</td>
        <td style="font-size:12px;">${CS.escapeHtml(w.assigned_worker_name || 'Unassigned')}</td>
      </tr>`).join('') || '<tr><td colspan="6" style="text-align:center;color:var(--ink-muted);padding:20px;">No matching work orders.</td></tr>';

    document.querySelectorAll('#wo-table-body tr[data-wo-id]').forEach((tr) => tr.addEventListener('click', () => {
      selectedWoId = Number(tr.dataset.woId);
      document.querySelectorAll('#wo-table-body tr').forEach((r) => r.classList.toggle('selected', r === tr));
      inspectWorkOrder(selectedWoId);
    }));

    if (selectedWoId && workOrders.some((w) => w.work_order_id === selectedWoId)) {
      inspectWorkOrder(selectedWoId);
    } else if (workOrders.length && !selectedWoId) {
      selectedWoId = workOrders[0].work_order_id;
      inspectWorkOrder(selectedWoId);
    }
  }
  document.getElementById('btn-apply-filters').addEventListener('click', loadWorkOrders);

  async function inspectWorkOrder(woId) {
    const body = document.getElementById('insp-body');
    body.innerHTML = '<div class="skeleton"></div>';
    try {
      const wo = await CS.apiFetch(`/api/staff/work-orders/${woId}`);
      document.getElementById('insp-title').textContent = wo.title;
      document.getElementById('insp-code').textContent = `${wo.work_order_code} · ${wo.issue_code || ''}`;

      if (typeof L !== 'undefined') {
        if (!opsMiniMap) {
          opsMiniMap = L.map('ops-mini-map').setView([28.6229, 77.3640], 13);
          L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OSM' }).addTo(opsMiniMap);
        }
        opsMiniMap.invalidateSize();
        if (wo.latitude && wo.longitude) {
          const ll = [Number(wo.latitude), Number(wo.longitude)];
          if (opsMiniMarker) opsMiniMarker.setLatLng(ll);
          else opsMiniMarker = L.marker(ll).addTo(opsMiniMap);
          opsMiniMap.setView(ll, 15);
        }
      }

      const recs = wo.worker_recommendations || [];
      const recOpts = `<option value="">Unassigned</option>` + recs.map((r) =>
        `<option value="${r.staff_id}" ${wo.assigned_staff_id === r.staff_id ? 'selected' : ''}>${CS.escapeHtml(r.full_name)} (Score ${r.match_score} · ${CS.escapeHtml(r.explanation)})</option>`
      ).join('');

      const evHtml = (wo.evidence || []).map((e) => `
        <div class="ba-pane"><div class="ba-label">${CS.escapeHtml(e.evidence_stage)}</div><img src="${CS.escapeHtml(e.media_url)}" alt="${CS.escapeHtml(e.caption || 'Evidence')}"></div>`
      ).join('');

      const aiHtml = (wo.ai_decisions || []).slice(0, 2).map((d) => `
        <div class="panel panel-pad" style="background:var(--bg-subtle);margin-bottom:8px;font-size:12px;">
          <div style="display:flex;justify-content:space-between;">
            <strong>AI Decision (${CS.escapeHtml(d.task_type)})</strong>
            <span class="mono">${CS.escapeHtml(d.model_used || 'fallback')} · ${d.latency_ms ?? 0}ms</span>
          </div>
          <div style="color:var(--ink-soft);margin-top:4px;">Status: ${CS.escapeHtml(d.status)} · Validated: ${d.validation_passed ? 'Yes' : 'No'} · Human Override: ${d.human_override ? 'Yes' : 'No'}</div>
          ${d.output_json ? `<pre class="mono" style="font-size:11px;white-space:pre-wrap;margin:6px 0 0;">${CS.escapeHtml(d.output_json)}</pre>` : ''}
        </div>`).join('');

      body.innerHTML = `
        <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;">
          ${CS.statusPill(wo.status)} ${CS.statusPill(wo.priority)} ${wo.sla ? CS.statusPill(wo.sla.key) : ''}
          <span class="mono" style="font-size:11.5px;color:var(--ink-muted);">SLA remaining: ${wo.sla?.remaining_hours ?? '—'}h</span>
        </div>
        <p style="font-size:13px;color:var(--ink-soft);margin:0 0 12px;">${CS.escapeHtml(wo.description)}</p>

        <div class="panel panel-pad" style="margin-bottom:12px;">
          <h3 style="font-size:13px;margin-bottom:8px;">Assignment &amp; State Transition</h3>
          <div class="field">
            <label>Recommended Workers (Dept, Workload, Skills, Proximity)</label>
            <select id="insp-assign-sel" class="select">${recOpts}</select>
          </div>
          <div style="display:flex;gap:8px;margin-bottom:8px;">
            <select id="insp-status-sel" class="select">
              <option value="">Keep status (${CS.escapeHtml(wo.status)})</option>
              <option>Under Review</option><option>Accepted</option><option>Assigned</option>
              <option>In Progress</option><option>Awaiting Verification</option>
              <option>Blocked</option><option>Escalated</option><option>Duplicate</option><option>Rejected</option>
            </select>
            <button type="button" class="btn btn-primary btn-sm" id="btn-insp-save">Apply Update</button>
          </div>
          <input id="insp-note" class="input" placeholder="Audit / internal operational note...">
        </div>

        <div class="panel panel-pad" style="margin-bottom:12px;">
          <h3 style="font-size:13px;margin-bottom:8px;">SLA Controls (Audited)</h3>
          <div style="display:flex;gap:6px;flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" data-sla-act="pause">Pause SLA</button>
            <button type="button" class="btn btn-outline btn-sm" data-sla-act="resume">Resume SLA</button>
            <button type="button" class="btn btn-outline btn-sm" data-sla-act="extend">Extend +24h</button>
          </div>
        </div>

        ${evHtml ? `<div style="margin-bottom:12px;"><h3 style="font-size:13px;margin-bottom:6px;">Evidence Viewer</h3><div class="ba-compare">${evHtml}</div></div>` : ''}
        ${aiHtml ? `<div style="margin-bottom:12px;"><h3 style="font-size:13px;margin-bottom:6px;">AI Decision Inspector</h3>${aiHtml}</div>` : ''}

        <div>
          <h3 style="font-size:13px;margin-bottom:6px;">Work Order Audit Timeline</h3>
          ${(wo.history || []).map((h) => `<div style="font-size:12px;padding:4px 0;border-bottom:1px solid var(--border);"><span class="mono">${CS.escapeHtml(h.to_status)}</span> · ${CS.escapeHtml(h.actor_name || h.actor_type)} ${h.note ? '— ' + CS.escapeHtml(h.note) : ''}</div>`).join('')}
        </div>`;

      document.getElementById('btn-insp-save').addEventListener('click', async () => {
        const assignVal = document.getElementById('insp-assign-sel').value;
        const stVal = document.getElementById('insp-status-sel').value;
        const note = document.getElementById('insp-note').value.trim();
        const payload = { assigned_staff_id: assignVal ? Number(assignVal) : null };
        if (stVal) payload.status = stVal;
        if (note) payload.internal_note = note;
        payload.note = note || undefined;
        try {
          await CS.apiFetch(`/api/staff/work-orders/${woId}`, { method: 'PATCH', body: JSON.stringify(payload) });
          CS.toast('Work order updated');
          loadWorkOrders();
          inspectWorkOrder(woId);
        } catch (err) { CS.toast(err.message, 'err'); }
      });

      body.querySelectorAll('[data-sla-act]').forEach((b) => b.addEventListener('click', async () => {
        const act = b.dataset.slaAct;
        const reason = prompt(`Document reason to ${act} SLA:`);
        if (!reason) return;
        try {
          await CS.apiFetch(`/api/staff/work-orders/${woId}/sla`, {
            method: 'POST',
            body: JSON.stringify({ action: act, hours_delta: act === 'extend' ? 24 : 0, reason })
          });
          CS.toast(`SLA ${act} recorded`);
          inspectWorkOrder(woId);
        } catch (err) { CS.toast(err.message, 'err'); }
      }));
    } catch (err) {
      body.innerHTML = `<div style="color:var(--crit);">${CS.escapeHtml(err.message)}</div>`;
    }
  }

  /* ---------------- 03. Geospatial Intelligence ---------------- */
  async function loadGeospatial() {
    if (typeof L === 'undefined') return;
    if (!geoMap) {
      geoMap = L.map('geo-main-map').setView([28.55, 77.41], 11);
      L.tileLayer('https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png', { attribution: '&copy; OpenStreetMap' }).addTo(geoMap);
      const wards = await CS.apiFetch('/api/geo/wards');
      L.geoJSON(wards, {
        style: { color: '#0D9488', weight: 1.8, fillOpacity: 0.07 },
        onEachFeature: (f, l) => l.bindTooltip(`${f.properties.ward_name} (${f.properties.boundary_label})`)
      }).addTo(geoMap);
      geoClusterLayer = L.markerClusterGroup ? L.markerClusterGroup() : L.layerGroup();
      geoMap.addLayer(geoClusterLayer);
      geoAssetsLayer = L.layerGroup().addTo(geoMap);
      geoMap.on('moveend', refreshGeoLayer);
    }
    geoMap.invalidateSize();
    refreshGeoLayer();
    const analytics = await CS.apiFetch('/api/geo/analytics');
    document.getElementById('geo-clusters').innerHTML = (analytics.clusters || []).map((c) => `
      <div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:12.5px;">
        <strong>${CS.escapeHtml(c.ward_name || 'Cluster')}</strong> · <span class="mono">${c.issue_count} issues (${c.open_count} open)</span>
        <div style="font-size:11.5px;color:var(--ink-soft);">${CS.escapeHtml(c.categories || '')}</div>
      </div>`).join('') || '<div style="color:var(--ink-muted);">No multi-issue clusters found.</div>';
  }

  async function refreshGeoLayer() {
    if (!geoMap) return;
    const mode = document.getElementById('geo-mode').value;
    const b = geoMap.getBounds();
    const url = `/api/geo/issues?mode=${encodeURIComponent(mode)}&south=${b.getSouth()}&north=${b.getNorth()}&west=${b.getWest()}&east=${b.getEast()}`;
    const res = await CS.apiFetch(url);
    geoClusterLayer.clearLayers();
    (res.items || []).forEach((it) => {
      const col = it.sla?.key === 'overdue' ? '#DC2626' : (it.severity === 'high' ? '#EA580C' : '#0D9488');
      const m = L.circleMarker([it.lat, it.lng], { radius: 7, color: '#fff', weight: 1.5, fillColor: col, fillOpacity: 0.9 })
        .bindPopup(`<strong>${CS.escapeHtml(it.issue_code)} / ${CS.escapeHtml(it.work_order_code || '')}</strong><br>${CS.escapeHtml(it.title)}<br>${CS.escapeHtml(it.status)} · ${CS.escapeHtml(it.ward_name || '')}`);
      geoClusterLayer.addLayer(m);
    });

    if (geoHeatLayer) { geoMap.removeLayer(geoHeatLayer); geoHeatLayer = null; }
    if ((document.getElementById('geo-toggle-heat').checked || mode === 'hotspots') && L.heatLayer && (res.heatmap || []).length) {
      geoHeatLayer = L.heatLayer(res.heatmap, { radius: 24, blur: 16 }).addTo(geoMap);
    }

    geoAssetsLayer.clearLayers();
    if (document.getElementById('geo-toggle-assets').checked) {
      const assets = await CS.apiFetch('/api/assets');
      assets.forEach((a) => {
        L.circleMarker([Number(a.latitude), Number(a.longitude)], { radius: 5, color: '#1E3A8A', weight: 1.5, fillColor: '#3B82F6', fillOpacity: 0.8 })
          .bindPopup(`<strong>Asset ${CS.escapeHtml(a.asset_code)}</strong><br>${CS.escapeHtml(a.asset_name)} (${CS.escapeHtml(a.condition_status)})`)
          .addTo(geoAssetsLayer);
      });
    }
  }
  document.getElementById('geo-mode').addEventListener('change', refreshGeoLayer);
  document.getElementById('geo-toggle-assets').addEventListener('change', refreshGeoLayer);
  document.getElementById('geo-toggle-heat').addEventListener('change', refreshGeoLayer);

  /* ---------------- 04. AI Trust Center ---------------- */
  async function loadAiTrustCenter() {
    const data = await CS.apiFetch('/api/ai/trust-center');
    const s = data.summary || {};
    document.getElementById('ai-cal-note').textContent = data.calibration_note || '';
    document.getElementById('ai-kpis').innerHTML = `
      <div class="panel kpi-box"><div class="val">${s.total_requests ?? 0}</div><div class="lbl">AI Requests</div></div>
      <div class="panel kpi-box ok"><div class="val">${s.successful_requests ?? 0}</div><div class="lbl">Succeeded</div></div>
      <div class="panel kpi-box crit"><div class="val">${s.failed_requests ?? 0}</div><div class="lbl">Failed</div></div>
      <div class="panel kpi-box warn"><div class="val">${s.fallback_used_count ?? 0}</div><div class="lbl">Fallback Used</div></div>
      <div class="panel kpi-box ok"><div class="val">${s.acceptance_rate_pct != null ? s.acceptance_rate_pct + '%' : '—'}</div><div class="lbl">Acceptance Rate</div></div>
      <div class="panel kpi-box"><div class="val">${s.avg_latency_ms ?? 0}ms</div><div class="lbl">Avg Latency</div></div>`;
    document.getElementById('ai-decisions-body').innerHTML = (data.decisions || []).map((d) => `
      <tr>
        <td class="mono">${CS.escapeHtml(d.issue_code || d.work_order_code || '—')}</td>
        <td>${CS.escapeHtml(d.task_type)}</td>
        <td class="mono">${CS.escapeHtml(d.model_used || 'fallback')}</td>
        <td class="mono">${d.confidence_indicator != null ? d.confidence_indicator : '—'}</td>
        <td>${CS.statusPill(d.status)}</td>
        <td>${d.human_override ? CS.escapeHtml(d.override_reason || 'Overridden') : 'Accepted'}</td>
        <td>${!d.human_override ? `<button type="button" class="btn btn-outline btn-sm" data-ov-id="${CS.escapeHtml(d.recommendation_uuid)}">Record Override</button>` : '—'}</td>
      </tr>`).join('');
    document.querySelectorAll('[data-ov-id]').forEach((b) => b.addEventListener('click', async () => {
      const reason = prompt('Reason for human override:');
      if (!reason) return;
      await CS.apiFetch(`/api/ai/decisions/${b.dataset.ovId}/override`, { method: 'POST', body: JSON.stringify({ reason }) });
      CS.toast('AI override logged');
      loadAiTrustCenter();
    }));
  }

  /* ---------------- 05. City Pulse & Predictive Risk ---------------- */
  async function loadCityPulseAndRisk() {
    const [pulse, risk] = await Promise.all([CS.apiFetch('/api/analytics/city-pulse'), CS.apiFetch('/api/analytics/predictive-risk')]);
    const m = pulse.metrics || {};
    document.getElementById('pulse-summary-card').innerHTML = `
      <div class="mono" style="font-size:11px;color:var(--accent-ink);">CIVIC HEALTH COMPOSITE INDEX</div>
      <div style="font-family:var(--font-display);font-size:40px;font-weight:700;margin:4px 0;">${pulse.composite_health_index ?? '—'} <span style="font-size:16px;color:var(--ink-muted);">/ 100</span></div>
      <div style="display:grid;grid-template-columns:repeat(3,1fr);gap:8px;margin-top:10px;font-size:12px;">
        <div><strong>${m.resolution_rate_pct}%</strong><br>Resolution Rate</div>
        <div><strong>${m.sla_compliance_pct}%</strong><br>SLA Compliance</div>
        <div><strong>${m.reopen_rate_pct}%</strong><br>Reopening Rate</div>
      </div>`;
    document.getElementById('pulse-formula-card').innerHTML = `
      <h3 style="font-size:14px;margin-bottom:6px;">Documented Formula &amp; Limitations</h3>
      <div class="mono" style="font-size:12px;color:var(--accent-ink);margin-bottom:6px;">${CS.escapeHtml(pulse.formula.description)}</div>
      <div style="font-size:12px;color:var(--ink-soft);">${CS.escapeHtml(pulse.formula.limitations)}</div>`;
    document.getElementById('risk-hotspots-body').innerHTML = (risk.hotspots || []).map((h) => `
      <tr>
        <td>${CS.escapeHtml(h.ward_name)}</td><td>${CS.escapeHtml(h.category_name)}</td>
        <td class="mono">${h.recent_14d}</td><td class="mono">${h.reopened_count}</td>
        <td>${CS.statusPill(h.risk_level)} <span class="mono">${h.heuristic_risk_score}</span></td>
        <td style="font-size:12px;">${CS.escapeHtml(h.recommendation)}</td>
      </tr>`).join('');
    document.getElementById('pulse-wards-body').innerHTML = (pulse.ward_burden || []).map((w) => `
      <tr>
        <td>${CS.escapeHtml(w.ward_name)}</td><td class="mono">${w.open_issues}</td><td class="mono">${w.resolved_issues}</td>
        <td class="mono">${w.reopened_issues}</td><td class="mono">${w.avg_resolution_hours ?? '—'}</td>
      </tr>`).join('');
  }

  /* ---------------- 06. Assets & Preventive Maintenance ---------------- */
  async function loadAssetsAndMaint() {
    const [assets, maint] = await Promise.all([CS.apiFetch('/api/assets'), CS.apiFetch('/api/maintenance/schedules')]);
    document.getElementById('assets-table-body').innerHTML = assets.map((a) => `
      <tr>
        <td class="mono"><strong>${CS.escapeHtml(a.asset_code)}</strong><br><span style="font-size:10.5px;color:var(--ink-muted);">${CS.escapeHtml(a.qr_token)}</span></td>
        <td>${CS.escapeHtml(a.asset_name)}</td><td>${CS.escapeHtml(a.asset_type)}</td><td>${CS.escapeHtml(a.ward_name || '—')}</td>
        <td>${CS.statusPill(a.condition_status === 'critical' || a.condition_status === 'poor' ? 'high' : 'ontrack')} ${CS.escapeHtml(a.condition_status)}</td>
        <td class="mono">${a.linked_issues}</td>
        <td><button type="button" class="btn btn-outline btn-sm" data-insp-asset="${a.asset_id}">Inspect</button></td>
      </tr>`).join('');
    document.querySelectorAll('[data-insp-asset]').forEach((b) => b.addEventListener('click', async () => {
      const cond = prompt('Condition (good, fair, poor, critical):', 'fair');
      if (!cond) return;
      await CS.apiFetch(`/api/assets/${b.dataset.inspAsset}/inspect`, { method: 'POST', body: JSON.stringify({ condition_status: cond }) });
      CS.toast('Asset inspection logged');
      loadAssetsAndMaint();
    }));

    document.getElementById('maint-list').innerHTML = maint.map((m) => `
      <div style="padding:8px 0;border-bottom:1px solid var(--border);display:flex;justify-content:space-between;gap:8px;">
        <div>
          <strong style="font-size:13px;">${CS.escapeHtml(m.title)}</strong>
          <div class="mono" style="font-size:11px;color:var(--ink-muted);">Every ${m.interval_days}d · ${CS.escapeHtml(m.asset_code || '')}</div>
        </div>
        ${m.is_due ? '<span class="pill pill-overdue">DUE NOW</span>' : '<span class="pill pill-ontrack">SCHEDULED</span>'}
      </div>`).join('') || '<div style="color:var(--ink-muted);">No active schedules.</div>';
  }
  document.getElementById('btn-run-maintenance').addEventListener('click', async () => {
    const res = await CS.apiFetch('/api/maintenance/run-due', { method: 'POST', body: JSON.stringify({}) });
    CS.toast(`Generated ${res.generated_count} preventive work order(s)`);
    loadAssetsAndMaint();
  });
  document.getElementById('btn-add-asset').addEventListener('click', async () => {
    try {
      const res = await CS.apiFetch('/api/assets', {
        method: 'POST',
        body: JSON.stringify({
          asset_name: document.getElementById('ast-name').value.trim(),
          asset_type: document.getElementById('ast-type').value,
          latitude: Number(document.getElementById('ast-lat').value),
          longitude: Number(document.getElementById('ast-lng').value),
        })
      });
      CS.toast(`Asset ${res.asset_code} created (${res.qr_token})`);
      document.getElementById('ast-name').value = '';
      loadAssetsAndMaint();
    } catch (err) { CS.toast(err.message, 'err'); }
  });

  /* ---------------- 07. Workforce, Resources & Broadcasts ---------------- */
  async function loadWorkforceAndBroadcasts() {
    const [officers, resData, bcs] = await Promise.all([
      CS.apiFetch('/api/staff/officers'),
      CS.apiFetch('/api/resources'),
      CS.apiFetch('/api/staff/broadcasts'),
    ]);
    document.getElementById('wf-officers-body').innerHTML = officers.map((o) => `
      <tr>
        <td><strong>${CS.escapeHtml(o.name)}</strong>${o.is_contractor ? ' <span class="pill pill-low">Contractor</span>' : ''}</td>
        <td>${CS.escapeHtml(o.role)} · ${CS.escapeHtml(o.dept || '—')}</td>
        <td>${CS.statusPill(o.status === 'available' ? 'ontrack' : 'duesoon')} ${CS.escapeHtml(o.status)}</td>
        <td class="mono">${o.active_load}</td><td class="mono">${o.resolved}</td>
      </tr>`).join('');
    document.getElementById('wf-resources-body').innerHTML = (resData.resources || []).map((r) => `
      <tr>
        <td><strong>${CS.escapeHtml(r.resource_name)}</strong></td><td>${CS.escapeHtml(r.resource_type)}</td>
        <td>${CS.escapeHtml(r.dept_name || '—')}</td><td class="mono">${r.available_qty}/${r.total_qty} ${CS.escapeHtml(r.unit_label)}</td>
        <td class="mono">₹${r.unit_cost}</td>
      </tr>`).join('');
    document.getElementById('bc-history').innerHTML = bcs.map((b) => `
      <div style="padding:8px 0;border-bottom:1px solid var(--border);">
        <div style="display:flex;justify-content:space-between;"><strong style="font-size:13px;">${CS.escapeHtml(b.title)}</strong><span class="pill pill-Reported">${CS.escapeHtml(b.scope)}</span></div>
        <div style="font-size:12.5px;color:var(--ink-soft);margin-top:3px;">${CS.escapeHtml(b.message)}</div>
      </div>`).join('');
  }
  document.getElementById('btn-send-bc').addEventListener('click', async () => {
    try {
      await CS.apiFetch('/api/staff/broadcasts', {
        method: 'POST',
        body: JSON.stringify({
          ward_id: document.getElementById('bc-ward').value || null,
          alert_type: document.getElementById('bc-type').value,
          title: document.getElementById('bc-title').value,
          message: document.getElementById('bc-msg').value,
        })
      });
      CS.toast('Broadcast published and delivered');
      document.getElementById('bc-msg').value = '';
      loadWorkforceAndBroadcasts();
    } catch (err) { CS.toast(err.message, 'err'); }
  });

  /* ---------------- 08. CivicSync Copilot ---------------- */
  async function askCopilot(q) {
    const log = document.getElementById('copilot-log');
    log.innerHTML += `<div style="margin-bottom:8px;"><strong>You:</strong> ${CS.escapeHtml(q)}</div>`;
    try {
      const res = await CS.apiFetch('/api/copilot/query', { method: 'POST', body: JSON.stringify({ question: q }) });
      log.innerHTML += `<div style="margin-bottom:14px;padding:10px;background:var(--bg-elevated);border:1px solid var(--border);border-radius:6px;">
        <div class="mono" style="font-size:10.5px;color:var(--accent-ink);margin-bottom:4px;">CivicSync Copilot · ${CS.escapeHtml(res.model)} · Citations: ${CS.escapeHtml((res.citations?.work_orders || []).join(', '))}</div>
        <div style="white-space:pre-wrap;font-size:13px;">${CS.escapeHtml(res.answer)}</div>
      </div>`;
      log.scrollTop = log.scrollHeight;
    } catch (err) { CS.toast(err.message, 'err'); }
  }
  document.getElementById('btn-copilot-ask').addEventListener('click', () => {
    const inp = document.getElementById('copilot-input');
    if (inp.value.trim()) { askCopilot(inp.value.trim()); inp.value = ''; }
  });
  document.getElementById('copilot-prompts').addEventListener('click', (e) => {
    const b = e.target.closest('[data-cq]');
    if (b) askCopilot(b.dataset.cq);
  });

  /* ---------------- 09. Audit Log & 10. Settings ---------------- */
  async function loadAuditLog() {
    try {
      const rows = await CS.apiFetch('/api/audit/events');
      document.getElementById('audit-body').innerHTML = rows.map((r) => `
        <tr>
          <td class="mono" style="font-size:11px;">${CS.escapeHtml(new Date(r.created_at).toLocaleString())}</td>
          <td>${CS.escapeHtml(r.actor_name || r.actor_type)}</td>
          <td class="mono">${CS.escapeHtml(r.action)}</td>
          <td class="mono">${CS.escapeHtml(r.entity_type)}:${CS.escapeHtml(r.entity_id)}</td>
          <td style="font-size:12px;">${CS.escapeHtml(r.reason || '—')}</td>
        </tr>`).join('');
    } catch (err) {
      document.getElementById('audit-body').innerHTML = `<tr><td colspan="5" style="color:var(--ink-muted);">${CS.escapeHtml(err.message)}</td></tr>`;
    }
  }

  async function loadSettings() {
    try {
      const data = await CS.apiFetch('/api/staff/settings');
      document.getElementById('settings-wards-list').innerHTML = (data.wards || []).map((w) => `
        <div style="display:flex;align-items:center;justify-content:space-between;gap:10px;padding:8px 0;border-bottom:1px solid var(--border);">
          <span>${CS.escapeHtml(w.ward_name)}</span>
          <div style="display:flex;gap:6px;align-items:center;">
            <input type="number" class="input mono" id="wsla-${w.ward_id}" value="${w.sla_hours}" style="width:76px;padding:4px 8px;">
            <span class="mono" style="font-size:11.5px;">hrs</span>
            <button type="button" class="btn btn-outline btn-sm" data-save-wsla="${w.ward_id}">Save</button>
          </div>
        </div>`).join('');
      document.querySelectorAll('[data-save-wsla]').forEach((b) => b.addEventListener('click', async () => {
        const wid = b.dataset.saveWsla;
        try {
          await CS.apiFetch(`/api/staff/settings/wards/${wid}`, {
            method: 'PATCH',
            body: JSON.stringify({ sla_hours: Number(document.getElementById(`wsla-${wid}`).value) })
          });
          CS.toast('Ward SLA policy updated');
        } catch (err) { CS.toast(err.message, 'err'); }
      }));

      document.getElementById('settings-policies-list').innerHTML = (data.sla_policies || []).map((p) => `
        <div style="padding:8px 0;border-bottom:1px solid var(--border);font-size:12.5px;">
          <strong>${CS.escapeHtml(p.name)}</strong> · Target <span class="mono">${p.target_hours}h</span> · Escalate to <span class="mono">${CS.escapeHtml(p.escalation_role)}</span>
        </div>`).join('');
    } catch (err) { CS.toast(err.message, 'err'); }
  }

  document.getElementById('btn-refresh-cmd').addEventListener('click', loadOverview);
  document.getElementById('btn-staff-logout').addEventListener('click', async () => {
    await CS.apiFetch('/api/staff/logout', { method: 'POST' }).catch(() => {});
    location.href = '/staff/login';
  });

  loadOverview();
  loadSavedFilters();
})();
