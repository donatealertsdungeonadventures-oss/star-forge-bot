(() => {
  'use strict';

  // ---------- Константы и окружение ----------
  const PRESTIGE_EXP = 0.6;
  const MAX_ARTIFACT_LEVEL_FALLBACK = 5;
  const VALID_TABS = new Set(['forge', 'upgrades', 'shop', 'quests', 'top']);
  const DEV_UID = (() => {
    try {
      const p = new URLSearchParams(location.search).get('dev');
      if (p && /^\d+$/.test(p)) { localStorage.setItem('forge_dev_uid', p); return p; }
      return localStorage.getItem('forge_dev_uid') || '';
    } catch (e) { return ''; }
  })();

  const $ = (sel, root = document) => root.querySelector(sel);
  const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
  const tg = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  const START_PARAM = (() => {
    try {
      const fromTg = tg && tg.initDataUnsafe && tg.initDataUnsafe.start_param;
      if (fromTg) return String(fromTg);
      return new URLSearchParams(location.search).get('start_param') || '';
    } catch (e) { return ''; }
  })();
  const sleep = (ms) => new Promise((res) => setTimeout(res, ms));
  const clamp = (v, a, b) => Math.min(b, Math.max(a, v));
  const safeGet = (k) => { try { return localStorage.getItem(k); } catch (e) { return null; } };
  const safeSet = (k, v) => { try { localStorage.setItem(k, v); } catch (e) {} };

  function escapeHtml(s) {
    return String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
  }
  function hexToRgba(hex, alpha) {
    let h = String(hex || '').replace('#', '');
    if (h.length === 3) h = h.split('').map((c) => c + c).join('');
    if (!/^[0-9a-fA-F]{6}$/.test(h)) return 'rgba(255,180,80,' + alpha + ')';
    const n = parseInt(h, 16);
    return 'rgba(' + ((n >> 16) & 255) + ',' + ((n >> 8) & 255) + ',' + (n & 255) + ',' + alpha + ')';
  }

  // ---------- Форматирование ----------
  function fmt(n) {
    n = Number(n) || 0;
    if (n < 0) return '-' + fmt(-n);
    if (n < 10) return (Math.floor(n * 10) / 10).toFixed(1);
    if (n < 1000) return String(Math.floor(n));
    const units = [[1e12, 'трлн'], [1e9, 'млрд'], [1e6, 'млн'], [1e3, 'тыс.']];
    for (const [v, u] of units) {
      if (n >= v) {
        const q = n / v;
        return (q >= 100 ? String(Math.floor(q)) : (Math.floor(q * 10) / 10).toFixed(1)) + ' ' + u;
      }
    }
    return String(Math.floor(n));
  }
  function fmt1(n) { return (Math.round((Number(n) || 0) * 10) / 10).toFixed(1); }
  function fmtDuration(sec) {
    sec = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h > 0) return h + ' ч ' + m + ' мин';
    if (m > 0) return m + ' мин';
    return s + ' сек';
  }
  function fmtClock(sec) {
    sec = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60), s = sec % 60;
    if (h > 0) return h + ' ч ' + m + ' мин';
    if (m > 0) return m + ' мин ' + (s < 10 ? '0' : '') + s + ' с';
    return s + ' с';
  }
  function fmtShortDur(sec) {
    sec = Math.max(0, Math.round(Number(sec) || 0));
    const h = Math.floor(sec / 3600), m = Math.floor((sec % 3600) / 60);
    if (h > 0) return h + ' ч ' + m + ' мин';
    if (m > 0) return m + ' мин';
    return sec + ' сек';
  }

  // ---------- Иконки (SVG-спрайт из index.html; emoji с сервера не используем) ----------
  const ICON_NAMES = new Set(['hammer', 'anvil', 'furnace', 'bellows', 'flame', 'dust', 'spark', 'star', 'nova', 'bolt', 'energy',
    'chest', 'crown', 'trophy', 'scroll', 'book', 'sound', 'mute', 'moon', 'gift', 'target', 'comet', 'meteor', 'ring',
    'feather', 'constellation', 'heart', 'pollen', 'ladle', 'gem', 'coal', 'pouch', 'mountain', 'check', 'lock', 'refresh']);
  function ic(name, cls) {
    const n = ICON_NAMES.has(name) ? name : 'spark';
    return '<svg class="ico' + (cls ? ' ' + cls : '') + '" aria-hidden="true"><use href="#i-' + n + '"></use></svg>';
  }
  const UP_ICON = { hammer: 'hammer', crucible: 'furnace', anvil: 'anvil', bellows: 'bellows' };
  const ART_ICON = {
    coal: 'coal', copper_ring: 'ring', phoenix_feather: 'feather', comet_shard: 'comet',
    moon_crucible: 'moon', hound_stars: 'constellation', dwarf_heart: 'heart', nova_crown: 'crown',
    nebula_pollen: 'pollen', creator_hammer: 'hammer', creator_ladle: 'ladle', diamond_core: 'gem',
  };
  const CHEST_ICON = { star: 'chest', royal: 'crown', creator: 'trophy' };
  const CHEST_TAG = { star: 'spark', royal: 'crown', creator: 'trophy' };
  const QUEST_ICON = {
    q_taps_50: 'hammer', q_crits_15: 'target', q_dust_500: 'dust', q_upg_5: 'anvil', q_meteors_3: 'meteor',
    q_taps_500: 'hammer', q_chests_3: 'chest', q_dust_20k: 'comet', q_prestige_1: 'nova',
    q_dust_250k: 'star', q_taps_5000: 'crown', q_prestige_5: 'crown',
  };
  const PACK_ICON = { sparks_s: 'spark', sparks_m: 'pouch', sparks_l: 'chest', sparks_xl: 'mountain' };
  function packIcon(p) {
    return PACK_ICON[p.id] || ({ blessing: 'flame', boost: 'bolt', energy: 'energy', sparks: 'spark' }[p.kind] || 'spark');
  }

  // ---------- Состояние ----------
  let S = null;
  let serverOffset = 0;
  let statePerf = 0;
  const interp = { perf: 0, dust: 0, energy: 0 };
  let energyPending = 0;
  let pendingTaps = 0;
  let pendingCrits = 0;
  let tapBusy = false;
  let tapReservedInFlight = 0;
  let netErrorStreak = 0;
  let booted = false;
  let bootErrorShown = false;

  // ---------- Haptic ----------
  function haptic(kind) {
    try {
      if (!tg || !tg.HapticFeedback) return;
      if (kind === 'success' || kind === 'warning' || kind === 'error') tg.HapticFeedback.notificationOccurred(kind);
      else if (kind === 'select') tg.HapticFeedback.selectionChanged();
      else tg.HapticFeedback.impactOccurred(kind || 'light');
    } catch (e) {}
  }

  // ---------- Звук (Web Audio, без файлов) ----------
  let muted = safeGet('forge_mute') === '1';
  let audioCtx = null;
  function ensureAudio() {
    if (muted) return;
    try {
      if (!audioCtx) {
        const AC = window.AudioContext || window.webkitAudioContext;
        if (!AC) return;
        audioCtx = new AC();
      }
      if (audioCtx.state === 'suspended') audioCtx.resume();
    } catch (e) {}
  }
  function tone(freq, dur, type = 'sine', vol = 0.12, slideTo = null, delay = 0) {
    if (muted || !audioCtx) return;
    try {
      const t0 = audioCtx.currentTime + delay;
      const osc = audioCtx.createOscillator();
      const gain = audioCtx.createGain();
      osc.type = type;
      osc.frequency.setValueAtTime(freq, t0);
      if (slideTo) osc.frequency.exponentialRampToValueAtTime(Math.max(20, slideTo), t0 + dur);
      gain.gain.setValueAtTime(0.0001, t0);
      gain.gain.exponentialRampToValueAtTime(vol, t0 + 0.008);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + dur);
      osc.connect(gain).connect(audioCtx.destination);
      osc.start(t0);
      osc.stop(t0 + dur + 0.03);
    } catch (e) {}
  }
  // Сэмплы ElevenLabs лежат в webapp/sounds/sfx/<имя>.mp3.
  // Если файла нет — мягко откатываемся на синтез Web Audio, чтобы звук был всегда.
  const SOUND_DIR = '/static/sounds/sfx/';
  const soundPaths = {
    tap1: 'tap1', tap2: 'tap2', crit: 'crit', crit2: 'crit2', error: 'error', error2: 'error2',
    tick: 'tick', fill: 'fill', sparkle: 'sparkle', miss: 'miss', pierce: 'pierce', page: 'page',
    whoosh: 'whoosh', rocket: 'rocket', bell: 'bell', gong: 'gong', meteor: 'meteor',
    upgrade: 'upgrade', upgrade2: 'upgrade2', upgrade3: 'upgrade3', chest: 'chest',
    drop: 'drop', daily: 'daily', quest: 'quest', coin: 'coin', refill: 'refill',
    inferno: 'inferno', prestige: 'prestige', prestige_low: 'prestige_low',
  };
  const sounds = {};
  let soundsReady = false;
  function loadSounds() {
    if (soundsReady || muted) return;
    soundsReady = true;
    try {
      const sfxSet = (safeGet('forge_sfx_all') === '1');
      const coreNames = new Set(['tap1', 'tap2', 'crit', 'crit2', 'error', 'error2', 'tick', 'click', 'whoosh', 'meteor', 'chest', 'coin', 'upgrade', 'upgrade2']);
      for (const [name, file] of Object.entries(soundPaths)) {
        if (!sfxSet && !coreNames.has(name)) continue;
        const a = new Audio();
        a.preload = 'auto';
        a.src = SOUND_DIR + file + '.mp3';
        a.addEventListener('error', () => { delete sounds[name]; }, { once: true });
        a.load();
        sounds[name] = a;
      }
    } catch (e) {}
  }
  function play(name, vol = 1) {
    if (muted) return false;
    if (!soundsReady) loadSounds();
    const base = sounds[name];
    if (!base) { loadOne(name); return false; }
    try {
      const a = base.cloneNode(true);
      a.volume = Math.max(0, Math.min(1, vol));
      const p = a.play();
      if (p && p.catch) p.catch(() => {});
      return true;
    } catch (e) { return false; }
  }
  function loop(name, ms, vol = 0.8) {
    if (muted) return;
    const base = sounds[name];
    if (!base) return;
    try {
      base.loop = true;
      base.volume = vol;
      const p = base.play();
      if (p && p.catch) p.catch(() => {});
      setTimeout(() => { try { base.pause(); base.currentTime = 0; } catch (e) {} }, ms);
    } catch (e) {}
  }
  function stopAll() {
    try { for (const a of Object.values(sounds)) { a.pause(); a.currentTime = 0; } } catch (e) {}
  }
  function loadOne(name) {
    const file = soundPaths[name];
    if (!file) return;
    try {
      const a = new Audio();
      a.preload = 'auto';
      a.src = SOUND_DIR + file + '.mp3';
      a.addEventListener('error', () => { delete sounds[name]; }, { once: true });
      a.load();
      sounds[name] = a;
    } catch (e) {}
  }
  // нагрузка: при загрузке берём только основные звуки, остальные — по требованию

  const sfx = {
    tap() {
      if (!play(Math.random() < 0.5 ? 'tap1' : 'tap2', 0.9)) { tone(150, 0.07, 'triangle', 0.16, 80); tone(1900, 0.035, 'square', 0.03, 1300); }
    },
    crit() {
      if (!play('crit', 0.95)) { tone(150, 0.09, 'triangle', 0.2, 70); tone(880, 0.08, 'square', 0.06, 1320); tone(1320, 0.14, 'sine', 0.08, 1760, 0.04); }
    },
    empty() {
      if (!play('empty', 0.8)) tone(120, 0.1, 'sawtooth', 0.07, 80);
    },
    meteor() {
      if (!play('meteor', 0.9)) { tone(660, 0.16, 'sine', 0.13, 1100); tone(990, 0.22, 'sine', 0.1, 1480, 0.07); }
    },
    coin() {
      if (!play('coin', 0.9)) { tone(1046, 0.08, 'sine', 0.13); tone(1568, 0.18, 'sine', 0.12, null, 0.06); }
    },
    upgrade() {
      if (!play(Math.random() < 0.5 ? 'upgrade' : 'upgrade2', 0.9)) [392, 523, 659, 784].forEach((f, i) => tone(f, 0.12, 'triangle', 0.13, null, i * 0.055));
    },
    inferno() {
      if (play('inferno', 0.9)) return;
      loop('inferno', 8000, 0.7);
      tone(70, 0.7, 'sawtooth', 0.2, 34); tone(220, 0.5, 'sawtooth', 0.09, 90);
      tone(880, 0.18, 'square', 0.07, 1760, 0.05); tone(1320, 0.24, 'triangle', 0.08, 1980, 0.18);
    },
    drop(rarity) {
      const extra = { common: null, rare: 'sparkle', epic: 'sparkle', legendary: 'prestige' }[rarity];
      if (!play('drop', 0.9)) {
        const seq = { common: [523, 659], rare: [523, 659, 784], epic: [523, 659, 784, 1046], legendary: [392, 523, 659, 784, 1046, 1318] }[rarity] || [523, 659];
        seq.forEach((f, i) => tone(f, 0.16, 'triangle', 0.14, null, i * 0.075));
        if (rarity === 'legendary' || rarity === 'epic') { tone(1568, 0.3, 'sine', 0.1, null, seq.length * 0.075); tone(2093, 0.35, 'sine', 0.08, null, seq.length * 0.075 + 0.06); }
      }
      if (extra) setTimeout(() => play(extra, 0.85), 160);
    },
    chest() {
      if (!play('chest', 0.95)) [523, 659, 784, 1046].forEach((f, i) => tone(f, 0.16, 'triangle', 0.13, null, i * 0.06));
    },
    daily() { if (!play('daily', 0.9)) { tone(523, 0.14, 'sine', 0.13); tone(784, 0.24, 'sine', 0.1, null, 0.08); } },
    quest() { if (!play('quest', 0.9)) { tone(523, 0.13, 'triangle', 0.13); tone(659, 0.13, 'triangle', 0.13, null, 0.07); tone(784, 0.2, 'triangle', 0.12, null, 0.14); } },
    refill() { if (!play('refill', 0.9)) { tone(440, 0.2, 'sine', 0.12, 880); tone(1320, 0.16, 'triangle', 0.08, null, 0.16); } },
    prestige() { if (!play('prestige', 0.95)) { tone(60, 0.6, 'sawtooth', 0.18, 30); tone(440, 0.4, 'sine', 0.1, 1320, 0.2); tone(1320, 0.5, 'sine', 0.08, null, 0.4); } },
    forge() { if (!play('whoosh', 0.8)) { tone(196, 0.25, 'triangle', 0.18, 98); tone(261, 0.4, 'sine', 0.1, 523, 0.08); } },
    click() { if (!play('click', 0.7)) tone(900, 0.04, 'square', 0.04, 700); },
    error() { if (!play('error', 0.8)) { tone(300, 0.1, 'sawtooth', 0.08, 200); tone(220, 0.16, 'sawtooth', 0.06, 140, 0.09); } },
    tick() { if (!play('tick', 0.6)) tone(1400, 0.03, 'sine', 0.05); },
  };
  function updateMuteBtn() {
    const btn = $('#btn-mute');
    if (!btn) return;
    btn.innerHTML = ic(muted ? 'mute' : 'sound');
    btn.style.color = muted ? 'var(--muted2)' : '';
    btn.setAttribute('aria-label', muted ? 'Включить звук' : 'Выключить звук');
  }
  function toggleMute() {
    muted = !muted;
    safeSet('forge_mute', muted ? '1' : '0');
    updateMuteBtn();
    if (muted) stopAll();
    else { ensureAudio(); loadSounds(); sfx.coin(); }
  }

  // ---------- Тосты ----------
  function toast(msg, cls = '') {
    const root = $('#toast-root');
    if (!root) return;
    const el = document.createElement('div');
    el.className = 'toast' + (cls ? ' ' + cls : '');
    el.textContent = msg;
    while (root.children.length >= 3) root.firstChild.remove();
    root.appendChild(el);
    setTimeout(() => {
      el.classList.add('out');
      setTimeout(() => el.remove(), 280);
    }, 2500);
  }

  // ---------- API ----------
  async function api(path, body, method) {
    const headers = {};
    if (tg && tg.initData) headers['X-Telegram-Init-Data'] = tg.initData;
    else if (DEV_UID) headers['X-Dev-User'] = DEV_UID;
    const opt = { method: method || (body !== undefined ? 'POST' : 'GET'), headers };
    if (body !== undefined) { headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
    let res;
    try { res = await fetch(path, opt); }
    catch (e) { const err = new Error('Нет связи с сервером'); err.network = true; throw err; }
    let data = null;
    try { data = await res.json(); } catch (e) {}
    if (!res.ok || !data || data.ok === false) {
      const err = new Error((data && data.error) || ('Ошибка сервера (' + res.status + ')'));
      err.status = res.status;
      throw err;
    }
    return data;
  }

  // ---------- Интерполяция ----------
  function resetInterp() {
    statePerf = performance.now();
    interp.perf = statePerf;
    interp.dust = S ? Number(S.player.dust) || 0 : 0;
    interp.energy = S ? Number(S.player.energy) || 0 : 0;
  }
  function estNow() { return Date.now() / 1000 + serverOffset; }
  function currentDust() {
    if (!S) return 0;
    const dt = clamp((performance.now() - interp.perf) / 1000, 0, 120);
    return interp.dust + (Number(S.stats.idle_rate) || 0) * dt;
  }
  function sinceState() { return Math.max(0, (performance.now() - statePerf) / 1000); }
  function currentEnergy() {
    if (!S) return 0;
    const dt = clamp((performance.now() - interp.perf) / 1000, 0, 120);
    const max = Number(S.stats.max_energy) || 30;
    return clamp(interp.energy + (Number(S.stats.energy_regen) || 0) * dt - energyPending, 0, max);
  }

  // ---------- Справочники ----------
  function rarInfo(r) {
    const cfg = (S && S.config && S.config.rarities) || {};
    return cfg[r] || { name: r || '', color: '#b9b3a6' };
  }
  function rarColor(r) { return rarInfo(r).color || '#ffa63a'; }
  function artifactById(id) {
    const list = (S && S.config && S.config.artifacts) || [];
    return list.find((a) => a.id === id) || null;
  }
  function maxArtLevel() {
    const c = S && S.config && S.config.constants;
    return (c && Number(c.max_artifact_level)) || MAX_ARTIFACT_LEVEL_FALLBACK;
  }

  // ---------- Модальные окна ----------
  let activeModal = null;
  let pendingIntro = false;
  let pendingOffline = null;
  let dropQueue = [];
  const shownDropIds = new Set();
  let seenPending = false;
  let currentTab = 'forge';
  let pendingRoute = '';

  function syncBackButton() {
    try {
      if (!tg || !tg.BackButton) return;
      if (activeModal || currentTab !== 'forge') {
        if (typeof tg.BackButton.show === 'function') tg.BackButton.show();
      } else if (typeof tg.BackButton.hide === 'function') {
        tg.BackButton.hide();
      }
    } catch (e) {}
  }

  function setModal(kind, html) {
    activeModal = kind;
    const root = $('#modal-root');
    root.innerHTML = html;
    const bd = root.querySelector('.modal-backdrop');
    if (bd) {
      bd.addEventListener('click', (e) => {
        if (e.target === bd && activeModal !== 'drop' && activeModal !== 'busy') closeModal();
      });
    }
    syncBackButton();
  }
  function closeModal() {
    activeModal = null;
    const root = $('#modal-root');
    if (root) root.innerHTML = '';
    tryShowNextModal();
    if (!activeModal && pendingRoute) applyPendingRoute();
    syncBackButton();
  }
  function hardCloseModal() {
    activeModal = null;
    const root = $('#modal-root');
    if (root) root.innerHTML = '';
    syncBackButton();
  }
  function applyPendingRoute() {
    const route = pendingRoute;
    pendingRoute = '';
    if (route) resolveRoute(route);
  }
  function enqueueDrop(d) {
    if (!d || d.id == null) return;
    const k = Number(d.id);
    if (shownDropIds.has(k)) return;
    shownDropIds.add(k);
    dropQueue.push(d);
    seenPending = true;
  }
  async function postSeen() {
    if (!seenPending) return;
    seenPending = false;
    try { await api('/api/drops/seen', {}); } catch (e) {}
  }
  function tryShowNextModal() {
    if (activeModal) return;
    if (pendingIntro) { pendingIntro = false; showIntroModal(); return; }
    if (pendingOffline && pendingOffline.gain > 0) { showOfflineModal(pendingOffline); pendingOffline = null; return; }
    if (dropQueue.length) { showDropModal(dropQueue.shift()); return; }
    if (seenPending) postSeen();
  }

  const RULES_HTML = [
    ['anvil', '<b>Куй по наковальне</b> — каждый удар даёт пыль и жар.'],
    ['target', 'Лови бегунок в <b>золотой дуге</b> — идеальный удар: крит и вдвое больше жара.'],
    ['flame', 'Набери <b>100% жара</b> — включится <b>Пекло ×5</b>: 8 секунд ударов без энергии.'],
    ['meteor', 'Хватай <b>метеоры</b> — они приносят пыль, энергию и жар.'],
    ['hammer', 'Прокачивай <b>молот, горнило, наковальню и меха</b>. Горнило куёт пыль даже пока ты офлайн (до 8 часов).'],
    ['chest', 'Открывай <b>ларцы</b> за искры: 12 артефактов четырёх редкостей усиливают кузницу навсегда.'],
    ['nova', 'Соверши <b>Сверхновую</b> — начни заход заново и получи Тёмную материю: +10% ко всей пыли навсегда.'],
  ];
  function rulesListHtml() {
    return RULES_HTML.map(([i, t]) => '<li>' + ic(i) + '<span>' + t + '</span></li>').join('');
  }
  function showIntroModal() {
    safeSet('forge_intro_v1', '1');
    setModal('intro',
      '<div class="modal-backdrop"><div class="modal">' +
        '<div class="modal-emblem">' + ic('anvil') + '</div>' +
        '<h3>Добро пожаловать в Кузницу!</h3>' +
        '<p>Ты — подмастерье звёздного кузнеца. Разожги горнило и выкуй свою первую звезду.</p>' +
        '<ul class="intro-list">' + rulesListHtml() + '</ul>' +
        '<div class="modal-btns"><button class="btn btn-buy" id="intro-ok" type="button">' + ic('hammer') + 'Начать ковку</button></div>' +
      '</div></div>');
    const b = $('#intro-ok');
    if (b) b.addEventListener('click', closeModal);
  }
  function openHelpModal() {
    if (activeModal) return;
    setModal('help',
      '<div class="modal-backdrop"><div class="modal">' +
        '<div class="modal-emblem">' + ic('book') + '</div>' +
        '<h3>Как играть</h3>' +
        '<ul class="intro-list">' + rulesListHtml() + '</ul>' +
        '<p>Покупки за <b>Telegram Stars</b> зачисляются сразу. Если что-то пошло не так — напиши в поддержку бота.</p>' +
        '<div class="modal-btns"><button class="btn btn-buy" id="help-ok" type="button">Понятно</button></div>' +
      '</div></div>');
    const b = $('#help-ok');
    if (b) b.addEventListener('click', closeModal);
  }

  function profileLink() {
    const uname = String((S && S.bot_username) || 'startforgebot').replace(/^@/, '');
    const uid = (S && S.player && S.player.id) || '';
    return 'https://t.me/' + uname + '?start=ref_' + uid;
  }
  function shareInvite() {
    const link = profileLink();
    const text = 'Куй звёзды в Star Forge! Открывай игру по ссылке — бонусные искры новым игрокам.';
    const url = 'https://t.me/share/url?url=' + encodeURIComponent(link) + '&text=' + encodeURIComponent(text);
    try {
      if (tg && typeof tg.openTelegramLink === 'function') { tg.openTelegramLink(url); return; }
    } catch (e) {}
    window.open(url, '_blank');
  }
  async function copyProfileLink() {
    const link = profileLink();
    try {
      if (navigator.clipboard && typeof navigator.clipboard.writeText === 'function') {
        await navigator.clipboard.writeText(link);
      } else {
        const ta = document.createElement('textarea');
        ta.value = link;
        ta.style.position = 'fixed';
        ta.style.opacity = '0';
        document.body.appendChild(ta);
        ta.focus();
        ta.select();
        document.execCommand('copy');
        ta.remove();
      }
      toast('Ссылка-приглашение скопирована', 'good');
      haptic('success');
    } catch (e) {
      toast('Не удалось скопировать — выдели ссылку вручную', 'bad');
    }
  }
  function openProfileModal() {
    if (!S || activeModal) return;
    const p = S.player || {};
    const cfg = (S.config && S.config.constants) || {};
    const bonusFriend = Number(cfg.referral_bonus) || 100;
    const bonusMe = Number(cfg.referral_referrer_bonus) || 150;
    const invited = Number(p.referral_count) || 0;
    const arts = Object.keys(S.artifacts || {}).length;
    const link = profileLink();
    const card = (label, value) =>
      '<div class="profile-stat"><span>' + label + '</span><b>' + value + '</b></div>';
    setModal('profile',
      '<div class="modal-backdrop"><div class="modal profile-modal">' +
        '<div class="profile-head">' +
          '<div class="modal-emblem">' + ic('crown') + '</div>' +
          '<h3>' + escapeHtml(p.name || 'Безымянный кузнец') + '</h3>' +
          (p.username ? '<div class="profile-username">@' + escapeHtml(p.username) + '</div>' : '') +
          '<div class="profile-rank" id="profile-rank">Определяем место в Зале славы…</div>' +
        '</div>' +
        '<div class="profile-grid">' +
          card('Пыль', fmt(p.dust)) +
          card('Искры', fmt(p.sparks)) +
          card('Всего пыли', fmt(p.total_dust)) +
          card('Сверхновых', String(Number(p.prestige_count) || 0)) +
          card('Артефактов', String(arts)) +
          card('Приглашено друзей', String(invited)) +
          card('Ударов', fmt(p.taps)) +
          card('Критов', fmt(p.crits)) +
        '</div>' +
        '<div class="ref-box">' +
          '<div class="ref-title">Приглашай друзей и получай искры</div>' +
          '<div class="ref-link" id="profile-ref-link">' + escapeHtml(link) + '</div>' +
          '<div class="ref-meta">Тебе <b>+' + bonusMe + ' искр</b> · другу <b>+' + bonusFriend +
            ' искр</b> · уже приглашено: <b>' + invited + '</b></div>' +
        '</div>' +
        '<div class="modal-btns">' +
          '<button class="btn btn-buy btn-sm" id="profile-invite" type="button">' + ic('gift') + 'Пригласить</button>' +
          '<button class="btn btn-ghost btn-sm" id="profile-copy" type="button">Скопировать ссылку</button>' +
        '</div>' +
        '<div class="modal-btns">' +
          '<button class="btn btn-ghost btn-sm" id="profile-close" type="button">Закрыть</button>' +
        '</div>' +
      '</div></div>');
    const inviteBtn = $('#profile-invite');
    if (inviteBtn) inviteBtn.addEventListener('click', shareInvite);
    const copyBtn = $('#profile-copy');
    if (copyBtn) copyBtn.addEventListener('click', copyProfileLink);
    const closeBtn = $('#profile-close');
    if (closeBtn) closeBtn.addEventListener('click', closeModal);
    (async () => {
      try {
        const lb = await api('/api/leaderboard');
        const el = $('#profile-rank');
        if (!el || activeModal !== 'profile') return;
        if (lb && lb.me) el.textContent = 'Место #' + lb.me.rank + ' из ' + (Number(lb.total_players) || 0);
        else el.textContent = 'Пока без места в Зале славы';
      } catch (e) {
        const el = $('#profile-rank');
        if (el && activeModal === 'profile') el.textContent = 'Зал славы временно недоступен';
      }
    })();
  }

  async function maybeApplyReferral() {
    const m = /^ref_(\d+)$/.exec(START_PARAM || '');
    if (!m) return null;
    const refId = Number(m[1]);
    const key = 'forge_ref_' + refId;
    if (safeGet(key) === '1') return null;
    try {
      const res = await api('/api/referral', { referrer_id: refId });
      safeSet(key, '1');
      return res;
    } catch (e) {
      if (e && e.status === 400) safeSet(key, '1');
      return null;
    }
  }

  function getInitialRoute() {
    try {
      const q = new URLSearchParams(location.search).get('tab') || '';
      if (q) return q;
      if (START_PARAM && !START_PARAM.startsWith('ref_')) return START_PARAM;
    } catch (e) {}
    return '';
  }
  function resolveRoute(route) {
    if (route === 'profile' || route === 'invite') {
      openProfileModal();
    } else if (route === 'daily') {
      switchTab('forge');
      if (S && S.daily && S.daily.available) claimDaily();
    } else if (VALID_TABS.has(route)) {
      switchTab(route);
    }
  }
  function applyInitialRoute() {
    const route = getInitialRoute();
    if (!route) return;
    pendingRoute = route;
    if (!activeModal) applyPendingRoute();
  }

  function showOfflineModal(off) {
    setModal('offline',
      '<div class="modal-backdrop"><div class="modal">' +
        '<div class="modal-emblem">' + ic('moon') + '</div>' +
        '<h3>Горнило не остыло</h3>' +
        '<p>Пока тебя не было (<b>' + escapeHtml(fmtDuration(off.seconds)) + '</b>), горнило продолжало ковать звёздную пыль:</p>' +
        '<div class="offline-gain">' + ic('dust') + '+' + escapeHtml(fmt(off.gain)) + '</div>' +
        '<p>Офлайн-доход копится до 8 часов — прокачивай Горнило, чтобы получать больше.</p>' +
        '<div class="modal-btns"><button class="btn btn-buy" id="off-ok" type="button">Забрать</button></div>' +
      '</div></div>');
    const b = $('#off-ok');
    if (b) b.addEventListener('click', closeModal);
  }
  function showDropModal(d) {
    const a = artifactById(d.artifact_id) || { id: d.artifact_id, name: 'Артефакт', desc: '' };
    const rar = d.rarity || (a && a.rarity) || 'common';
    const info = rarInfo(rar);
    const rc = info.color || '#ffb52e';
    const icon = ART_ICON[a.id] || 'gem';
    const level = Number(d.level) || 1;
    const status = d.compensation
      ? ('Максимальный уровень — компенсация +' + d.compensation + ' искр')
      : (d.is_new ? 'Новый артефакт в коллекции!' : ('Уровень повышен: ' + level + ' / ' + maxArtLevel()));
    setModal('drop',
      '<div class="modal-backdrop"><div class="modal drop-modal" style="--rc:' + rc + ';--rc-soft:' + hexToRgba(rc, .55) + ';--rc-glow:' + hexToRgba(rc, .32) + ';">' +
        '<div class="drop-rays"></div>' +
        '<div class="drop-rarity">' + escapeHtml(info.name || rar) + '</div>' +
        '<div class="drop-medal"><div class="drop-ico">' + ic(icon) + '</div></div>' +
        '<div class="drop-name">' + escapeHtml(a.name) + '</div>' +
        '<div class="drop-desc">' + escapeHtml(a.desc) + '</div>' +
        '<div class="drop-status">' + escapeHtml(status) + '</div>' +
        '<div class="modal-btns"><button class="btn btn-buy" id="drop-ok" type="button">' + (dropQueue.length ? 'Дальше' : 'Отлично') + '</button></div>' +
      '</div></div>');
    sfx.drop(rar);
    haptic('medium');
    const ok = $('#drop-ok');
    if (ok) ok.addEventListener('click', closeModal);
  }

  // ---------- Отрисовка разделов ----------
  function metaUpgrade(key) {
    return ((S && S.config && S.config.upgrades) || []).find((u) => u.key === key) || { key: key, name: key, effect: '' };
  }

  function renderAll() {
    if (!S) return;
    applyRingZone();
    renderUpgrades();
    renderPrestige();
    renderShop();
    renderCollection();
    renderQuests();
    refreshAffordability();
  }

  function renderUpgrades() {
    const list = $('#upgrades-list');
    if (!list) return;
    const order = ['hammer', 'crucible', 'anvil', 'bellows'];
    const pvAll = (S.stats && S.stats.previews) || {};
    list.innerHTML = order.map((key) => {
      const meta = metaUpgrade(key);
      const lvl = Number(S.levels && S.levels[key]) || 0;
      const cost = Number(S.costs && S.costs[key]) || 0;
      const pv = pvAll[key] || {};
      let prev = '';
      if (key === 'hammer') {
        prev = '<b>' + fmt1(pv.now) + '</b><span class="arrow">→</span><b>' + fmt1(pv.next) + '</b> пыли/удар';
      } else if (key === 'crucible') {
        prev = '<b>' + fmt1(pv.now) + '</b><span class="arrow">→</span><b>' + fmt1(pv.next) + '</b> пыли/с';
      } else if (key === 'anvil') {
        const zn = Math.round(Number(pv.zone_now) || 0), zx = Math.round(Number(pv.zone_next) || 0);
        prev = '<b>×' + fmt1(pv.now) + '</b> · <b>' + zn + '°</b><span class="arrow">→</span><b>×' + fmt1(pv.next) + '</b> · <b>' + zx + '°</b>';
      } else if (key === 'bellows') {
        prev = '<b>' + Math.round(Number(pv.now) || 0) + '</b> · <b>' + fmt1(pv.regen_now) + '</b>/с<span class="arrow">→</span><b>' + Math.round(Number(pv.next) || 0) + '</b> · <b>' + fmt1(pv.regen_next) + '</b>/с';
      }
      return '<div class="card upgrade-card" data-upgrade="' + key + '">' +
        '<div class="up-head">' +
          '<div class="up-ico">' + ic(UP_ICON[key] || 'hammer') + '</div>' +
          '<div class="up-info">' +
            '<div class="up-name"><span>' + escapeHtml(meta.name) + '</span><span class="up-lvl">Ур. ' + lvl + '</span></div>' +
            '<div class="up-effect">' + escapeHtml(meta.effect || '') + '</div>' +
            (prev ? '<div class="up-preview">' + prev + '</div>' : '') +
          '</div>' +
          '<button class="btn btn-buy btn-sm up-buy" type="button" data-action="upgrade" data-key="' + key + '" data-cost="' + cost + '" data-cost-kind="dust">' +
            ic('dust') + '<span>' + fmt(cost) + '</span>' +
          '</button>' +
        '</div>' +
      '</div>';
    }).join('');
  }

  function renderPrestige() {
    const box = $('#prestige-card');
    if (!box) return;
    const st = S.stats || {}, p = S.player || {};
    const dm = Number(p.dm) || 0;
    const dmBonus = Number(st.dm_bonus) || 0.1;
    const gain = Number(st.prestige_gain) || 0;
    const run = Number(p.run_dust) || 0;
    const base = Number(st.next_prestige_at) || 50000;
    const prevTarget = gain > 0 ? base * Math.pow(gain, 1 / PRESTIGE_EXP) : 0;
    const nextTarget = base * Math.pow(gain + 1, 1 / PRESTIGE_EXP);
    const prog = clamp((run - prevTarget) / Math.max(1, nextTarget - prevTarget), 0, 1) * 100;
    box.innerHTML =
      '<div class="prestige-card">' +
        '<div class="pr-head">' + ic('nova') + 'Сверхновая</div>' +
        '<div class="pr-text">Расплавь накопленное и стань ярче. Тёмная материя навсегда даёт <b>+' + Math.round(dmBonus * 100) + '%</b> ко всей пыли за каждую единицу. Сейчас: <b>' + dm + '</b> (всего <b>+' + Math.round(dm * dmBonus * 100) + '%</b>).</div>' +
        '<div class="pr-progress">' +
          '<div class="bar"><div class="bar-fill nova-fill" style="width:' + prog.toFixed(1) + '%"></div></div>' +
          '<small>За заход: ' + fmt(run) + ' / ' + fmt(nextTarget) + ' пыли · награда +' + gain + ' Тёмной материи</small>' +
        '</div>' +
        '<button class="btn btn-nova btn-block pr-btn" type="button" data-action="prestige"' + (gain > 0 ? '' : ' disabled') + '>' +
          ic('nova') + (gain > 0 ? ('Совершить Сверхновую: +' + gain) : 'Совершить Сверхновую') +
        '</button>' +
        '<div class="pr-note">Сбросятся пыль, прокачка, жар и накопленное за заход. Останутся артефакты, искры и Тёмная материя.</div>' +
      '</div>';
  }

  function fmtChance(v) {
    const n = Number(v) || 0;
    return Math.abs(n - Math.round(n)) < 0.05 ? String(Math.round(n)) : fmt1(n);
  }

  function renderShop() {
    const chestsEl = $('#chests-list');
    const packsEl = $('#packs-list');
    const donateEl = $('#donate-tiers');
    const cfg = S.config || {};
    if (donateEl) {
      const tiers = (cfg.packs || []).filter((p) => p.kind === 'donate');
      donateEl.innerHTML = tiers.map((p) => {
        const amount = Number(p.amount) || 0;
        return '<button class="donate-tier" type="button" data-action="donate" data-pack="' + escapeHtml(p.id) + '">' +
          '<span class="dt-name">' + escapeHtml(p.name || 'Донат') + '</span>' +
          '<span class="dt-desc">' + escapeHtml(p.desc || '') + '</span>' +
          '<span class="dt-price">' + ic('star') + '<b>' + (Number(p.price) || 0) + '</b>' +
            (amount ? '<span class="dt-bonus">+' + fmt(amount) + ' искр</span>' : '') + '</span>' +
        '</button>';
      }).join('');
    }
    if (chestsEl) {
      chestsEl.innerHTML = (cfg.chests || []).map((c) => {
        const chips = (c.weights || []).map((w) => {
          const info = rarInfo(w.rarity);
          return '<span class="chip r-' + escapeHtml(w.rarity) + '">' + escapeHtml(info.name || w.rarity) + ' ' + fmtChance(w.chance) + '%</span>';
        }).join('');
        const starsLabel = c.stars != null ? Number(c.stars) : 0;
        return '<div class="card chest-card chest-' + escapeHtml(c.id) + '" data-chest-card="' + escapeHtml(c.id) + '">' +
          '<div class="chest-head">' +
            '<div class="chest-ico">' + ic(CHEST_ICON[c.id] || 'chest') +
              '<span class="chest-tag">' + ic(CHEST_TAG[c.id] || 'spark') + '</span>' +
            '</div>' +
            '<div class="chest-info">' +
              '<div class="chest-name">' + escapeHtml(c.name) + '</div>' +
              '<div class="chips">' + chips + '</div>' +
            '</div>' +
          '</div>' +
          '<div class="btn-row">' +
            '<button class="btn btn-buy" type="button" data-action="chest" data-id="' + escapeHtml(c.id) + '" data-cost="' + (Number(c.sparks) || 0) + '" data-cost-kind="sparks">' +
              ic('spark') + '<span>' + fmt(c.sparks) + '</span>' +
            '</button>' +
            '<button class="btn btn-stars" type="button" data-action="buy-pack" data-pack="' + escapeHtml(c.stars_pack || '') + '">' +
              ic('star') + '<span>' + starsLabel + '</span>' +
            '</button>' +
          '</div>' +
        '</div>';
      }).join('');
    }
    if (packsEl) {
      packsEl.innerHTML = (cfg.packs || []).map((p) => {
        const amt = p.amount ? '<span class="pack-amount">+' + fmt(p.amount) + ' искр</span>' : '';
        return '<div class="card pack-card pack-' + escapeHtml(p.kind || 'other') + '" data-pack-card="' + escapeHtml(p.id) + '">' +
          '<div class="pack-ico">' + ic(packIcon(p)) + '</div>' +
          '<div class="pack-body">' +
            '<div class="pack-name"><span>' + escapeHtml(p.name) + '</span>' + amt + '</div>' +
            '<div class="pack-desc">' + escapeHtml(p.desc || '') + '</div>' +
          '</div>' +
          '<button class="btn btn-stars btn-sm pack-btn" type="button" data-action="buy-pack" data-pack="' + escapeHtml(p.id) + '">' +
            ic('star') + '<span>' + (Number(p.price) || 0) + '</span>' +
          '</button>' +
        '</div>';
      }).join('');
    }
  }

  function renderCollection() {
    const grid = $('#collection-grid');
    if (!grid) return;
    const list = (S.config && S.config.artifacts) || [];
    const ownedMap = S.artifacts || {};
    let ownedCount = 0;
    grid.innerHTML = list.map((a) => {
      const lvl = Number(ownedMap[a.id]) || 0;
      if (lvl > 0) ownedCount++;
      const color = rarColor(a.rarity);
      const info = rarInfo(a.rarity);
      const style = '--rc:' + color + ';--rc-soft:' + hexToRgba(color, 0.55) + ';--rc-glow:' + hexToRgba(color, 0.3) + ';';
      return '<div class="art-card ' + (lvl > 0 ? 'owned ' : 'locked ') + escapeHtml(a.rarity) + '" style="' + style + '">' +
        '<div class="art-top">' + ic(ART_ICON[a.id] || 'gem') +
          (lvl > 0 ? '<span class="art-lvl">Ур. ' + lvl + '</span>' : '') +
        '</div>' +
        '<div class="art-name">' + escapeHtml(lvl > 0 ? a.name : '???') + '</div>' +
        '<div class="art-rar">' + escapeHtml(info.name || '') + '</div>' +
        '<div class="art-desc">' + escapeHtml(lvl > 0 ? (a.desc || '') : 'Ещё не найден') + '</div>' +
      '</div>';
    }).join('');
    const cnt = $('#collection-count');
    if (cnt) cnt.textContent = ownedCount + ' / ' + list.length;
  }

  function renderQuests() {
    const listEl = $('#quests-list');
    if (!listEl) return;
    listEl.innerHTML = (S.quests || []).map((q) => {
      const pct = clamp((Number(q.progress) || 0) / Math.max(1, Number(q.target) || 1), 0, 1) * 100;
      const cls = 'card quest-card' + (q.claimable ? ' claimable' : '') + (q.claimed ? ' claimed' : '');
      const doneBadge = q.done ? ('<span class="q-done">' + ic('check') + 'Готово</span>') : '';
      let btn = '';
      if (q.claimable) {
        btn = '<button class="btn btn-buy btn-sm q-btn" type="button" data-action="quest" data-id="' + escapeHtml(q.id) + '">Забрать</button>';
      } else if (q.claimed) {
        btn = '<button class="btn btn-ghost btn-sm q-btn" type="button" disabled>Получено</button>';
      }
      return '<div class="' + cls + '" data-quest="' + escapeHtml(q.id) + '">' +
        '<div class="quest-ico">' + ic(QUEST_ICON[q.id] || 'scroll') + '</div>' +
        '<div class="quest-body">' +
          '<div class="q-title"><span>' + escapeHtml(q.title) + '</span>' + doneBadge + '</div>' +
          '<div class="q-desc">' + escapeHtml(q.desc || '') + '</div>' +
          '<div class="q-progress">' +
            '<div class="bar"><div class="bar-fill quest-fill" style="width:' + pct.toFixed(1) + '%"></div></div>' +
            '<span class="q-count">' + fmt(q.progress) + ' / ' + fmt(q.target) + '</span>' +
          '</div>' +
        '</div>' +
        '<div class="quest-side">' +
          '<span class="q-reward">' + ic('spark') + '+' + (Number(q.reward) || 0) + '</span>' + btn +
        '</div>' +
      '</div>';
    }).join('');
  }

  function refreshAffordability() {
    if (!S) return;
    const dust = currentDust();
    const sparks = Number(S.player.sparks) || 0;
    $$('[data-cost]').forEach((el) => {
      const kind = el.dataset.costKind || 'dust';
      const cost = Number(el.dataset.cost) || 0;
      const have = kind === 'sparks' ? sparks : dust;
      const locked = have + 1e-9 < cost;
      el.classList.toggle('disabled', locked);
      el.disabled = locked;
    });
  }

  async function refreshState() {
    if (!S) return;
    try {
      const st = await api('/api/state');
      applyState(st);
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
    }
  }

  function topRowHtml(r) {
    const rank = Number(r.rank) || 0;
    const rankCls = rank >= 1 && rank <= 3 ? (' r' + rank) : '';
    const rankHtml = rank === 1 ? ic('crown') : escapeHtml(String(rank));
    const uname = r.username ? ('@' + escapeHtml(r.username)) : 'кузнец';
    const pr = Number(r.prestige_count) ? (' · ' + ic('nova') + ' ' + Number(r.prestige_count)) : '';
    return '<div class="top-row' + (r.me ? ' me' : '') + ' fresh">' +
      '<div class="top-rank' + rankCls + '">' + rankHtml + '</div>' +
      '<div class="top-name"><b>' + escapeHtml(r.name || 'Кузнец') + (r.me ? ' (ты)' : '') + '</b>' +
        '<small>' + uname + pr + '</small></div>' +
      '<div class="top-val"><b>' + fmt(r.total_dust) + ic('dust') + '</b><small>всего пыли</small></div>' +
    '</div>';
  }

  async function loadTop() {
    const listEl = $('#top-list');
    const meEl = $('#top-me');
    const subEl = $('#top-sub');
    if (!listEl) return;
    listEl.innerHTML = '<div class="top-empty">Загружаем зал славы…</div>';
    if (meEl) meEl.innerHTML = '';
    try {
      const data = await api('/api/leaderboard');
      const top = data.top || [];
      if (subEl) {
        subEl.textContent = data.total_players
          ? ('Лучшие кузнецы вселенной · ' + data.total_players + ' игроков')
          : 'Лучшие кузнецы вселенной';
      }
      if (meEl && data.me && !top.some((r) => r.me)) meEl.innerHTML = topRowHtml(data.me);
      listEl.innerHTML = top.length
        ? top.map(topRowHtml).join('')
        : '<div class="top-empty">Пока никого нет — стань первым!</div>';
    } catch (e) {
      listEl.innerHTML = '<div class="top-empty">' + escapeHtml(e.message || 'Не удалось загрузить') + '</div>';
    }
  }

  // ---------- Применение состояния ----------
  let busyAction = false;
  let paying = false;
  let hudTick = 0;
  let lastBadgesHtml = '';
  let pendingReservedEnergy = 0;

  function setText(el, val) {
    if (el && el.textContent !== val) el.textContent = val;
  }

  function infernoLive() {
    return !!(S && S.player && (Number(S.player.inferno_until) || 0) > estNow());
  }

  function applyState(st, opts = {}) {
    if (!st || !st.player) return;
    const prevInferno = !!(S && S.player && infernoLive());
    S = st;
    serverOffset = (Number(st.server_time) || Date.now() / 1000) - Date.now() / 1000;
    resetInterp();
    if (st.offline && Number(st.offline.gain) > 0) pendingOffline = st.offline;
    if (opts.initial && !safeGet('forge_intro_v1')) pendingIntro = true;
    (st.drops || []).forEach(enqueueDrop);
    renderAll();
    const nowInferno = infernoLive();
    if (!opts.initial && !prevInferno && nowInferno) onInfernoStart();
    updateHud();
    tryShowNextModal();
  }

  function applyTapResponse(res) {
    if (!S || !res) return;
    if (res.server_time) serverOffset = Number(res.server_time) - Date.now() / 1000;
    if (res.p) Object.assign(S.player, res.p);
    if (res.stats) Object.assign(S.stats, res.stats);
    resetInterp();
    applyRingZone();
    if (res.tap && res.tap.inferno_started) onInfernoStart();
    updateHud();
  }

  // ---------- HUD ----------
  function updateHud() {
    if (!S) return;
    const p = S.player || {}, st = S.stats || {};
    const nowSec = estNow();
    const dust = currentDust();
    const sparks = Number(p.sparks) || 0;
    setText($('#hud-dust'), fmt(dust));
    setText($('#hud-sparks'), fmt(sparks));

    // Энергия
    const maxE = Number(st.max_energy) || 30;
    const en = currentEnergy();
    setText($('#energy-text'), Math.floor(en + 1e-6) + ' / ' + Math.round(maxE));
    const eFill = $('#energy-fill');
    if (eFill) eFill.style.width = (clamp(en / maxE, 0, 1) * 100).toFixed(1) + '%';
    const full = en >= maxE - 0.05;
    const eRow = $('#energy-row');
    if (eRow) eRow.classList.toggle('energy-full', full);
    const refillCost = Number(st.energy_refill_sparks) || 40;
    setText($('#refill-cost'), fmt(refillCost));
    const refillBtn = $('#btn-refill');
    if (refillBtn) {
      const locked = full || en >= maxE - 0.5 || sparks < refillCost;
      refillBtn.disabled = locked;
      refillBtn.classList.toggle('disabled', locked);
    }

    // Жар и Пекло
    const until = Number(p.inferno_until) || 0;
    const inf = until > nowSec;
    const rem = Math.max(0, until - nowSec);
    const heat = clamp(Number(p.heat) || 0, 0, 100);
    setText($('#heat-text'), inf ? 'ПЕКЛО' : (Math.floor(heat + 1e-6) + '%'));
    setText($('#heat-note'), inf ? ('ещё ' + rem.toFixed(1) + ' с') : 'Пекло на 100%');
    const hFill = $('#heat-fill');
    if (hFill) {
      hFill.style.width = (inf ? 100 : heat).toFixed(1) + '%';
      hFill.classList.toggle('inferno', inf);
    }
    const stage = $('#stage');
    if (stage) {
      stage.classList.toggle('inferno', inf);
      stage.classList.toggle('hot', !inf && heat >= 60);
    }
    const banner = $('#inferno-banner');
    if (banner) banner.classList.toggle('hidden', !inf);
    setText($('#inferno-left'), rem.toFixed(1));

    // Мини-статы
    setText($('#stat-tap'), fmt(st.tap_power || 1));
    setText($('#stat-idle'), fmt(st.idle_rate || 0) + '/с');
    setText($('#stat-crit'), '×' + fmt1(st.crit_mult || 2));

    // Ежедневный дар
    const d = S.daily;
    const dbtn = $('#daily-btn');
    if (dbtn && d) {
      const avail = !!d.available;
      const left = avail ? 0 : Math.max(0, (Number(d.next_in) || 0) - sinceState());
      dbtn.classList.toggle('ready', avail);
      dbtn.classList.toggle('done', !avail);
      dbtn.disabled = !avail;
      setText($('#daily-badge'), avail ? 'Забрать' : fmtShortDur(Math.ceil(left)));
      const rew = d.reward || {};
      const sub = avail
        ? ('Серия ' + (Number(d.streak) || 0) + ' → день ' + (Number(d.next_streak) || 1) + ' · +' + (Number(rew.sparks) || 0) + ' искр и +' + fmt(rew.dust || 0) + ' пыли')
        : ('Серия ' + (Number(d.streak) || 0) + ' · следующий через ' + fmtDuration(Math.ceil(left)));
      setText($('#daily-sub'), sub);
    }

    // Бейджи
    const badges = [];
    const boostUntil = Number(p.boost_until) || 0;
    if (boostUntil > nowSec) {
      badges.push('<span class="badge boost">' + ic('bolt') + '×2 пыли · ' + fmtShortDur(Math.ceil(boostUntil - nowSec)) + '</span>');
    }
    if (p.blessing) {
      badges.push('<span class="badge bless">' + ic('flame') + 'Благословение · ×2 пыли</span>');
    }
    const dm = Number(p.dm) || 0;
    if (dm > 0) {
      badges.push('<span class="badge dm">' + ic('nova') + 'Тёмная материя +' + Math.round(dm * (Number(st.dm_bonus) || 0.1) * 100) + '%</span>');
    }
    if ((Number(p.daily_streak) || 0) > 0) {
      badges.push('<span class="badge streak">' + ic('gift') + 'Серия даров: ' + (Number(p.daily_streak) || 0) + '</span>');
    }
    const badgesHtml = badges.join('');
    if (badgesHtml !== lastBadgesHtml) {
      lastBadgesHtml = badgesHtml;
      const box = $('#hud-badges');
      if (box) box.innerHTML = badgesHtml;
    }

    if (++hudTick % 3 === 0) refreshAffordability();
  }

  // ---------- Кузня: кольцо, сцена, частицы ----------
  let fxCanvas = null, fxCtx = null, fxDpr = 1, fxW = 300, fxH = 300;
  let particles = [];
  let lastFrameTs = 0;
  let hitTimer = null;
  let meteorTimer = null;

  function ringPhaseDeg(nowSec) {
    if (!S) return 0;
    const period = Math.max(300, Number(S.stats.ring_period_ms) || 1700) / 1000;
    const ph = ((nowSec % period) + period) % period / period;
    return ph * 360;
  }

  function applyRingZone() {
    if (!S) return;
    const z = clamp(Number(S.stats.crit_zone_deg) || 22, 6, 180);
    const dashes = z.toFixed(2) + ' ' + (360 - z).toFixed(2);
    const rot = 'rotate(' + (270 - z / 2).toFixed(2) + ' 150 150)';
    ['#ring-zone', '#ring-zone-glow'].forEach((sel) => {
      const el = $(sel);
      if (!el) return;
      el.setAttribute('stroke-dasharray', dashes);
      el.setAttribute('transform', rot);
    });
  }

  function resizeFx() {
    if (!fxCanvas) fxCanvas = $('#fx');
    if (!fxCanvas) return;
    if (!fxCtx) fxCtx = fxCanvas.getContext('2d');
    const r = fxCanvas.getBoundingClientRect();
    const w = Math.max(1, Math.round(r.width || 300));
    const h = Math.max(1, Math.round(r.height || 300));
    const dpr = Math.min(2, window.devicePixelRatio || 1);
    if (fxW !== w || fxH !== h || fxDpr !== dpr) {
      fxW = w; fxH = h; fxDpr = dpr;
      fxCanvas.width = Math.round(w * dpr);
      fxCanvas.height = Math.round(h * dpr);
    }
  }

  function spawnSparks(x, y, strong, inferno) {
    const n = strong ? 14 : 5;
    for (let i = 0; i < n; i++) {
      const ang = Math.random() * Math.PI * 2;
      const sp = (strong ? 185 : 110) * (0.35 + Math.random() * 0.9);
      particles.push({
        x: x, y: y,
        vx: Math.cos(ang) * sp,
        vy: Math.sin(ang) * sp - (inferno ? 80 : 35),
        life: 0,
        max: (strong ? 0.62 : 0.4) + Math.random() * 0.26,
        size: (strong ? 2.8 : 1.8) * (0.6 + Math.random() * 0.8),
        hue: (inferno ? 18 : 26) + Math.random() * 28,
        grav: 430,
      });
    }
    if (particles.length > 420) particles.splice(0, particles.length - 420);
  }

  function celebrate() {
    if (!fxW || !fxH) return;
    for (let i = 0; i < 3; i++) {
      spawnSparks(fxW * (0.25 + Math.random() * 0.5), fxH * (0.3 + Math.random() * 0.25), true, true);
    }
  }

  function drawFx(dt) {
    if (!fxCtx) return;
    fxCtx.setTransform(fxDpr, 0, 0, fxDpr, 0, 0);
    fxCtx.clearRect(0, 0, fxW, fxH);

    if (infernoLive() && dt > 0) {
      const add = 38 * dt;
      let count = Math.floor(add + Math.random());
      while (count-- > 0) {
        particles.push({
          x: fxW * 0.5 + (Math.random() - 0.5) * fxW * 0.42,
          y: fxH * (0.84 + Math.random() * 0.07),
          vx: (Math.random() - 0.5) * 28,
          vy: -(55 + Math.random() * 95),
          life: 0,
          max: 0.75 + Math.random() * 0.75,
          size: 1.4 + Math.random() * 1.9,
          hue: 24 + Math.random() * 26,
          grav: -12,
        });
      }
    }

    if (particles.length) {
      fxCtx.globalCompositeOperation = 'lighter';
      for (let i = particles.length - 1; i >= 0; i--) {
        const p = particles[i];
        p.life += dt;
        if (p.life >= p.max) { particles.splice(i, 1); continue; }
        p.vy += p.grav * dt;
        p.vx *= Math.max(0, 1 - 1.6 * dt);
        p.vy *= Math.max(0, 1 - 0.35 * dt);
        p.x += p.vx * dt;
        p.y += p.vy * dt;
        const k = 1 - p.life / p.max;
        fxCtx.fillStyle = 'hsla(' + p.hue.toFixed(0) + ',100%,' + (55 + 28 * k).toFixed(0) + '%,' + (k * k * 0.95).toFixed(3) + ')';
        fxCtx.beginPath();
        fxCtx.arc(p.x, p.y, Math.max(0.3, p.size * (0.45 + k * 0.75)), 0, Math.PI * 2);
        fxCtx.fill();
      }
      fxCtx.globalCompositeOperation = 'source-over';
    }
  }

  function frame(ts) {
    const pointer = $('#ring-pointer');
    if (pointer && S) {
      const deg = ringPhaseDeg(estNow());
      pointer.setAttribute('transform', 'rotate(' + deg.toFixed(2) + ' 150 150)');
    }
    const dt = lastFrameTs ? Math.min(0.06, Math.max(0, (ts - lastFrameTs) / 1000)) : 0.016;
    lastFrameTs = ts;
    drawFx(dt);
    requestAnimationFrame(frame);
  }

  function swingHammer(crit) {
    const h = $('#hammer');
    if (!h) return;
    h.classList.remove('swing', 'swing-crit');
    void h.offsetWidth;
    h.classList.add(crit ? 'swing-crit' : 'swing');
    setTimeout(() => h.classList.remove('swing', 'swing-crit'), 280);
  }

  function flashStage(crit) {
    const stage = $('#stage');
    if (!stage) return;
    stage.classList.remove('hit', 'crit');
    void stage.offsetWidth;
    stage.classList.add('hit');
    if (crit) stage.classList.add('crit');
    if (hitTimer) clearTimeout(hitTimer);
    hitTimer = setTimeout(() => stage.classList.remove('hit', 'crit'), 240);
  }

  function showFloat(x, y, text, cls) {
    const floats = $('#floats');
    if (!floats) return;
    while (floats.children.length >= 26) floats.firstChild.remove();
    const el = document.createElement('div');
    el.className = 'float-text' + (cls ? ' ' + cls : '');
    el.textContent = text;
    el.style.left = clamp(x, 14, fxW - 14).toFixed(1) + 'px';
    el.style.top = clamp(y, 18, fxH - 18).toFixed(1) + 'px';
    el.style.setProperty('--dx', ((Math.random() * 2 - 1) * 22).toFixed(0) + 'px');
    floats.appendChild(el);
    setTimeout(() => el.remove(), 1050);
  }

  function onInfernoStart() {
    sfx.inferno();
    haptic('heavy');
    if (!fxW) resizeFx();
    showFloat(fxW / 2, fxH * 0.38, 'ПЕКЛО ×5', 'big');
    toast('Пекло! Удары в 5 раз сильнее — 8 секунд', 'good');
    celebrate();
  }

  function strike(x, y) {
    if (!S) return;
    const hint = $('#stage-hint');
    if (hint && !hint.classList.contains('fade')) hint.classList.add('fade');
    const inf = infernoLive();
    const phase = ringPhaseDeg(estNow());
    const zone = Math.max(0, Number(S.stats.crit_zone_deg) || 22);
    const dist = Math.min(phase, 360 - phase);
    const crit = dist <= zone / 2 + 1e-9;

    if (!inf && currentEnergy() < 1 - 1e-9) {
      showFloat(x, y - 6, 'Нет энергии', 'empty');
      sfx.empty();
      return;
    }
    if (!inf) {
      energyPending += 1;
      pendingReservedEnergy += 1;
    }
    pendingTaps += 1;
    if (crit) pendingCrits += 1;

    const base = Number(S.stats.tap_power) || 1;
    const cm = Number(S.stats.crit_mult) || 2;
    const im = inf ? (Number(S.stats.inferno_mult) || 5) : 1;
    const gain = base * (crit ? cm : 1) * im;
    showFloat(x + (Math.random() * 10 - 5), y - 10, '+' + fmt(gain), crit ? 'crit' : '');
    swingHammer(crit);
    flashStage(crit);
    spawnSparks(x, y, crit, inf);
    if (crit) {
      sfx.crit();
      haptic('medium');
    } else {
      sfx.tap();
      if (inf) haptic('light');
    }
  }

  async function flushTaps() {
    if (tapBusy || pendingTaps <= 0 || !S) return;
    const n = Math.min(pendingTaps, 50);
    const c = Math.min(pendingCrits, n);
    pendingTaps -= n;
    pendingCrits -= c;
    const reserved = Math.min(pendingReservedEnergy, n);
    pendingReservedEnergy -= reserved;
    tapBusy = true;
    try {
      const res = await api('/api/tap', { taps: n, crits: c });
      energyPending = Math.max(0, energyPending - reserved);
      if (res && res.p) applyTapResponse(res);
      netErrorStreak = 0;
    } catch (e) {
      energyPending = Math.max(0, energyPending - reserved);
      if (e && e.status === 401) {
        showBootError(e.message);
        return;
      }
      netErrorStreak++;
      if (e && e.network) {
        if (netErrorStreak === 1 || netErrorStreak % 10 === 0) toast('Связь потеряна — удары не засчитаны', 'bad');
      } else if (!e || e.status !== 400) {
        if (netErrorStreak === 1) toast((e && e.message) || 'Ошибка', 'bad');
      }
    } finally {
      tapBusy = false;
    }
  }

  // ---------- Метеоры ----------
  function scheduleMeteor(first) {
    if (meteorTimer) clearTimeout(meteorTimer);
    const delay = first ? (9000 + Math.random() * 7000) : (17000 + Math.random() * 16000);
    meteorTimer = setTimeout(spawnMeteor, delay);
  }

  async function catchMeteor(px, py, done) {
    try {
      const res = await api('/api/meteor', {});
      if (res && res.state) applyState(res.state);
      const r = (res && res.result) || {};
      const gain = Number(r.gained) || 0;
      showFloat(clamp(px, 34, fxW - 34), clamp(py, 34, fxH - 34), '+' + fmt(gain), 'meteor');
      sfx.meteor();
      haptic('success');
      toast('Метеор пойман! +' + fmt(gain) + ' пыли и +' + (Number(r.energy_bonus) || 10) + ' энергии', 'good');
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Метеор ускользнул', 'bad');
    } finally {
      if (done) done();
    }
  }

  function spawnMeteor() {
    meteorTimer = null;
    const layer = $('#meteor-layer');
    const stage = $('#stage');
    if (!layer || !stage || !S || document.hidden) { meteorTimer = setTimeout(spawnMeteor, 5000); return; }
    if (layer.querySelector('.meteor')) { scheduleMeteor(false); return; }
    const r = stage.getBoundingClientRect();
    const w = Math.max(140, r.width), h = Math.max(140, r.height);
    const sx = 8 + Math.random() * w * 0.2;
    const sy = 8 + Math.random() * h * 0.24;
    const ex = w * 0.58 + Math.random() * w * 0.26;
    const ey = h * 0.42 + Math.random() * h * 0.34;
    const el = document.createElement('div');
    el.className = 'meteor';
    el.innerHTML = ic('meteor');
    el.style.setProperty('--sx', sx.toFixed(0) + 'px');
    el.style.setProperty('--sy', sy.toFixed(0) + 'px');
    el.style.setProperty('--ex', ex.toFixed(0) + 'px');
    el.style.setProperty('--ey', ey.toFixed(0) + 'px');
    let caught = false, done = false, fallback = null;
    const cleanup = () => {
      if (done) return;
      done = true;
      if (fallback) clearTimeout(fallback);
      el.remove();
      scheduleMeteor(false);
    };
    const onCatch = (e) => {
      if (caught) return;
      if (e) { e.preventDefault(); e.stopPropagation(); }
      caught = true;
      el.classList.add('caught');
      if (fallback) clearTimeout(fallback);
      fallback = setTimeout(cleanup, 360);
      catchMeteor(ex, ey, null);
    };
    el.addEventListener('pointerdown', onCatch);
    el.addEventListener('click', onCatch);
    el.addEventListener('animationend', (e) => {
      if (e.target === el && !caught) cleanup();
    });
    layer.appendChild(el);
    fallback = setTimeout(() => { if (!caught) cleanup(); }, 5600);
  }

  // ---------- Действия игрока ----------
  async function buyUpgrade(key) {
    if (!S || busyAction || !key) return;
    const cost = Number(S.costs && S.costs[key]) || 0;
    if (currentDust() + 1e-6 < cost) { toast('Не хватает звёздной пыли', 'bad'); return; }
    busyAction = true;
    try {
      const res = await api('/api/upgrade', { key });
      sfx.upgrade();
      haptic('light');
      const metaName = metaUpgrade(key).name;
      applyState(res.state);
      const lvl = res.result && res.result.level != null ? res.result.level : ((S.levels && S.levels[key]) || 0);
      toast(metaName + ' → уровень ' + lvl, 'good');
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Не получилось', 'bad');
    } finally {
      busyAction = false;
    }
  }

  async function openChest(chestId) {
    if (!S || busyAction || !chestId) return;
    const chest = ((S.config && S.config.chests) || []).find((c) => c.id === chestId);
    if (chest && (Number(S.player.sparks) || 0) < (Number(chest.sparks) || 0)) {
      toast('Не хватает искр', 'bad');
      return;
    }
    busyAction = true;
    try {
      const res = await api('/api/chest', { chest: chestId });
      if (res.drop) enqueueDrop(res.drop);
      applyState(res.state);
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Ларец не открылся', 'bad');
    } finally {
      busyAction = false;
    }
  }

  async function claimQuest(id) {
    if (!S || busyAction || !id) return;
    busyAction = true;
    try {
      const res = await api('/api/quest', { id: id });
      sfx.coin();
      haptic('success');
      applyState(res.state);
      const r = (res && res.result) || {};
      toast('Задание «' + (r.title || 'выполнено') + '»: +' + (Number(r.reward) || 0) + ' искр', 'good');
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Награда недоступна', 'bad');
    } finally {
      busyAction = false;
    }
  }

  async function claimDaily() {
    if (!S || busyAction) return;
    if (!S.daily || !S.daily.available) return;
    busyAction = true;
    try {
      const res = await api('/api/daily', {});
      sfx.chest();
      haptic('success');
      applyState(res.state);
      const r = (res && res.result) || {};
      toast('Дар Кузницы: день ' + (Number(r.streak) || 1) + ' · +' + (Number(r.sparks) || 0) + ' искр и +' + fmt(r.dust || 0) + ' пыли', 'good');
      celebrate();
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Дар пока недоступен', 'bad');
    } finally {
      busyAction = false;
    }
  }

  async function refillEnergy() {
    if (!S || busyAction) return;
    const maxE = Number(S.stats.max_energy) || 30;
    const cost = Number(S.stats.energy_refill_sparks) || 40;
    if (currentEnergy() >= maxE - 0.5) { toast('Энергия уже полна'); return; }
    if ((Number(S.player.sparks) || 0) < cost) { toast('Не хватает искр', 'bad'); return; }
    busyAction = true;
    try {
      const res = await api('/api/refill', {});
      energyPending = pendingReservedEnergy;
      sfx.coin();
      haptic('success');
      applyState(res.state);
      toast('Энергия восстановлена полностью', 'good');
    } catch (e) {
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Не получилось', 'bad');
    } finally {
      busyAction = false;
    }
  }

  function openPrestigeConfirm() {
    if (!S || busyAction) return;
    const gain = Number(S.stats.prestige_gain) || 0;
    const dmBonus = Number(S.stats.dm_bonus) || 0.1;
    if (gain <= 0) { toast('Накопи больше пыли за заход', 'bad'); return; }
    setModal('prestige',
      '<div class="modal-backdrop"><div class="modal">' +
        '<div class="modal-emblem">' + ic('nova') + '</div>' +
        '<h3>Совершить Сверхновую?</h3>' +
        '<p>Ты получишь <b>+' + gain + ' Тёмной материи</b> — это навсегда <b>+' + Math.round(gain * dmBonus * 100) + '%</b> ко всей пыли.</p>' +
        '<p>Сбросятся: пыль, улучшения, жар и накопленное за заход. Останутся: Тёмная материя, искры, артефакты, задания и место в Зале славы.</p>' +
        '<div class="modal-btns">' +
          '<button class="btn btn-ghost" id="pr-cancel" type="button">Позже</button>' +
          '<button class="btn btn-nova" id="pr-ok" type="button">' + ic('nova') + 'Сверхновая!</button>' +
        '</div>' +
      '</div></div>');
    const cancel = $('#pr-cancel');
    if (cancel) cancel.addEventListener('click', closeModal);
    const ok = $('#pr-ok');
    if (ok) ok.addEventListener('click', doPrestige);
  }

  async function doPrestige() {
    if (!S || busyAction) return;
    busyAction = true;
    const okBtn = $('#pr-ok');
    if (okBtn) okBtn.disabled = true;
    try {
      const res = await api('/api/prestige', {});
      pendingTaps = 0;
      pendingCrits = 0;
      pendingReservedEnergy = 0;
      energyPending = 0;
      hardCloseModal();
      sfx.forge();
      haptic('success');
      applyState(res.state);
      const r = (res && res.result) || {};
      toast('Сверхновая! +' + (Number(r.gain) || 0) + ' Тёмной материи (всего ' + (Number(r.dm_total) || 0) + ')', 'good');
      celebrate();
    } catch (e) {
      if (okBtn) okBtn.disabled = false;
      if (e && e.status === 401) showBootError(e.message);
      else toast((e && e.message) || 'Сверхновая не удалась', 'bad');
    } finally {
      busyAction = false;
    }
  }

  // ---------- Оплата Telegram Stars ----------
  function stateSignature(st) {
    const p = (st && st.player) || {};
    return [Number(p.sparks) || 0, Number(p.chests_opened) || 0, Number(p.boost_until) || 0, p.blessing ? 1 : 0, Number(p.dm) || 0].join('|');
  }

  function onInvoiceStatus(packId, status) {
    if (status === 'paid') {
      toast('Оплата прошла — начисляем награду…', 'good');
      haptic('success');
      pollAfterPay(packId);
    } else if (status === 'cancelled') {
      toast('Оплата отменена');
    } else if (status === 'failed') {
      toast('Оплата не прошла', 'bad');
    } else if (status === 'pending') {
      toast('Платёж обрабатывается…');
    }
  }

  async function pollAfterPay(packId) {
    if (!S) return;
    const before = stateSignature(S);
    for (let i = 0; i < 12; i++) {
      await sleep(800);
      try {
        const st = await api('/api/state');
        let hit = stateSignature(st) !== before;
        if (!hit && packId === 'full_energy' && st.stats &&
            Number(st.player.energy) >= Number(st.stats.max_energy) - 0.5) hit = true;
        if (hit) {
          applyState(st);
          sfx.chest();
          haptic('success');
          toast('Награда за покупку зачислена!', 'good');
          return;
        }
      } catch (e) {}
    }
    toast('Платёж ещё обрабатывается — награда придёт в течение минуты');
  }

  function buyPack(packId) {
    if (!S || paying || busyAction || !packId) return;
    if (!tg || !tg.initData) {
      toast('Покупки за звёзды доступны внутри Telegram', 'bad');
      return;
    }
    paying = true;
    const isDonate = (S.config && S.config.packs || []).some((p) => p.id === packId && p.kind === 'donate');
    if (isDonate) {
      toast('Звёзды для поддержки кузницы — спасибо!', 'good');
    }
    (async () => {
      try {
        const res = await api('/api/invoice', { pack: packId });
        if (!res || !res.url) throw new Error('Не удалось создать счёт');
        const done = (status) => { paying = false; onInvoiceStatus(packId, status); };
        if (typeof tg.openInvoice === 'function') {
          tg.openInvoice(res.url, done);
        } else if (typeof tg.openTelegramLink === 'function') {
          tg.openTelegramLink(res.url);
          paying = false;
          toast('Счёт открыт в Telegram');
        } else {
          window.open(res.url, '_blank');
          paying = false;
        }
      } catch (e) {
        paying = false;
        if (e && e.status === 401) showBootError(e.message);
        else toast((e && e.message) || 'Не удалось открыть оплату', 'bad');
      }
    })();
  }

  // ---------- Вкладки ----------
  function switchTab(name) {
    if (!VALID_TABS.has(name)) name = 'forge';
    currentTab = name;
    $$('.tab').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
    $$('.screen').forEach((sc) => {
      const on = sc.id === 'screen-' + name;
      sc.classList.toggle('hidden', !on);
      if (on) {
        sc.classList.remove('enter');
        void sc.offsetWidth;
        sc.classList.add('enter');
      }
    });
    const view = $('#view');
    if (view) view.scrollTop = 0;
    syncBackButton();
    if (name === 'top') loadTop();
    else if (S) refreshState();
  }

  // ---------- Загрузка и фон ----------
  function buildEmbers() {
    const root = $('#embers');
    if (!root) return;
    let html = '';
    for (let i = 0; i < 18; i++) {
      const size = 2 + Math.random() * 4;
      const left = Math.random() * 100;
      const dur = 7 + Math.random() * 8;
      const delay = -Math.random() * dur;
      const drift = Math.random() * 140 - 70;
      const opacity = 0.35 + Math.random() * 0.5;
      html += '<i style="left:' + left.toFixed(1) + '%;width:' + size.toFixed(1) + 'px;height:' + size.toFixed(1) + 'px;--d:' +
        dur.toFixed(1) + 's;--dl:' + delay.toFixed(1) + 's;--x:' + drift.toFixed(0) + 'px;--o:' + opacity.toFixed(2) + '"></i>';
    }
    root.innerHTML = html;
  }

  function showBootError(msg) {
    const bootEl = $('#boot');
    if (bootEl) bootEl.classList.remove('hidden');
    setText($('#boot-text'), msg || 'Не удалось загрузить игру');
    const retry = $('#boot-retry');
    if (retry) retry.classList.remove('hidden');
    const app = $('#app');
    if (app) app.classList.add('hidden');
  }

  function bindEvents() {
    updateMuteBtn();
    buildEmbers();

    const app = $('#app');
    if (app) {
      app.addEventListener('click', (e) => {
        const t = e.target && e.target.closest ? e.target : null;
        if (!t) return;
        const tab = t.closest('.tab');
        if (tab) { switchTab(tab.dataset.tab); return; }
        const el = t.closest('[data-action]');
        if (!el || el.disabled || el.classList.contains('disabled')) return;
        const act = el.dataset.action;
        if (act === 'upgrade') buyUpgrade(el.dataset.key);
        else if (act === 'chest') openChest(el.dataset.id);
        else if (act === 'quest') claimQuest(el.dataset.id);
        else if (act === 'prestige') openPrestigeConfirm();
        else if (act === 'buy-pack' || act === 'donate') buyPack(el.dataset.pack);
      });
    }

    const stage = $('#stage');
    if (stage) {
      stage.addEventListener('pointerdown', (e) => {
        if (activeModal) return;
        if (e.target && e.target.closest && e.target.closest('.meteor')) return;
        e.preventDefault();
        ensureAudio();
        const r = stage.getBoundingClientRect();
        strike(e.clientX - r.left, e.clientY - r.top);
      });
      stage.addEventListener('contextmenu', (e) => e.preventDefault());
    }
    document.addEventListener('pointerdown', () => { ensureAudio(); }, { passive: true });

    const on = (sel, fn) => { const el = $(sel); if (el) el.addEventListener('click', fn); };
    on('#btn-profile', openProfileModal);
    on('#btn-refill', refillEnergy);
    on('#daily-btn', claimDaily);
    on('#btn-help', openHelpModal);
    on('#btn-mute', toggleMute);
    on('#btn-top-refresh', loadTop);
    on('#boot-retry', () => location.reload());
    on('#btn-sound-pack', () => { // переключатель «полный набор звуков»
      const next = safeGet('forge_sfx_all') !== '1';
      safeSet('forge_sfx_all', next ? '1' : '0');
      soundsReady = false;
      for (const k of Object.keys(sounds)) delete sounds[k];
      ensureAudio();
      loadSounds();
      toast(next ? 'Звуки: полный набор' : 'Звуки: только главные', 'good');
    });

    try {
      if (tg && tg.BackButton && typeof tg.BackButton.onClick === 'function') {
        tg.BackButton.onClick(() => {
          if (activeModal) closeModal();
          else if (currentTab !== 'forge') switchTab('forge');
        });
      }
    } catch (e) {}

    window.addEventListener('offline', () => toast('Нет сети — прогресс сохранится, когда связь вернётся', 'bad'));
    window.addEventListener('online', () => {
      toast('Связь восстановлена', 'good');
      if (S) refreshState();
    });
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden && S) refreshState();
    });
    window.addEventListener('resize', resizeFx);
    window.addEventListener('orientationchange', () => setTimeout(resizeFx, 120));
    if (typeof ResizeObserver !== 'undefined' && stage) {
      try { new ResizeObserver(resizeFx).observe(stage); } catch (e) {}
    }
  }

  let loopsStarted = false;
  function startLoops() {
    if (loopsStarted) return;
    loopsStarted = true;
    requestAnimationFrame(frame);
    setInterval(flushTaps, 120);
    setInterval(updateHud, 100);
    scheduleMeteor(true);
    setTimeout(() => {
      const hint = $('#stage-hint');
      if (hint) hint.classList.add('fade');
    }, 14000);
  }

  async function boot() {
    const bootEl = $('#boot');
    const retry = $('#boot-retry');
    if (bootEl) bootEl.classList.remove('hidden');
    setText($('#boot-text'), 'Разжигаем горнило…');
    if (retry) retry.classList.add('hidden');
    try {
      let refResult = null;
      try { refResult = await maybeApplyReferral(); } catch (e) {}
      const st = await api('/api/state');
      if (bootEl) bootEl.classList.add('hidden');
      const app = $('#app');
      if (app) app.classList.remove('hidden');
      booted = true;
      applyState(st, { initial: true });
      updateMuteBtn();
      resizeFx();
      requestAnimationFrame(resizeFx);
      if (tg) {
        try {
          if (tg.ready) tg.ready();
          if (tg.expand) tg.expand();
          if (tg.disableVerticalSwipes) tg.disableVerticalSwipes();
          if (tg.setHeaderColor) tg.setHeaderColor('#0d0806');
          if (tg.setBackgroundColor) tg.setBackgroundColor('#0d0806');
        } catch (e) {}
      }
      loadSounds();
      startLoops();
      applyInitialRoute();
      if (refResult && refResult.bonus) {
        setTimeout(() => toast('Тебе начислено +' + refResult.bonus + ' искр за приглашение!', 'good'), 3000);
      }
      if (st.daily && st.daily.available) {
        setTimeout(() => {
          if (S && S.daily && S.daily.available && !activeModal) toast('Дар Кузницы готов — забери награду!', 'good');
        }, 2200);
      }
    } catch (e) {
      showBootError(e && e.network ? 'Нет связи с сервером. Проверь интернет и попробуй снова.' : ((e && e.message) || 'Не удалось загрузить игру'));
    }
  }

  bindEvents();
  boot();
})();
