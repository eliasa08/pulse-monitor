/* Pulse Monitor · renderer logic and Python bridge */
(function () {
  'use strict';

  const LOCALE = 'el-GR';
  const GIB = 1024 ** 3;
  const SETTINGS_KEY = 'pulse.settings.v1';
  const HISTORY_WINDOW_MS = 60000;
  const THEMES = ['aurora', 'sunset', 'emerald', 'royal'];
  const THEME_LABELS = { aurora: 'Aurora', sunset: 'Δύση', emerald: 'Σμαράγδι', royal: 'Βασιλικό' };
  const INTERVALS = [500, 1000, 2000];
  const VIEWS = ['overview', 'cpu', 'memory', 'network', 'processes'];
  const AVATAR_COLORS = [
    ['#22d3ee', '#0e7490'],
    ['#a78bfa', '#6d28d9'],
    ['#f472b6', '#be185d'],
    ['#a3e635', '#4d7c0f'],
    ['#fb923c', '#c2410c'],
    ['#34d399', '#047857'],
    ['#60a5fa', '#1d4ed8'],
    ['#facc15', '#a16207'],
  ];

  const $ = (id) => document.getElementById(id);

  const state = {
    api: null,
    view: 'overview',
    snapshot: null,
    staticInfo: null,
    processes: [],
    processesLoaded: false,
    procSort: 'cpu',
    procSearch: '',
    paused: false,
    busy: false,
    failed: false,
    pollTimer: 0,
    clockTimer: 0,
    toastTimer: 0,
    capacity: 60,
    history: { cpu: [], ram: [], down: [], up: [], diskRead: [], diskWrite: [] },
    charts: {},
    coreCells: { ov: [], cpu: [] },
    settings: { theme: 'aurora', interval: 1000, pin: false },
  };

  /* ------------------------------------------------------------- Utilities */

  function clamp(value, min, max) {
    return Math.min(Math.max(value, min), max);
  }

  function toNumber(value, fallback = 0) {
    const number = Number(value);
    return Number.isFinite(number) ? number : fallback;
  }

  function esc(value) {
    const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
    return String(value == null ? '' : value).replace(/[&<>"']/g, (ch) => map[ch]);
  }

  function fmtNumber(value, digits = 1) {
    const number = Number(value);
    if (!Number.isFinite(number)) return '—';
    return number.toLocaleString(LOCALE, { maximumFractionDigits: digits });
  }

  function fmtBytes(bytes, digits = 1) {
    const value = Number(bytes);
    if (!Number.isFinite(value) || value < 0) return '—';
    if (value < 1024) return `${Math.round(value)} B`;
    const units = ['KB', 'MB', 'GB', 'TB', 'PB'];
    let scaled = value / 1024;
    let unitIndex = 0;
    while (scaled >= 1024 && unitIndex < units.length - 1) {
      scaled /= 1024;
      unitIndex += 1;
    }
    const precision = scaled >= 100 ? Math.min(digits, 1) : digits;
    return `${fmtNumber(scaled, precision)} ${units[unitIndex]}`;
  }

  function fmtRate(bytesPerSecond) {
    const value = Number(bytesPerSecond);
    if (!Number.isFinite(value) || value < 0) return '—';
    if (value < 1024) return `${Math.round(value)} B/s`;
    return `${fmtBytes(value, 1)}/s`;
  }

  function fmtPct(value) {
    return `${fmtNumber(clamp(toNumber(value), 0, 100), 1)}%`;
  }

  function fmtRing(value) {
    const clamped = clamp(toNumber(value), 0, 100);
    return clamped >= 10 ? String(Math.round(clamped)) : fmtNumber(clamped, 1);
  }

  function fmtTemp(value) {
    return value == null ? 'N/A' : `${fmtNumber(value, 1)}°C`;
  }

  function fmtGhz(mhz) {
    const value = Number(mhz);
    if (!Number.isFinite(value) || value <= 0) return '—';
    return `${fmtNumber(value / 1000, 2)} GHz`;
  }

  function fmtUptime(seconds) {
    const total = Math.max(0, Math.floor(toNumber(seconds)));
    const days = Math.floor(total / 86400);
    const hours = Math.floor((total % 86400) / 3600);
    const minutes = Math.floor((total % 3600) / 60);
    if (days > 0) return `${days}ημ ${hours}ω ${String(minutes).padStart(2, '0')}λ`;
    if (hours > 0) return `${hours}ω ${String(minutes).padStart(2, '0')}λ`;
    return `${minutes}λ ${String(total % 60).padStart(2, '0')}δ`;
  }

  function fmtCount(value) {
    const number = Math.max(0, Math.floor(toNumber(value)));
    return number > 999 ? '999+' : String(number);
  }

  function fmtClock(date) {
    const pad = (n) => String(n).padStart(2, '0');
    return `${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
  }

  function setText(id, text) {
    const element = $(id);
    if (element) element.textContent = text;
  }

  function setRing(id, percent) {
    const circle = $(id);
    if (!circle) return;
    const value = clamp(toNumber(percent), 0, 100);
    const circumference = 2 * Math.PI * 50;
    circle.style.strokeDashoffset = String(circumference * (1 - value / 100));
  }

  function setChip(id, text, alert) {
    const element = $(id);
    if (!element) return;
    element.textContent = text;
    element.classList.toggle('alert', Boolean(alert));
  }

  function loadLabel(percent) {
    if (percent < 30) return { label: 'Χαμηλό φορτίο', alert: false };
    if (percent < 70) return { label: 'Μέτριο φορτίο', alert: false };
    if (percent < 88) return { label: 'Υψηλό φορτίο', alert: true };
    return { label: 'Πολύ υψηλό φορτίο', alert: true };
  }

  function tempState(temp, warn, crit) {
    if (temp == null) return { label: 'Μη διαθέσιμη', hot: false };
    if (crit != null && temp >= crit) return { label: 'Κρίσιμη', hot: true };
    if (warn != null && temp >= warn) return { label: 'Αυξημένη', hot: true };
    return { label: 'Κανονική', hot: false };
  }

  function systemVolume(snapshot) {
    const volumes = snapshot.volumes || [];
    return volumes.find((volume) => volume.is_system) || volumes[0] || null;
  }

  function shortWindowsName(name) {
    const match = /Windows\s+\d+/.exec(name || '');
    return match ? match[0] : name || 'Windows';
  }

  /* -------------------------------------------------------------- Settings */

  function capacityForInterval(milliseconds) {
    return Math.min(120, Math.max(30, Math.round(HISTORY_WINDOW_MS / milliseconds)));
  }

  function loadSettings() {
    try {
      const raw = localStorage.getItem(SETTINGS_KEY);
      if (!raw) return;
      const parsed = JSON.parse(raw);
      if (parsed && typeof parsed === 'object') {
        if (THEMES.includes(parsed.theme)) state.settings.theme = parsed.theme;
        if (INTERVALS.includes(Number(parsed.interval))) state.settings.interval = Number(parsed.interval);
        state.settings.pin = Boolean(parsed.pin);
      }
    } catch (error) {
      console.warn('Ρυθμίσεις δεν ήταν δυνατό να διαβαστούν', error);
    }
  }

  function saveSettings() {
    try {
      localStorage.setItem(SETTINGS_KEY, JSON.stringify(state.settings));
    } catch (error) {
      console.warn('Ρυθμίσεις δεν ήταν δυνατό να αποθηκευτούν', error);
    }
  }

  function applyTheme(theme, persist) {
    if (!THEMES.includes(theme)) theme = 'aurora';
    state.settings.theme = theme;
    document.documentElement.dataset.accent = theme;
    document.querySelectorAll('.theme-option').forEach((button) => {
      button.classList.toggle('selected', button.dataset.theme === theme);
    });
    if (persist) saveSettings();
  }

  function syncIntervalButtons() {
    document.querySelectorAll('#intervalGroup button').forEach((button) => {
      button.classList.toggle('selected', Number(button.dataset.interval) === state.settings.interval);
    });
  }

  function applyInterval(milliseconds, persist) {
    if (!INTERVALS.includes(milliseconds)) return;
    state.settings.interval = milliseconds;
    syncIntervalButtons();
    state.capacity = capacityForInterval(milliseconds);
    Object.keys(state.history).forEach((key) => {
      if (state.history[key].length > state.capacity) {
        state.history[key] = state.history[key].slice(-state.capacity);
      }
    });
    Object.values(state.charts).forEach((chart) => chart && chart.setCapacity(state.capacity));
    updateCharts();
    if (persist) saveSettings();
    if (!state.paused) {
      clearTimeout(state.pollTimer);
      scheduleNext(milliseconds);
    }
  }

  function setPin(value, persist) {
    state.settings.pin = Boolean(value);
    $('pinSwitch').setAttribute('aria-checked', String(state.settings.pin));
    if (persist) saveSettings();
    if (state.api) {
      state.api.window_control('pin', state.settings.pin).catch((error) => {
        console.warn('Pin action failed', error);
      });
    }
  }

  /* ---------------------------------------------------------------- Toast */

  function showToast(message) {
    const toast = $('toast');
    toast.textContent = message;
    toast.classList.add('show');
    clearTimeout(state.toastTimer);
    state.toastTimer = setTimeout(() => toast.classList.remove('show'), 1900);
  }

  /* ---------------------------------------------------------------- Charts */

  function initCharts() {
    const { LineChart } = window.PulseCharts;
    const capacity = state.capacity;
    const percentSeries = () => [
      { color: '#22d3ee', fill: true, opacity: 0.22 },
      { color: '#a78bfa', fill: false },
    ];
    state.charts = {
      overview: new LineChart($('chartOverview'), {
        series: percentSeries(),
        kind: 'percent',
        fixedMax: 100,
        capacity,
      }),
      miniNet: new LineChart($('chartMiniNet'), {
        series: [
          { color: '#22d3ee', fill: true, opacity: 0.28 },
          { color: '#a78bfa', fill: false, thin: true },
        ],
        kind: 'rate',
        compact: true,
        capacity,
      }),
      cpu: new LineChart($('chartCpu'), {
        series: percentSeries(),
        kind: 'percent',
        fixedMax: 100,
        capacity,
      }),
      memory: new LineChart($('chartMemory'), {
        series: [{ color: '#a78bfa', fill: true, opacity: 0.24 }],
        kind: 'percent',
        fixedMax: 100,
        capacity,
      }),
      disk: new LineChart($('chartDisk'), {
        series: [
          { color: '#a3e635', fill: true, opacity: 0.2 },
          { color: '#f472b6', fill: false },
        ],
        kind: 'rate',
        capacity,
      }),
      network: new LineChart($('chartNetwork'), {
        series: [
          { color: '#22d3ee', fill: true, opacity: 0.22 },
          { color: '#a78bfa', fill: false },
        ],
        kind: 'rate',
        capacity,
      }),
    };
    updateCharts();
  }

  function pushHistory(snapshot) {
    const history = state.history;
    const limit = state.capacity;
    const push = (key, value) => {
      const list = history[key];
      list.push(Math.max(0, toNumber(value)));
      if (list.length > limit) list.splice(0, list.length - limit);
    };
    push('cpu', clamp(toNumber(snapshot.cpu.percent), 0, 100));
    push('ram', clamp(toNumber(snapshot.memory.percent), 0, 100));
    push('down', snapshot.network.down_bps);
    push('up', snapshot.network.up_bps);
    push('diskRead', snapshot.storage.read_bps);
    push('diskWrite', snapshot.storage.write_bps);
  }

  function zipSeries(first, second) {
    return first.map((value, index) => [value, second[index] == null ? 0 : second[index]]);
  }

  function updateCharts() {
    const charts = state.charts;
    if (!charts.overview) return;
    const history = state.history;
    const cpuRam = zipSeries(history.cpu, history.ram);
    charts.overview.setData(cpuRam);
    charts.cpu.setData(cpuRam);
    charts.memory.setData(history.ram.map((value) => [value]));
    const netPairs = zipSeries(history.down, history.up);
    charts.miniNet.setData(netPairs);
    charts.network.setData(zipSeries(history.down, history.up));
    charts.disk.setData(zipSeries(history.diskRead, history.diskWrite));
  }

  /* ---------------------------------------------------------------- Static */

  function renderStatic(info) {
    state.staticInfo = info;
    setText('titleHost', info.hostname || '—');
    setText('ovHost', info.hostname || '—');
    setText('infoModel', info.system_model || '—');
    setText('infoOsBadge', shortWindowsName(info.os_name));
    const osText = [info.os_name, info.os_version].filter(Boolean).join(' ');
    setText('infoOs', `${osText}${info.os_build ? ` · ${info.os_build}` : ''}`);
    setText('infoCpu', info.cpu_name || '—');
    setText('infoGpu', info.gpu && info.gpu.length ? info.gpu.join(' · ') : '—');
    setText('cpuModelChip', info.cpu_name || '—');

    const modules = info.memory_modules || [];
    const typeName = modules[0] && modules[0].type_name ? modules[0].type_name : '';
    const speed = modules[0] ? modules[0].configured_speed || modules[0].speed : 0;
    const ramBits = [fmtBytes(info.total_memory, 0)];
    if (typeName) ramBits.push(typeName);
    if (speed) ramBits.push(`${speed} MT/s`);
    setText('infoRam', ramBits.join(' · '));

    renderRamModules(info);
    renderCpuTempHint();
    renderModalNote();
    if (state.snapshot) renderSnapshot(state.snapshot);
  }

  async function loadStaticInfo() {
    try {
      const info = await state.api.static_info();
      if (info && typeof info === 'object') {
        renderStatic(info);
      }
    } catch (error) {
      console.warn('static_info failed', error);
      setText('infoModel', 'Μη διαθέσιμες πληροφορίες συστήματος');
    }
  }

  function renderRamModules(info) {
    const modules = info.memory_modules || [];
    const container = $('ramModules');
    const badge = $('ramModulesBadge');
    if (!modules.length) {
      badge.textContent = '—';
      container.innerHTML = '<div class="empty-mini">Δεν ήταν δυνατή η ανάγνωση των μονάδων μνήμης.</div>';
      return;
    }
    const total = modules.reduce((sum, module) => sum + toNumber(module.capacity), 0);
    const typeName = modules[0].type_name || '';
    badge.textContent = `Σύνολο ${fmtBytes(total, 0)}${typeName ? ` · ${typeName}` : ''}`;
    container.innerHTML = modules
      .map((module) => {
        const speed = module.configured_speed || module.speed;
        const specs = [module.type_name, speed ? `${speed} MT/s` : ''].filter(Boolean).join(' · ');
        const meta = [module.manufacturer, module.part_number].filter(Boolean).join(' · ');
        return (
          '<div class="ram-module">' +
          '<span class="ram-chip" aria-hidden="true"></span>' +
          '<div class="ram-info">' +
          `<div class="ram-slot">${esc(module.slot || 'Module')}</div>` +
          `<div class="ram-cap">${fmtBytes(module.capacity, 0)}<small>${esc(specs || '—')}</small></div>` +
          `<div class="ram-meta" title="${esc(meta)}">${esc(meta || 'Άγνωστος κατασκευαστής')}</div>` +
          '</div></div>'
        );
      })
      .join('');
  }

  function renderCpuTempHint() {
    const info = state.staticInfo;
    setText(
      'cpuTempHint',
      info && info.is_admin
        ? 'Η θερμοκρασία CPU διαβάζεται από αισθητήρες συστήματος (ACPI / LibreHardwareMonitor) όταν είναι διαθέσιμοι.'
        : 'Τα Windows δεν εκθέτουν τη θερμοκρασία CPU χωρίς δικαιώματα διαχειριστή. Η θερμοκρασία του δίσκου καταγράφεται κανονικά.'
    );
  }

  function updateCoreBadge(core) {
    if (!core) return;
    const badge = $('coreBadge');
    const isNative = core.source === 'cpp';
    badge.classList.toggle('fallback', !isNative);
    setText('coreBadgeText', isNative ? `C++ CORE · v${core.version || '—'}` : 'PYTHON FALLBACK');
    badge.title = isNative
      ? 'Native C++ core (pulse_core.dll)'
      : core.error || 'psutil fallback χωρίς native DLL';
  }

  function renderModalNote() {
    const core = state.snapshot ? state.snapshot.core : null;
    const info = state.staticInfo;
    let html = '';
    if (!core) {
      html = 'Φόρτωση μηχανισμού μετρήσεων…';
    } else if (core.source === 'cpp') {
      html = `<b>C++ core v${esc(core.version || '—')}</b> ενεργό — οι μετρήσεις συλλέγονται από το native DLL.`;
    } else {
      html = `<b>Python fallback</b> (${esc(core.version || 'psutil')}) — δεν φορτώθηκε το C++ core.`;
    }
    if (info && !info.is_admin) {
      html += '<br>Η θερμοκρασία CPU εμφανίζεται μόνο όταν το πρόγραμμα εκκινεί ως διαχειριστής.';
    } else if (info && info.is_admin) {
      html += '<br>Εκτέλεση ως διαχειριστής: ενεργή η προαιρετική ανάγνωση θερμοκρασίας CPU.';
    }
    $('modalNote').innerHTML = html;
  }

  /* ----------------------------------------------------------- Render: core */

  function ensureCoreCells(key, container, count) {
    let cells = state.coreCells[key];
    if (cells.length === count) return cells;
    container.innerHTML = '';
    cells = [];
    for (let index = 0; index < count; index += 1) {
      const cell = document.createElement('div');
      cell.className = 'core-cell';
      const top = document.createElement('div');
      top.className = 'core-cell-top';
      const label = document.createElement('span');
      label.textContent = key === 'cpu' ? `ΝΗΜΑ ${index + 1}` : `C${index + 1}`;
      const value = document.createElement('b');
      value.textContent = '0%';
      top.append(label, value);
      const track = document.createElement('div');
      track.className = 'core-track';
      const bar = document.createElement('span');
      track.append(bar);
      cell.append(top, track);
      container.append(cell);
      cells.push({ cell, value, bar });
    }
    state.coreCells[key] = cells;
    return cells;
  }

  function renderCoreCells(key, container, perCore) {
    const values = Array.isArray(perCore) ? perCore : [];
    if (!values.length) return;
    const cells = ensureCoreCells(key, container, values.length);
    cells.forEach((entry, index) => {
      const value = clamp(toNumber(values[index]), 0, 100);
      entry.value.textContent = `${fmtRing(value)}%`;
      entry.bar.style.width = `${value}%`;
      entry.cell.classList.toggle('high', value >= 80);
    });
  }

  function renderBattery(battery) {
    const card = $('batteryCard');
    const present = battery && battery.present;
    const percent = present && battery.percent != null ? clamp(toNumber(battery.percent), 0, 100) : null;
    const charging = Boolean(present && battery.charging);
    const plugged = Boolean(present && battery.plugged);
    card.classList.toggle('absent', !present);
    card.classList.toggle('charging', charging);
    card.classList.toggle('low', present && percent != null && percent <= 20 && !plugged);
    if (!present || percent == null) {
      setText('batteryState', present ? 'Άγνωστη κατάσταση' : 'Δεν εντοπίστηκε μπαταρία');
      setText('batteryPct', '—');
      $('batteryFill').style.width = '0%';
      return;
    }
    setText('batteryState', charging ? 'Φόρτιση…' : plugged ? 'Στην πρίζα' : 'Σε μπαταρία');
    setText('batteryPct', `${Math.round(percent)}%`);
    $('batteryFill').style.width = `${percent}%`;
  }

  function renderOverview(snapshot) {
    const { cpu, memory, storage, temperature, network } = snapshot;
    const info = state.staticInfo;
    const volume = systemVolume(snapshot);

    // CPU
    const load = clamp(toNumber(cpu.percent), 0, 100);
    const loadInfo = loadLabel(load);
    setRing('ringCpu', load);
    setText('ovCpuValue', fmtRing(load));
    setText('ovCpuName', info && info.cpu_name ? info.cpu_name : 'Επεξεργαστής');
    setText('ovCpuSub', `${cpu.cores} νήματα · ${fmtGhz(cpu.mhz)}`);
    setChip('ovCpuChip', loadInfo.label, loadInfo.alert);
    setText('ovChartCpu', fmtPct(load));
    setText('ovChartRam', fmtPct(memory.percent));

    // RAM
    setRing('ringRam', memory.percent);
    setText('ovRamValue', fmtRing(memory.percent));
    setText('ovRamTitle', `${fmtBytes(memory.used, 1)} / ${fmtBytes(memory.total, 0)}`);
    setText('ovRamSub', `Διαθέσιμη ${fmtBytes(memory.available, 1)}`);
    setText('ovRamChip', `Cache ${fmtBytes(memory.cache, 1)}`);

    // Disk
    const diskPercent = volume ? clamp(toNumber(volume.percent), 0, 100) : 0;
    setRing('ringDisk', diskPercent);
    setText('ovDiskValue', fmtRing(diskPercent));
    setText('ovDiskLabel', volume ? `ΔΙΣΚΟΣ ${volume.letter}` : 'ΑΠΟΘΗΚΕΥΣΗ');
    setText('ovDiskTitle', volume ? `${volume.letter} ${volume.label}` : storage.model || '—');
    setText('ovDiskSub', volume ? `${fmtBytes(volume.used, 1)} από ${fmtBytes(volume.total, 0)}` : '—');
    setText('ovDiskChip', storage.bus || 'Δίσκος');

    // Temperature (primary sensor: storage when available, otherwise CPU)
    const primary = temperature.primary_c;
    const primaryInfo = tempState(primary, temperature.storage_warn_c, temperature.storage_crit_c);
    const tempCard = $('ringTemp').closest('.kpi-card');
    tempCard.classList.toggle('hot', Boolean(primary != null && primaryInfo.hot));
    setRing('ringTemp', primary == null ? 0 : clamp(primary, 0, 100));
    setText('ovTempValue', primary == null ? '—' : fmtNumber(primary, 1));
    setText('ovTempUnit', primary == null ? '' : '°C');
    setText(
      'ovTempTitle',
      primary == null
        ? 'Μη διαθέσιμη'
        : temperature.primary_source === 'storage'
          ? 'Δίσκος SSD/NVMe'
          : 'Επεξεργαστής'
    );
    setText(
      'ovTempSub',
      primary == null
        ? 'Δεν βρέθηκε αισθητήρας'
        : temperature.primary_source === 'storage' && temperature.storage_crit_c != null
          ? `Όριο ασφαλείας ${fmtNumber(temperature.storage_crit_c, 0)}°C`
          : temperature.primary_source === 'cpu'
            ? 'Αισθητήρας CPU'
            : '—'
    );
    setChip('ovTempChip', primary == null ? 'N/A' : primaryInfo.label, Boolean(primary != null && primaryInfo.hot));

    // Mini cores
    renderCoreCells('ov', $('ovCores'), cpu.per_core);
    setText('ovCoreBadge', `${cpu.cores} νήματα`);

    // Mini disk card
    setText('ovDiskBadge', storage.bus || 'Δίσκος');
    setText('ovDiskModel', storage.model || '—');
    setText(
      'ovDiskUsageLabel',
      volume ? `${fmtBytes(volume.used, 1)} / ${fmtBytes(volume.total, 0)}` : '—'
    );
    setText('ovDiskPct', fmtPct(diskPercent));
    $('ovDiskBar').style.width = `${diskPercent}%`;
    const diskPill = $('ovTempPill');
    const storageTemp = storage.temp_c;
    const storageInfo = tempState(storageTemp, storage.temp_warn_c, storage.temp_crit_c);
    diskPill.classList.toggle('hot', Boolean(storageTemp != null && storageInfo.hot));
    diskPill.classList.toggle('na', storageTemp == null);
    setText('ovDiskTemp', fmtTemp(storageTemp));
    setText('ovDiskTempState', storageTemp == null ? 'N/A' : storageInfo.label);
    setText('ovDiskRead', fmtRate(storage.read_bps));
    setText('ovDiskWrite', fmtRate(storage.write_bps));

    // Mini network card
    const active = network.active;
    setText('ovNetDown', fmtRate(network.down_bps));
    setText('ovNetUp', fmtRate(network.up_bps));
    setText(
      'ovNetBadge',
      active ? (active.speed_mbps > 0 ? `${active.speed_mbps} Mbps` : 'Ενεργό') : 'Εκτός'
    );
    setText(
      'ovNetFoot',
      active
        ? `${active.name}${active.ipv4 && active.ipv4.length ? ` · ${active.ipv4[0]}` : ' · χωρίς IP'}`
        : 'Δεν υπάρχει ενεργή σύνδεση'
    );
  }

  /* ------------------------------------------------------------ Render: CPU */

  function renderCpuView(snapshot) {
    const { cpu, memory, temperature } = snapshot;
    const info = state.staticInfo;
    const load = clamp(toNumber(cpu.percent), 0, 100);
    const loadInfo = loadLabel(load);

    setRing('ringCpuBig', load);
    setText('cpuBigValue', fmtRing(load));
    setText('cpuBigState', loadInfo.label);
    setText('cpuMhz', cpu.mhz > 0 ? `${fmtNumber(cpu.mhz, 0)} MHz` : '—');
    setText('cpuPhys', info && info.physical_cores ? String(info.physical_cores) : '—');
    setText('cpuLogical', info && info.logical_cores ? String(info.logical_cores) : String(cpu.cores || '—'));
    setText('cpuCoresBadge', `${cpu.cores} νήματα`);
    renderCoreCells('cpu', $('cpuCoresGrid'), cpu.per_core);

    const cpuTemp = cpu.temp_c;
    const cpuTempElement = $('cpuTempValue');
    if (cpuTemp != null) {
      cpuTempElement.classList.remove('na');
      cpuTempElement.innerHTML = `${fmtNumber(cpuTemp, 1)}<span class="unit">°C</span>`;
      setText('cpuTempState', `Πηγή: ${cpu.temp_source || 'αισθητήρας CPU'}`);
    } else {
      cpuTempElement.classList.add('na');
      cpuTempElement.textContent = 'N/A';
      setText(
        'cpuTempState',
        info && info.is_admin ? 'Δεν βρέθηκε συμβατός αισθητήρας' : 'Απαιτούνται δικαιώματα διαχειριστή'
      );
    }

    const ssdTemp = temperature.storage_c;
    setText('cpuSsdTemp', fmtTemp(ssdTemp));
    $('cpuSsdTemp').classList.toggle('na', ssdTemp == null);
    $('cpuSsdTempBar').style.width = ssdTemp == null ? '0%' : `${clamp(ssdTemp, 0, 100)}%`;

    setText('cpuHistNow', fmtPct(load));
    setText('cpuHistRam', fmtPct(memory.percent));
    renderTopProcesses(Array.isArray(snapshot.processes) ? snapshot.processes : []);
  }

  function renderTopProcesses(processes) {
    const container = $('cpuTopProcs');
    if (!processes.length) {
      container.innerHTML = '<div class="empty-mini">Φόρτωση διεργασιών…</div>';
      return;
    }
    container.innerHTML = processes
      .slice(0, 6)
      .map((process, index) => {
        const cpu = clamp(toNumber(process.cpu), 0, 100);
        return (
          '<div class="top-proc">' +
          `<span class="rank">${index + 1}</span>` +
          '<div class="p-main">' +
          `<span class="p-name" title="${esc(process.name)}">${esc(process.name)}</span>` +
          `<span class="p-track"><span style="width:${cpu}%"></span></span>` +
          '</div>' +
          '<div class="p-val">' +
          `<b>${fmtNumber(process.cpu, 1)}%</b>` +
          `<small>${fmtBytes(process.memory, 0)}</small>` +
          '</div></div>'
        );
      })
      .join('');
  }

  /* --------------------------------------------------------- Render: memory */

  function renderMemoryView(snapshot) {
    const { memory, storage } = snapshot;

    setRing('ringRamBig', memory.percent);
    setText('memBigValue', fmtRing(memory.percent));
    setText('memBigTitle', `${fmtBytes(memory.used, 1)} / ${fmtBytes(memory.total, 0)}`);
    setText('memAvailable', fmtBytes(memory.available, 1));
    setText('memCache', fmtBytes(memory.cache, 1));
    setText('memHistNow', fmtPct(memory.percent));
    const commitPercent =
      memory.commit_limit > 0 ? clamp((100 * memory.commit_used) / memory.commit_limit, 0, 100) : 0;
    setText('memCommit', `${fmtBytes(memory.commit_used, 1)} / ${fmtBytes(memory.commit_limit, 0)}`);
    $('memCommitBar').style.width = `${commitPercent}%`;
    const commitBar = $('memCommitBar').parentElement;
    commitBar.classList.toggle('alert', commitPercent >= 90);
    setText('memChipUsed', `Σε χρήση ${fmtBytes(memory.used, 1)}`);
    setText('memChipCommit', `Commit ${fmtPct(commitPercent)}`);

    // Disk hero
    setText('diskBusBadge', storage.bus || 'Δίσκος');
    setText('diskModel', storage.model || '—');
    const storageTemp = storage.temp_c;
    const storageInfo = tempState(storageTemp, storage.temp_warn_c, storage.temp_crit_c);
    const tempBig = $('diskTempBig');
    tempBig.classList.toggle('na', storageTemp == null);
    tempBig.textContent = fmtTemp(storageTemp);
    tempBig.parentElement.classList.toggle('hot', Boolean(storageTemp != null && storageInfo.hot));
    setText('diskSize', storage.size > 0 ? fmtBytes(storage.size, 0) : '—');
    setText('diskTempState', storageTemp == null ? 'Μη διαθέσιμη' : storageInfo.label);
    setText('diskRates', `↓ ${fmtRate(storage.read_bps)} · ↑ ${fmtRate(storage.write_bps)}`);
    setText('diskReadNow', fmtRate(storage.read_bps));
    setText('diskWriteNow', fmtRate(storage.write_bps));

    // Volumes
    const volumes = snapshot.volumes || [];
    $('diskVolumes').innerHTML = volumes.length
      ? volumes.map(volumeRowHtml).join('')
      : '<div class="empty-mini">Δεν βρέθηκαν τόμοι</div>';
  }

  function volumeRowHtml(volume) {
    const percent = clamp(toNumber(volume.percent), 0, 100);
    const barClass = percent >= 90 ? ' alert' : percent >= 78 ? ' warm' : '';
    return (
      '<div class="volume-row">' +
      '<div class="volume-head">' +
      `<span class="volume-letter">${esc(volume.letter)}</span>` +
      `<span class="volume-name">${esc(volume.label || 'Τοπικός δίσκος')}${volume.is_system ? ' · Σύστημα' : ''}</span>` +
      `<span class="volume-fs">${esc(volume.fs || '—')}</span>` +
      `<span class="volume-free">${fmtBytes(volume.free, 1)} ελεύθερα</span>` +
      '</div>' +
      `<div class="cap-row"><span>${fmtBytes(volume.used, 1)} από ${fmtBytes(volume.total, 1)}</span><b>${fmtPct(percent)}</b></div>` +
      `<div class="cap-bar${barClass}"><span style="width:${percent}%"></span></div>` +
      '</div>'
    );
  }

  /* -------------------------------------------------------- Render: network */

  function renderNetworkView(snapshot) {
    const network = snapshot.network;
    const active = network.active;
    setText('netDownBig', fmtRate(network.down_bps));
    setText('netUpBig', fmtRate(network.up_bps));
    setText('netRecvTotal', fmtBytes(network.total_recv, 1));
    setText('netSentTotal', fmtBytes(network.total_sent, 1));
    setText('netDownNow', fmtRate(network.down_bps));
    setText('netUpNow', fmtRate(network.up_bps));

    const isUp = Boolean(active && active.is_up);
    const statusDot = $('netStatusDot');
    statusDot.classList.toggle('up', isUp);
    statusDot.classList.toggle('down', !isUp);
    setText(
      'netStatusText',
      active ? `${active.name} · ${isUp ? 'Σε σύνδεση' : 'Εκτός σύνδεσης'}` : 'Χωρίς ενεργό σύνδεση'
    );

    if (active) {
      setText('netConnName', active.name);
      setText('netSpeed', active.speed_mbps > 0 ? `${active.speed_mbps} Mbps` : 'Άγνωστη ταχύτητα');
      setText('netIp', active.ipv4 && active.ipv4.length ? active.ipv4.join(', ') : '—');
      setText('netIpv6', active.ipv6 || '—');
      setText('netLinkState', active.is_up ? 'Ενεργή' : 'Ανενεργή');
    } else {
      setText('netConnName', 'Δεν υπάρχει ενεργός προσαρμογέας');
      setText('netSpeed', '—');
      setText('netIp', '—');
      setText('netIpv6', '—');
      setText('netLinkState', '—');
    }

    const adapters = network.adapters || [];
    setText('netAdapterCount', `${adapters.length} ${adapters.length === 1 ? 'προσαρμογέας' : 'προσαρμογείς'}`);
    const header =
      '<div class="adapter-row head"><span>Προσαρμογέας</span><span>Διεύθυνση IP</span>' +
      '<span>Ταχύτητα</span><span>Ροή τώρα</span><span>Σύνολο</span></div>';
    const rows = adapters
      .map((adapter) => {
        const ip = adapter.ipv4 && adapter.ipv4.length ? adapter.ipv4.join(', ') : adapter.ipv6 || '—';
        const totalsTitle =
          `Συνολικά: λήψη ${fmtBytes(adapter.total_recv, 1)}, αποστολή ${fmtBytes(adapter.total_sent, 1)}`;
        return (
          '<div class="adapter-row">' +
          `<span class="adapter-name" title="${esc(adapter.name)}">` +
          `<i class="status-dot ${adapter.is_up ? 'up' : 'down'}"></i>${esc(adapter.name)}</span>` +
          `<span class="adapter-ip" title="${esc(ip)}">${esc(ip)}</span>` +
          `<span class="adapter-speed">${adapter.speed_mbps > 0 ? `${adapter.speed_mbps} Mbps` : '—'}</span>` +
          `<span class="adapter-rates"><span class="d">↓ ${fmtRate(adapter.down_bps)}</span>` +
          `<span class="u">↑ ${fmtRate(adapter.up_bps)}</span></span>` +
          `<span class="adapter-total" title="${esc(totalsTitle)}">↓ ${fmtBytes(adapter.total_recv, 1)} · ↑ ${fmtBytes(adapter.total_sent, 1)}</span>` +
          '</div>'
        );
      })
      .join('');
    $('netAdapters').innerHTML = adapters.length
      ? header + rows
      : '<div class="empty-mini">Δεν εντοπίστηκαν προσαρμογείς δικτύου.</div>';
  }

  /* ------------------------------------------------------ Render: processes */

  function avatarFor(name) {
    let hash = 0;
    for (let index = 0; index < name.length; index += 1) {
      hash = (hash * 31 + name.charCodeAt(index)) >>> 0;
    }
    const colors = AVATAR_COLORS[hash % AVATAR_COLORS.length];
    const base = name.replace(/\.exe$/i, '');
    const initial = (base.match(/[a-z0-9α-ω]/i) || ['?'])[0].toUpperCase();
    return { initial, colors };
  }

  function updateSortHeaders() {
    document.querySelectorAll('.proc-table th.sortable').forEach((header) => {
      const active = header.dataset.sort === state.procSort;
      header.classList.toggle('active', active);
      const arrow = header.querySelector('.sort-arrow');
      if (arrow) arrow.textContent = active ? '▼' : '';
    });
    setText('procSortLabel', state.procSort === 'memory' ? 'Μνήμη' : 'CPU');
  }

  function renderProcesses() {
    if (state.view !== 'processes') return;
    const tbody = $('procTbody');
    const empty = $('procEmpty');
    const query = state.procSearch;
    let items = state.processes.slice();

    if (query) {
      items = items.filter(
        (process) =>
          process.name.toLowerCase().includes(query) || String(process.pid).startsWith(query)
      );
    }
    items.sort((a, b) => {
      if (state.procSort === 'memory') {
        return b.memory - a.memory || b.cpu - a.cpu || a.name.localeCompare(b.name);
      }
      return b.cpu - a.cpu || b.memory - a.memory || a.name.localeCompare(b.name);
    });

    if (!state.processesLoaded) {
      tbody.innerHTML = '';
      empty.textContent = 'Φόρτωση διεργασιών…';
      empty.classList.remove('hidden');
      return;
    }
    if (!items.length) {
      tbody.innerHTML = '';
      empty.textContent = query
        ? 'Δεν βρέθηκαν διεργασίες με αυτό το όνομα.'
        : 'Δεν βρέθηκαν ενεργές διεργασίες.';
      empty.classList.remove('hidden');
      return;
    }
    empty.classList.add('hidden');

    const maxMemory = items.reduce((max, process) => Math.max(max, toNumber(process.memory)), 1);
    tbody.innerHTML = items
      .map((process, index) => {
        const cpu = clamp(toNumber(process.cpu), 0, 100);
        const memory = Math.max(0, toNumber(process.memory));
        const memoryWidth = clamp((100 * memory) / maxMemory, 2, 100);
        const avatar = avatarFor(process.name);
        const memoryDigits = memory >= GIB ? 1 : 0;
        return (
          '<tr>' +
          `<td class="col-rank">${index + 1}</td>` +
          '<td class="col-name"><div class="proc-name-cell">' +
          `<span class="proc-avatar" style="background:linear-gradient(135deg, ${avatar.colors[0]}, ${avatar.colors[1]})">${esc(avatar.initial)}</span>` +
          `<span class="proc-name" title="${esc(process.name)}">${esc(process.name)}</span>` +
          '</div></td>' +
          `<td class="col-pid">${process.pid}</td>` +
          `<td class="col-cpu"><div class="cpu-cell${cpu >= 50 ? ' hot' : ''}">` +
          `<span class="mini-track"><span style="width:${cpu}%"></span></span>` +
          `<b>${fmtNumber(cpu, 1)}%</b></div></td>` +
          `<td class="col-mem"><div class="mem-cell">` +
          `<span class="mini-track"><span style="width:${memoryWidth}%"></span></span>` +
          `<b title="${fmtBytes(memory, 1)}">${fmtBytes(memory, memoryDigits)}</b></div></td>` +
          '</tr>'
        );
      })
      .join('');
  }

  /* ------------------------------------------------------- Render: snapshot */

  function updateUptime(snapshot) {
    if (!snapshot) {
      setText('ovUptime', '—');
      setText('infoUptime', '—');
      return;
    }
    const extra = state.paused ? 0 : Math.max(0, Date.now() / 1000 - toNumber(snapshot.timestamp));
    const text = fmtUptime(toNumber(snapshot.uptime_seconds) + extra);
    setText('ovUptime', text);
    setText('infoUptime', text);
  }

  function renderSnapshot(snapshot) {
    renderOverview(snapshot);
    renderCpuView(snapshot);
    renderMemoryView(snapshot);
    renderNetworkView(snapshot);
    renderBattery(snapshot.battery);
    renderProcesses();
    updateCoreBadge(snapshot.core);
    renderModalNote();
    updateUptime(snapshot);
    setText('navProcessCount', fmtCount(snapshot.process_count));
    setText('procCount', snapshot.process_count > 0 ? fmtNumber(snapshot.process_count, 0) : '—');
  }

  /* ---------------------------------------------------------- Polling loop */

  function setLive(mode) {
    const pill = $('livePill');
    const text = $('liveText');
    pill.classList.toggle('paused', mode === 'paused');
    pill.classList.toggle('error', mode === 'error');
    if (mode === 'live') text.textContent = 'LIVE';
    else if (mode === 'paused') text.textContent = 'ΣΕ ΠΑΥΣΗ';
    else if (mode === 'error') text.textContent = 'ΣΦΑΛΜΑ';
    else text.textContent = 'ΦΟΡΤΩΣΗ';
  }

  function onSnapshotError(error) {
    console.warn('Snapshot failed', error);
    state.failed = true;
    setLive(state.paused ? 'paused' : 'error');
  }

  async function tick() {
    if (!state.api || state.paused || state.busy) return;
    state.busy = true;
    const includeProcesses = state.view === 'processes' || state.view === 'cpu';
    try {
      const snapshot = await state.api.snapshot(includeProcesses);
      if (snapshot && typeof snapshot === 'object' && snapshot.cpu && snapshot.memory) {
        state.failed = false;
        state.snapshot = snapshot;
        if (Array.isArray(snapshot.processes) && snapshot.processes.length > 0) {
          state.processes = snapshot.processes;
          state.processesLoaded = true;
        }
        pushHistory(snapshot);
        renderSnapshot(snapshot);
        updateCharts();
        if (!state.paused) setLive('live');
      } else {
        onSnapshotError(new Error('invalid snapshot payload'));
      }
    } catch (error) {
      onSnapshotError(error);
    } finally {
      state.busy = false;
      scheduleNext();
    }
  }

  function scheduleNext(delay) {
    clearTimeout(state.pollTimer);
    if (state.paused || !state.api) return;
    const wait = delay == null ? state.settings.interval : delay;
    state.pollTimer = setTimeout(() => {
      tick();
    }, wait);
  }

  function refreshNow() {
    if (state.paused || !state.api) return;
    clearTimeout(state.pollTimer);
    if (!state.busy) tick();
  }

  /* ------------------------------------------------------------- UI events */

  function togglePause() {
    state.paused = !state.paused;
    $('pauseBtn').querySelector('.icon-pause').classList.toggle('hidden', state.paused);
    $('pauseBtn').querySelector('.icon-play').classList.toggle('hidden', !state.paused);
    const label = state.paused ? 'Συνέχιση ανανέωσης' : 'Παύση ανανέωσης';
    $('pauseBtn').title = label;
    $('pauseBtn').setAttribute('aria-label', label);
    if (state.paused) {
      clearTimeout(state.pollTimer);
      setLive('paused');
      showToast('Η ανανέωση τέθηκε σε παύση');
    } else {
      setLive(state.snapshot ? 'live' : 'loading');
      showToast('Η ανανέωση συνεχίστηκε');
      refreshNow();
    }
  }

  function switchView(view) {
    if (!VIEWS.includes(view)) return;
    state.view = view;
    document.querySelectorAll('.nav-item[data-view]').forEach((button) => {
      button.classList.toggle('active', button.dataset.view === view);
    });
    document.querySelectorAll('.view').forEach((section) => {
      section.classList.toggle('active', section.dataset.view === view);
    });
    $('content').scrollTop = 0;
    Object.values(state.charts).forEach((chart) => chart && chart.render());
    if (state.snapshot) renderSnapshot(state.snapshot);
    renderProcesses();
    refreshNow();
  }

  function setMaximizedIcon(maximized) {
    const button = $('maxBtn');
    button.querySelector('.icon-max').classList.toggle('hidden', maximized);
    button.querySelector('.icon-restore').classList.toggle('hidden', !maximized);
    const label = maximized ? 'Επαναφορά' : 'Μεγιστοποίηση';
    button.title = label;
    button.setAttribute('aria-label', label);
  }

  async function windowAction(action) {
    if (!state.api) return;
    try {
      const result = await state.api.window_control(action, false);
      if (action === 'maximize' && result && result.ok) {
        setMaximizedIcon(Boolean(result.maximized));
      }
    } catch (error) {
      console.warn('Window action failed', error);
    }
  }

  async function syncWindowState() {
    if (!state.api) return;
    try {
      const result = await state.api.window_control('state');
      if (result && result.ok) setMaximizedIcon(Boolean(result.maximized));
    } catch (error) {
      console.warn('Window state sync failed', error);
    }
  }

  function openSettings() {
    $('settingsModal').classList.add('open');
    $('settingsModal').setAttribute('aria-hidden', 'false');
  }

  function closeSettings() {
    $('settingsModal').classList.remove('open');
    $('settingsModal').setAttribute('aria-hidden', 'true');
  }

  function bindEvents() {
    document.querySelectorAll('.nav-item[data-view]').forEach((button) => {
      button.addEventListener('click', () => switchView(button.dataset.view));
    });
    document.querySelectorAll('[data-goto]').forEach((button) => {
      button.addEventListener('click', () => switchView(button.dataset.goto));
    });
    $('pauseBtn').addEventListener('click', togglePause);

    document.querySelectorAll('.win-btn[data-win]').forEach((button) => {
      button.addEventListener('click', () => windowAction(button.dataset.win));
    });
    $('titleDrag').addEventListener('dblclick', (event) => {
      if (event.target.closest('button')) return;
      windowAction('maximize');
    });

    $('openSettings').addEventListener('click', openSettings);
    $('closeSettings').addEventListener('click', closeSettings);
    $('doneSettings').addEventListener('click', closeSettings);
    $('settingsModal').addEventListener('click', (event) => {
      if (event.target === $('settingsModal')) closeSettings();
    });
    $('themeGrid').addEventListener('click', (event) => {
      const button = event.target.closest('.theme-option');
      if (!button) return;
      applyTheme(button.dataset.theme, true);
      showToast(`Θέμα: ${THEME_LABELS[button.dataset.theme] || button.dataset.theme}`);
    });
    $('intervalGroup').addEventListener('click', (event) => {
      const button = event.target.closest('button[data-interval]');
      if (!button) return;
      const interval = Number(button.dataset.interval);
      if (interval === state.settings.interval) return;
      applyInterval(interval, true);
      showToast(`Ανανέωση κάθε ${fmtNumber(interval / 1000, 1)} δευτ.`);
    });
    $('pinSwitch').addEventListener('click', () => {
      setPin(!state.settings.pin, true);
      showToast(state.settings.pin ? 'Το παράθυρο καρφιτσώθηκε στην κορυφή' : 'Το παράθυρο ξεκαρφιτσώθηκε');
    });
    $('resetSettings').addEventListener('click', () => {
      applyTheme('aurora', false);
      applyInterval(1000, false);
      setPin(false, false);
      saveSettings();
      showToast('Οι ρυθμίσεις επαναφέρθηκαν');
    });

    $('procSearch').addEventListener('input', (event) => {
      state.procSearch = event.target.value.trim().toLowerCase();
      renderProcesses();
    });
    document.querySelectorAll('.proc-table th.sortable').forEach((header) => {
      header.addEventListener('click', () => {
        const sort = header.dataset.sort === 'memory' ? 'memory' : 'cpu';
        if (state.procSort === sort) return;
        state.procSort = sort;
        updateSortHeaders();
        renderProcesses();
      });
    });

    window.addEventListener('keydown', (event) => {
      if (event.key === 'Escape') closeSettings();
    });

    // Aero snap, Win+Up and double clicks on the frame change the native state
    // without going through our JS bridge, so resync the icon after resizes.
    let resizeTimer = 0;
    window.addEventListener('resize', () => {
      clearTimeout(resizeTimer);
      resizeTimer = setTimeout(syncWindowState, 220);
    });
  }

  function startClock() {
    const update = () => {
      setText('clock', fmtClock(new Date()));
      updateUptime(state.snapshot);
    };
    update();
    state.clockTimer = setInterval(update, 1000);
  }

  function startApp() {
    state.api = window.pywebview.api;
    if (state.settings.pin) setPin(true, false);
    loadStaticInfo();
    refreshNow();
  }

  function boot() {
    loadSettings();
    state.capacity = capacityForInterval(state.settings.interval);
    applyTheme(state.settings.theme, false);
    syncIntervalButtons();
    $('pinSwitch').setAttribute('aria-checked', String(state.settings.pin));
    updateSortHeaders();
    bindEvents();
    initCharts();
    startClock();
    setLive('loading');

    if (window.pywebview && window.pywebview.api) {
      startApp();
    } else {
      window.addEventListener('pywebviewready', startApp, { once: true });
      setTimeout(() => {
        if (!state.api) {
          state.failed = true;
          setLive('error');
          $('liveText').textContent = 'ΧΩΡΙΣ BRIDGE';
        }
      }, 8000);
    }
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', boot);
  } else {
    boot();
  }
})();
