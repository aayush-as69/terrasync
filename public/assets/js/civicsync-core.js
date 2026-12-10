/* CivicSync Core Frontend Runtime — Auth CSRF, Theme, I18N (EN/HI), Command Palette, Demo Switcher */
(function () {
  const CS = (window.CivicSync = window.CivicSync || {});

  CS.escapeHtml = function (v) {
    return String(v ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  };

  CS.getCookie = function (name) {
    const match = document.cookie.match(new RegExp('(?:^|; )' + name.replace(/([.$?*|{}()[\]\\/+^])/g, '\\$1') + '=([^;]*)'));
    return match ? decodeURIComponent(match[1]) : '';
  };

  CS.apiFetch = async function (url, opts = {}) {
    const headers = Object.assign({}, opts.headers || {});
    const csrf = CS.getCookie('civicsync_csrf');
    if (csrf && opts.method && !['GET', 'HEAD', 'OPTIONS'].includes(opts.method.toUpperCase())) {
      headers['X-CSRF-Token'] = csrf;
    }
    if (opts.body && !(opts.body instanceof FormData) && !headers['Content-Type']) {
      headers['Content-Type'] = 'application/json';
    }
    const res = await fetch(url, Object.assign({}, opts, { headers }));
    let data = null;
    try { data = await res.json(); } catch (_) { data = null; }
    if (!res.ok) {
      const msg = (data && data.error) || `Request failed (${res.status})`;
      const err = new Error(msg);
      err.status = res.status;
      err.data = data;
      throw err;
    }
    return data;
  };

  CS.toast = function (msg, kind = 'ok', ms = 3600) {
    let box = document.getElementById('cs-toasts');
    if (!box) {
      box = document.createElement('div');
      box.id = 'cs-toasts';
      box.className = 'cs-toasts';
      box.setAttribute('aria-live', 'polite');
      document.body.appendChild(box);
    }
    const el = document.createElement('div');
    el.className = `cs-toast ${kind}`;
    el.innerHTML = `<span>${CS.escapeHtml(msg)}</span><button type="button" class="btn-ghost btn-sm" style="color:#CBD5E1;padding:0 4px;" aria-label="Dismiss">&times;</button>`;
    el.querySelector('button').addEventListener('click', () => el.remove());
    box.appendChild(el);
    setTimeout(() => { if (el.parentNode) el.remove(); }, ms);
  };

  /* ---------------- Theme (Light / Dark) ---------------- */
  CS.initTheme = function () {
    const saved = localStorage.getItem('civicsync_theme') || 'light';
    document.documentElement.setAttribute('data-theme', saved);
    CS.updateThemeButtons();
  };
  CS.toggleTheme = function () {
    const cur = document.documentElement.getAttribute('data-theme') === 'dark' ? 'dark' : 'light';
    const next = cur === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
    localStorage.setItem('civicsync_theme', next);
    CS.updateThemeButtons();
  };
  CS.updateThemeButtons = function () {
    const isDark = document.documentElement.getAttribute('data-theme') === 'dark';
    document.querySelectorAll('[data-theme-toggle]').forEach((btn) => {
      btn.textContent = isDark ? 'Light Mode' : 'Dark Mode';
      btn.setAttribute('aria-pressed', String(isDark));
    });
  };

  /* ---------------- Localization (English / Hindi) ---------------- */
  const I18N = {
    en: {
      brand_tagline: 'Intelligence for Better Cities',
      nav_home: 'Overview',
      nav_report: 'Report Issue',
      nav_myreports: 'My Reports',
      nav_map: 'City Map',
      nav_community: 'Community',
      nav_notifications: 'Notifications',
      nav_profile: 'Profile',
      cmd_overview: 'Command Overview',
      cmd_workspace: 'Operations Workspace',
      cmd_geospatial: 'Geospatial Intelligence',
      cmd_ai_trust: 'AI Trust Center',
      cmd_pulse: 'City Pulse & Risk',
      cmd_assets: 'Assets & Maintenance',
      cmd_workforce: 'Workforce & Resources',
      cmd_copilot: 'CivicSync Copilot',
      cmd_audit: 'Audit Log',
      cmd_settings: 'SLA & Settings',
      report_heading: 'Report a Civic Issue',
      analyze_preview: 'Analyze & Check Duplicates',
      submit_report: 'Confirm & Submit Report',
      save_draft: 'Save Draft',
      sign_out: 'Sign out',
      cmd_palette_hint: 'Search (Ctrl+K)',
    },
    hi: {
      brand_tagline: 'बेहतर शहरों के लिए बुद्धिमत्ता',
      nav_home: 'सारांश',
      nav_report: 'समस्या दर्ज करें',
      nav_myreports: 'मेरी रिपोर्ट्स',
      nav_map: 'शहर का नक्शा',
      nav_community: 'समुदाय',
      nav_notifications: 'सूचनाएं',
      nav_profile: 'प्रोफ़ाइल',
      cmd_overview: 'कमांड ओवरव्यू',
      cmd_workspace: 'ऑपरेशंस वर्कस्पेस',
      cmd_geospatial: 'भू-स्थानिक बुद्धिमत्ता',
      cmd_ai_trust: 'AI ट्रस्ट सेंटर',
      cmd_pulse: 'सिटी पल्स और जोखिम',
      cmd_assets: 'संपत्ति और रखरखाव',
      cmd_workforce: 'कार्यबल और संसाधन',
      cmd_copilot: 'CivicSync कोपायलट',
      cmd_audit: 'ऑडिट लॉग',
      cmd_settings: 'SLA और सेटिंग्स',
      report_heading: 'नागरिक समस्या दर्ज करें',
      analyze_preview: 'AI विश्लेषण और डुप्लिकेट जांचें',
      submit_report: 'पुष्टि करें और सबमिट करें',
      save_draft: 'ड्राफ्ट सहेजें',
      sign_out: 'साइन आउट',
      cmd_palette_hint: 'खोजें (Ctrl+K)',
    },
  };

  CS.getLang = function () { return localStorage.getItem('civicsync_lang') || 'en'; };
  CS.t = function (key) {
    const lang = CS.getLang();
    return (I18N[lang] && I18N[lang][key]) || I18N.en[key] || key;
  };
  CS.setLang = function (lang) {
    localStorage.setItem('civicsync_lang', lang === 'hi' ? 'hi' : 'en');
    CS.applyI18n();
  };
  CS.applyI18n = function () {
    const lang = CS.getLang();
    document.documentElement.lang = lang;
    document.querySelectorAll('[data-i18n]').forEach((el) => {
      el.textContent = CS.t(el.dataset.i18n);
    });
    document.querySelectorAll('[data-lang-select]').forEach((sel) => {
      sel.value = lang;
    });
  };

  /* ---------------- Command Palette (Ctrl/Cmd + K) ---------------- */
  CS.initCommandPalette = function (extraActions = []) {
    if (document.getElementById('cs-palette-modal')) return;
    const modal = document.createElement('div');
    modal.id = 'cs-palette-modal';
    modal.className = 'cs-modal-backdrop';
    modal.setAttribute('role', 'dialog');
    modal.setAttribute('aria-modal', 'true');
    modal.setAttribute('aria-label', 'CivicSync Command Palette');
    modal.innerHTML = `
      <div class="cs-palette">
        <div class="cs-palette-input-wrap">
          <span class="mono" style="color:var(--ink-muted);font-size:12px;">CMD+K</span>
          <input id="cs-palette-input" class="cs-palette-input" type="text" placeholder="Search issues (TS-...), work orders (WO-...), wards, assets, or views...">
          <button type="button" class="btn btn-ghost btn-sm" id="cs-palette-close">Esc</button>
        </div>
        <div class="cs-palette-list" id="cs-palette-list"></div>
      </div>`;
    document.body.appendChild(modal);

    const input = document.getElementById('cs-palette-input');
    const list = document.getElementById('cs-palette-list');

    function renderItems(items) {
      if (!items.length) {
        list.innerHTML = `<div style="padding:18px;text-align:center;color:var(--ink-muted);font-size:13px;">No matching records or commands.</div>`;
        return;
      }
      list.innerHTML = items.map((it) => `
        <div class="cs-palette-item" data-url="${CS.escapeHtml(it.url || '')}" data-action="${CS.escapeHtml(it.actionKey || '')}">
          <div>
            <div style="font-weight:600;font-size:13px;">${CS.escapeHtml(it.title)}</div>
            <div style="font-size:11.5px;color:var(--ink-muted);">${CS.escapeHtml(it.subtitle || '')}</div>
          </div>
          <span class="pill pill-low">${CS.escapeHtml(it.code || it.type || 'NAV')}</span>
        </div>`).join('');
      list.querySelectorAll('.cs-palette-item').forEach((el, idx) => {
        el.addEventListener('click', () => {
          const item = items[idx];
          close();
          if (item.onSelect) item.onSelect();
          else if (item.url) location.href = item.url;
        });
      });
    }

    function open() {
      modal.classList.add('open');
      input.value = '';
      renderItems(extraActions);
      setTimeout(() => input.focus(), 20);
    }
    function close() { modal.classList.remove('open'); }

    document.getElementById('cs-palette-close').addEventListener('click', close);
    modal.addEventListener('click', (e) => { if (e.target === modal) close(); });
    document.querySelectorAll('[data-open-palette]').forEach((b) => b.addEventListener('click', open));

    document.addEventListener('keydown', (e) => {
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'k') {
        e.preventDefault();
        if (modal.classList.contains('open')) close();
        else open();
      } else if (e.key === 'Escape' && modal.classList.contains('open')) {
        close();
      }
    });

    let timer = null;
    input.addEventListener('input', () => {
      clearTimeout(timer);
      const q = input.value.trim();
      if (!q) { renderItems(extraActions); return; }
      const localMatches = extraActions.filter((a) => (a.title + ' ' + (a.subtitle || '')).toLowerCase().includes(q.toLowerCase()));
      timer = setTimeout(async () => {
        try {
          const res = await CS.apiFetch(`/api/search?q=${encodeURIComponent(q)}`);
          renderItems([...localMatches, ...(res.results || [])]);
        } catch (_) {
          renderItems(localMatches);
        }
      }, 160);
    });
  };

  /* ---------------- Isolated Demo Role Switcher ---------------- */
  CS.initDemoBar = async function (targetContainerId) {
    const host = document.getElementById(targetContainerId);
    if (!host) return;
    try {
      const data = await CS.apiFetch('/api/demo/roles');
      if (!data.enabled) return;
      const options = [
        '<option value="">Switch Demo Role...</option>',
        ...(data.citizens || []).map((c) => `<option value="citizen:${c.citizen_id}">Citizen — ${CS.escapeHtml(c.display_name)}</option>`),
        ...(data.staff || []).map((s) => `<option value="staff:${CS.escapeHtml(s.employee_code)}">${CS.escapeHtml(s.role)} — ${CS.escapeHtml(s.full_name)}</option>`),
      ].join('');
      host.innerHTML = `
        <div class="demo-strip" role="region" aria-label="Isolated Demonstration Environment">
          <div><strong style="color:#5EEAD4;">DEMO SANDBOX</strong> · Isolated demonstration data — switch role safely without exposing production credentials.</div>
          <div style="display:flex;align-items:center;gap:8px;">
            <select id="cs-demo-role-select" aria-label="Switch Demo Role">${options}</select>
          </div>
        </div>`;
      document.getElementById('cs-demo-role-select').addEventListener('change', async (e) => {
        const val = e.target.value;
        if (!val) return;
        const [kind, id] = val.split(':');
        try {
          const payload = kind === 'citizen' ? { actor_type: 'citizen', citizen_id: Number(id) } : { actor_type: 'staff', employee_code: id };
          const res = await CS.apiFetch('/api/demo/switch', { method: 'POST', body: JSON.stringify(payload) });
          CS.toast('Switched demo role — loading workspace...');
          setTimeout(() => { location.href = res.redirect || '/'; }, 350);
        } catch (err) {
          CS.toast(err.message, 'err');
        }
      });
    } catch (_) {
      /* ignore if demo endpoint unavailable */
    }
  };

  CS.statusPill = function (status) {
    const s = String(status || 'Reported');
    const cls = 'pill-' + s.replace(/\s+/g, '-');
    return `<span class="pill ${cls}">${CS.escapeHtml(s)}</span>`;
  };

  document.addEventListener('DOMContentLoaded', () => {
    CS.initTheme();
    CS.applyI18n();
    document.querySelectorAll('[data-theme-toggle]').forEach((b) => b.addEventListener('click', CS.toggleTheme));
    document.querySelectorAll('[data-lang-select]').forEach((s) => s.addEventListener('change', (e) => CS.setLang(e.target.value)));
  });
})();
