/* ==========================================================================
   家庭服务门户 v1.1 — 前端逻辑
   零依赖、零构建、原生 JS。
   功能：卡片网格 / 健康角标 / 7 天可用率心跳条 / 搜索 / 分类筛选（记忆） /
         卡片管理（增删改+启停+拖拽排序）/ 深浅色主题 / 60s 自动刷新 / Toast
   ========================================================================== */
'use strict';

/* ---------------- 配置 ---------------- */
var API = {
  cards:    '/api/v1/service-cards',
  cardsAll: '/api/v1/service-cards?include_disabled=true',
  snapshot: '/api/v1/health/snapshot',
  summary:  '/api/v1/health/summary',
  uptime:   '/api/v1/uptime?days=7',
  meta:     '/api/v1/meta'
};
var REFRESH_MS = 60000;
var FETCH_TIMEOUT = 12000;
var SEARCH_DEBOUNCE = 150;
var LS_FILTER_CAT = 'portal-filter-cat';
var LS_FILTER_FREQ = 'portal-freq';
var LS_CLICKS = 'portal-clicks';
var LS_FILTER_Q = 'portal-filter-q';

/* ---------------- 状态 ---------------- */
var state = {
  cards: [],
  cardsAll: [],
  health: {},     // service_id -> {status, latency_ms, checked_at}
  uptime: {},     // service_id -> {uptime_pct, avg_latency_ms, days:[...]}
  summary: null,
  category: '__ALL__',
  freq: false,
  query: '',
  busy: false,
  editing: null,  // {id, version} | null
  deleting: null,
  cardsKey: null, // 上次 cards 序列化签名（未变则跳过 chips 重绘）
  chipsSig: null  // 分类集合签名（分类集合未变则不重建 chips）
};

var ST_TEXT = { ONLINE: '在线', OFFLINE: '离线', DEGRADED: '降级', UNKNOWN: '未知', MAINTENANCE: '维护中' };

/* ---------------- 图标白名单（内联 SVG，零外链） ---------------- */
var ICONS = {
  grid:     '<rect x="3.5" y="3.5" width="7" height="7" rx="1.8"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.8"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.8"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.8"/>',
  home:     '<path d="M3 10.2 12 3l9 7.2"/><path d="M5 9.6V20a1 1 0 0 0 1 1h3.4v-5.4h5.2V21H18a1 1 0 0 0 1-1V9.6"/>',
  search:   '<circle cx="11" cy="11" r="7"/><path d="m20 20-3.6-3.6"/>',
  shield:   '<path d="M12 3 5 6v6c0 4.2 2.9 7.8 7 9 4.1-1.2 7-4.8 7-9V6z"/><path d="m9.2 12.2 2 2 3.6-3.9"/>',
  router:   '<rect x="2.5" y="13" width="19" height="7.5" rx="2"/><path d="M6.5 16.7h.01M10 16.7h.01M12 13V9"/><path d="M8.6 6.3a5 5 0 0 1 6.8 0M6.2 3.9a8.5 8.5 0 0 1 11.6 0"/>',
  gauge:    '<path d="M12 14.5a2.5 2.5 0 1 0 0-5 2.5 2.5 0 0 0 0 5z"/><path d="M3.6 18.5a9.5 9.5 0 1 1 16.8 0"/><path d="m12 12 4.2-4.2"/>',
  pulse:    '<path d="M2.5 12h4l2.4-6.2L13 18l2.4-6.2h6.1"/>',
  download: '<path d="M12 3.5v11"/><path d="m7.8 10.4 4.2 4.2 4.2-4.2"/><path d="M4 18.5h16"/>',
  proxy:    '<circle cx="6" cy="6" r="2.4"/><circle cx="18" cy="18" r="2.4"/><circle cx="18" cy="6" r="2.4"/><path d="M8.4 6h7.2M6 8.4v7.2a2.4 2.4 0 0 0 2.4 2.4h7.2"/>',
  cloud:    '<path d="M17.5 19a4.5 4.5 0 0 0 .4-9 6.5 6.5 0 0 0-12.4 1.8A4 4 0 0 0 6 19z"/>',
  camera:   '<path d="M3 8.5A1.5 1.5 0 0 1 4.5 7h2.1l1.3-2h8.2l1.3 2h2.1A1.5 1.5 0 0 1 21 8.5v9A1.5 1.5 0 0 1 19.5 19h-15A1.5 1.5 0 0 1 3 17.5z"/><circle cx="12" cy="13" r="3.2"/>',
  book:     '<path d="M4 4.5h6a3 3 0 0 1 3 3V20a2.4 2.4 0 0 0-2.4-2.1H4z"/><path d="M20 4.5h-6a3 3 0 0 0-3 3V20a2.4 2.4 0 0 1 2.4-2.1H20z"/>',
  music:    '<circle cx="7" cy="17.5" r="2.8"/><circle cx="18" cy="15.5" r="2.8"/><path d="M9.8 17.5V7.2l11-2.4v10.7"/>',
  film:     '<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="M8 4.5v15M16 4.5v15M3 9.5h5M16 9.5h5M3 14.5h5M16 14.5h5"/>',
  lock:     '<rect x="4.5" y="10.5" width="15" height="10" rx="2.2"/><path d="M8.2 10.5V7.6a3.8 3.8 0 0 1 7.6 0v2.9"/>',
  ai:       '<path d="M12 3.2 13.9 8l4.8 1.9-4.8 1.9L12 16.6l-1.9-4.8L5.3 9.9 10.1 8z"/><path d="M18.4 15.2l.8 2 2 .8-2 .8-.8 2-.8-2-2-.8 2-.8z"/>',
  server:   '<rect x="3.5" y="3.5" width="17" height="7" rx="1.8"/><rect x="3.5" y="13.5" width="17" height="7" rx="1.8"/><path d="M7 7h.01M7 17h.01M10.5 7H17M10.5 17H17"/>',
  terminal: '<rect x="3" y="4.5" width="18" height="15" rx="2"/><path d="m7 9.5 3 2.5-3 2.5M12.5 15H17"/>',
  database: '<ellipse cx="12" cy="5.5" rx="8" ry="3"/><path d="M4 5.5v13c0 1.66 3.58 3 8 3s8-1.34 8-3v-13"/><path d="M4 12c0 1.66 3.58 3 8 3s8-1.34 8-3"/>',
  key:      '<circle cx="8" cy="15.5" r="4"/><path d="m11 12.5 8-8M15.5 5.5 19 9M13.5 7.5 17 11"/>',
  tv:       '<rect x="3" y="6" width="18" height="12" rx="2"/><path d="m8 3 4 3 4-3"/>',
  bell:     '<path d="M18 9a6 6 0 1 0-12 0c0 7-3 8-3 8h18s-3-1-3-8"/><path d="M10.2 21h3.6"/>'
};
var ICON_LABELS = {
  grid: '网格', home: '主页', search: '搜索', shield: '盾牌', router: '路由',
  gauge: '仪表', pulse: '脉搏', download: '下载', proxy: '代理', cloud: '云',
  camera: '摄像头', book: '文档', music: '音乐', film: '影音', lock: '安全',
  ai: 'AI', server: '服务器', terminal: '终端', database: '数据库', key: '密钥',
  tv: '电视', bell: '通知'
};

function iconSvg(name) {
  var p = ICONS[name] || ICONS.grid;
  return '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" ' +
         'stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + p + '</svg>';
}
function esc(s) {
  return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
    return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
  });
}

/* ---------------- DOM ---------------- */
var $ = function (id) { return document.getElementById(id); };
var $grid = $('grid'), $chips = $('chips'), $empty = $('empty');
var $overall = $('overall'), $overallText = $('overall-text');
var $statTotal = $('stat-total'), $statOnline = $('stat-online'),
    $statDegraded = $('stat-degraded'), $statOffline = $('stat-offline');
var $refreshedAt = $('refreshed-at'), $version = $('version');
var $btnRefresh = $('btn-refresh'), $btnManage = $('btn-manage'), $btnTheme = $('btn-theme');
var $search = $('search');
var $cardList = $('card-list');

/* 拖拽状态 / 搜索防抖定时器 */
var dragRow = null;      // 正在拖拽的 .mrow
var dragOverRow = null;  // 当前指示线所在的 .mrow
var searchTimer = null;
var lastFocused = null;  // 弹窗打开前的焦点元素，关闭后归还

/* ---------------- 工具 ---------------- */
function relTime(s) {
  if (!s) return '';
  var t = Date.parse(String(s).replace(' ', 'T') + 'Z');
  if (isNaN(t)) return '';
  var d = Math.floor((Date.now() - t) / 1000);
  if (d < 5) return '刚刚';
  if (d < 60) return d + ' 秒前';
  if (d < 3600) return Math.floor(d / 60) + ' 分钟前';
  if (d < 86400) return Math.floor(d / 3600) + ' 小时前';
  return Math.floor(d / 86400) + ' 天前';
}
function nowText() {
  var d = new Date(), p = function (n) { return n < 10 ? '0' + n : '' + n; };
  return p(d.getHours()) + ':' + p(d.getMinutes()) + ':' + p(d.getSeconds());
}
function hostOf(url) {
  try {
    var u = new URL(url);
    var p = (u.port && u.port !== '80' && u.port !== '443') ? ':' + u.port : '';
    return u.hostname + p;
  } catch (e) { return url.replace(/^https?:\/\//, '').replace(/\/$/, ''); }
}
/* 卡片 URL 的主机名替换为当前访问门户的主机（LAN / Tailscale / 域名均可直达） */
function rewriteUrlHost(url) {
  try {
    var u = new URL(url);
    var lh = window.location.hostname;
    if (u.hostname === lh) return url;
    var port = (u.port && u.port !== '80' && u.port !== '443') ? ':' + u.port : '';
    return u.protocol + '//' + lh + port + u.pathname + u.search + u.hash;
  } catch (e) { return url; }
}

/* ---------------- 筛选持久化（localStorage） ---------------- */
function saveFilters() {
  try {
    localStorage.setItem(LS_FILTER_CAT, state.category);
    localStorage.setItem(LS_FILTER_Q, state.query);
    localStorage.setItem(LS_FILTER_FREQ, state.freq ? '1' : '0');
  } catch (e) {}
}
/* 常用优先：点击计数与开关（纯本地，不打扰用户） */
function getClicks() {
  try { return JSON.parse(localStorage.getItem(LS_CLICKS) || '{}') || {}; } catch (e) { return {}; }
}
function bumpClick(id) {
  try {
    var c = getClicks();
    c[id] = (c[id] || 0) + 1;
    localStorage.setItem(LS_CLICKS, JSON.stringify(c));
  } catch (e) {}
}

function loadFilters() {
  try {
    var cat = localStorage.getItem(LS_FILTER_CAT);
    var q = localStorage.getItem(LS_FILTER_Q);
    if (cat) state.category = cat;
    state.freq = localStorage.getItem(LS_FILTER_FREQ) === '1';
    if (q) {
      state.query = q;
      $search.value = q;  // 恢复搜索词但不自动聚焦
    }
  } catch (e) {}
}
/* 分类已不存在时回退「全部」，返回是否发生了回退 */
function fallbackCategory() {
  if (state.category === '__ALL__') return false;
  var exists = state.cards.some(function (c) {
    return ((c.category || '').trim() || '其他') === state.category;
  });
  if (exists) return false;
  state.category = '__ALL__';
  saveFilters();
  return true;
}

/* 带超时的 JSON 请求 */
function api(path, options) {
  options = options || {};
  var ctl = new AbortController();
  var timer = setTimeout(function () { ctl.abort(); }, FETCH_TIMEOUT);
  options.signal = ctl.signal;
  options.headers = Object.assign({ 'Content-Type': 'application/json' }, options.headers || {});
  options.cache = 'no-store';
  return fetch(path, options).then(function (r) {
    return r.json().catch(function () { return {}; }).then(function (body) {
      if (!r.ok) {
        var msg = body && (body.message || body.detail);
        if (Array.isArray(msg)) msg = msg.map(function (m) { return m.msg || JSON.stringify(m); }).join('；');
        var err = new Error(msg || ('HTTP ' + r.status));
        err.status = r.status;
        throw err;
      }
      return body;
    });
  }).finally(function () { clearTimeout(timer); });
}

/* ---------------- Toast ---------------- */
function toast(msg, type) {
  var box = $('toasts');
  var el = document.createElement('div');
  el.className = 'toast toast--' + (type || 'ok');
  el.textContent = msg;
  box.appendChild(el);
  setTimeout(function () {
    el.classList.add('toast--leaving');
    setTimeout(function () { el.remove(); }, 220);
  }, 2600);
}

/* ---------------- 渲染：顶部概览 ---------------- */
var OVERALL_TEXT = {
  HEALTHY: '全部服务在线',
  WARNING: '部分服务降级 / 状态未知',
  CRITICAL: '有服务离线',
  UNKNOWN: '等待健康采集…'
};

function paintSummary(sum) {
  if (!sum) {
    $overall.setAttribute('data-state', 'unknown');
    $overallText.textContent = OVERALL_TEXT.UNKNOWN;
    return;
  }
  var s = (sum.overall || 'UNKNOWN').toLowerCase();
  $overall.setAttribute('data-state', s);
  $overallText.textContent = OVERALL_TEXT[sum.overall] || OVERALL_TEXT.UNKNOWN;
  $statTotal.textContent = sum.total;
  $statOnline.textContent = sum.online;
  $statDegraded.textContent = sum.degraded;
  $statOffline.textContent = sum.offline;
}

/* ---------------- 渲染：分类 chips ---------------- */
function paintChips() {
  var counts = {};
  state.cards.forEach(function (c) {
    var cat = (c.category || '').trim() || '其他';
    counts[cat] = (counts[cat] || 0) + 1;
  });
  var cats = Object.keys(counts).sort(function (a, b) {
    return counts[b] - counts[a] || a.localeCompare(b, 'zh-Hans-CN');
  });

  /* 分类集合（含数量）未变时只同步选中态，避免无谓的 DOM 重建 */
  var sig = state.cards.length + '#' + cats.map(function (k) {
    return k + ':' + counts[k];
  }).join('|') + '#' + (state.freq ? 'f1' : 'f0');
  if (sig === state.chipsSig && $chips.firstChild) {
    Array.prototype.forEach.call($chips.children, function (b) {
      b.setAttribute('aria-pressed', String(b.getAttribute('data-cat') === state.category));
    });
    return;
  }
  state.chipsSig = sig;

  var frag = document.createDocumentFragment();
  function addChip(key, label, count) {
    var b = document.createElement('button');
    b.type = 'button';
    b.className = 'chip';
    b.setAttribute('data-cat', key);
    b.setAttribute('aria-pressed', String(state.category === key));
    b.textContent = label;
    if (count != null) {
      var c = document.createElement('span');
      c.className = 'chip__count';
      c.textContent = count;
      b.appendChild(c);
    }
    b.addEventListener('click', function () { state.category = key; saveFilters(); paintChips(); renderGrid(); });
    frag.appendChild(b);
  }
  addChip('__ALL__', '全部', state.cards.length);
  (function () {
    var fb = document.createElement('button');
    fb.type = 'button';
    fb.className = 'chip chip--freq';
    fb.setAttribute('aria-pressed', String(!!state.freq));
    fb.textContent = '⭐ 常用优先';
    fb.title = '按你的使用频率排序（点击次数越多越靠前）';
    fb.addEventListener('click', function () {
      state.freq = !state.freq;
      saveFilters();
      paintChips();
      renderGrid();
    });
    frag.appendChild(fb);
  })();
  cats.forEach(function (cat) { addChip(cat, cat, counts[cat]); });
  $chips.innerHTML = '';
  $chips.appendChild(frag);

  // datalist 分类建议
  var dl = $('cat-list');
  if (dl) {
    dl.innerHTML = '';
    cats.forEach(function (cat) {
      var o = document.createElement('option');
      o.value = cat;
      dl.appendChild(o);
    });
  }
}

/* ---------------- 渲染：单张卡片 ---------------- */
function uptimeBar(u) {
  var wrap = document.createElement('div');
  wrap.className = 'uptime';
  var bars = document.createElement('div');
  bars.className = 'uptime__bars';

  var days = (u && u.days) || [];
  var expected = 7;
  var view = days.slice(-expected);
  while (view.length < expected) view.unshift({ uptime_pct: null });

  view.forEach(function (d) {
    var seg = document.createElement('i');
    var cls = 'uptime__bar';
    var pct = d.uptime_pct;
    if (pct == null) {
      seg.title = (d.day ? d.day + '：无数据' : '无数据');
    } else {
      if (pct >= 99) cls += ' uptime__bar--ok';
      else if (pct >= 90) cls += ' uptime__bar--warn';
      else cls += ' uptime__bar--err';
      seg.title = (d.day ? d.day + '：' : '') + pct + '% 可达';
    }
    seg.className = cls;
    bars.appendChild(seg);
  });

  wrap.appendChild(bars);
  var pctEl = document.createElement('span');
  pctEl.className = 'uptime__pct';
  pctEl.textContent = (u && u.uptime_pct != null) ? u.uptime_pct + '%' : '—';
  wrap.appendChild(pctEl);
  return wrap;
}

function buildCard(card) {
  var h = state.health[card.biz_id] || state.health[card.id] || null;
  var st = h && h.status ? String(h.status).toUpperCase() : 'UNKNOWN';
  if (!ST_TEXT[st]) st = 'UNKNOWN';

  var isOffline = st === 'OFFLINE';
  var isMaint = st === 'MAINTENANCE';
  var el = document.createElement(isOffline ? 'div' : 'a');
  el.className = 'card card--' + st.toLowerCase() + (isMaint ? ' card--maintenance' : '');
  if (isOffline) {
    el.setAttribute('aria-disabled', 'true');
  } else {
    el.href = rewriteUrlHost(card.url);
    el.target = '_blank';
    el.rel = 'noopener noreferrer';
    el.setAttribute('aria-label', card.name + '，在新标签页打开');
    /* 常用优先统计：点击即计数（不阻塞跳转） */
    el.addEventListener('click', function () { bumpClick(card.id); });
  }

  // 顶部：图标 + 状态角标
  var top = document.createElement('div');
  top.className = 'card__top';
  var ic = document.createElement('div');
  ic.className = 'card__icon';
  ic.innerHTML = iconSvg(card.icon);
  top.appendChild(ic);
  var badge = document.createElement('span');
  badge.className = 'badge badge--' + st.toLowerCase();
  badge.title = '健康检查：' + (h && h.checked_at ? relTime(h.checked_at) : '暂无数据');
  badge.innerHTML = '<i></i>' + ST_TEXT[st];
  top.appendChild(badge);
  el.appendChild(top);

  // 名称 + 地址
  var nm = document.createElement('h2');
  nm.className = 'card__name';
  nm.textContent = card.name;
  nm.title = card.name;
  el.appendChild(nm);

  if (card.description) {
    var desc = document.createElement('div');
    desc.className = 'card__desc';
    desc.textContent = card.description;
    desc.title = card.description;
    el.appendChild(desc);
  }

  var addr = document.createElement('div');
  addr.className = 'card__addr';
  addr.textContent = hostOf(card.url);
  addr.title = card.url;
  el.appendChild(addr);

  // 7 天可用率
  el.appendChild(uptimeBar(state.uptime[card.biz_id] || state.uptime[card.id]));

  // 元信息：分类 / 延迟 / 时间
  var meta = document.createElement('div');
  meta.className = 'card__meta';
  if (card.category) {
    var cat = document.createElement('span');
    cat.className = 'card__cat';
    cat.textContent = card.category;
    meta.appendChild(cat);
  }
  var lat = document.createElement('span');
  lat.className = 'card__lat';
  if (h && h.latency_ms != null) {
    lat.textContent = h.latency_ms + ' ms';
    var latCls = h.latency_ms < 500 ? 'good' : (h.latency_ms < 2000 ? '' : 'slow');
    if (latCls) lat.classList.add(latCls);
  } else {
    lat.textContent = isMaint ? '维护中' : (isOffline ? '不可达' : '—');
  }
  meta.appendChild(lat);
  var ts = document.createElement('span');
  ts.className = 'card__time';
  if (h && h.checked_at) { ts.dataset.ts = h.checked_at; ts.textContent = relTime(h.checked_at); }
  meta.appendChild(ts);
  el.appendChild(meta);

  return el;
}

/* ---------------- 渲染：网格 ---------------- */
function renderGrid() {
  var q = state.query.trim().toLowerCase();
  var list = state.cards.filter(function (c) {
    var cat = (c.category || '').trim() || '其他';
    if (state.category !== '__ALL__' && cat !== state.category) return false;
    if (!q) return true;
    return (c.name || '').toLowerCase().indexOf(q) >= 0 ||
           (c.url || '').toLowerCase().indexOf(q) >= 0 ||
           (c.category || '').toLowerCase().indexOf(q) >= 0 ||
           (c.description || '').toLowerCase().indexOf(q) >= 0;
  });

  if (state.freq) {
    var clicks = getClicks();
    list = list.slice().sort(function (a, b) {
      return (clicks[b.id] || 0) - (clicks[a.id] || 0) || ((a.order || 0) - (b.order || 0));
    });
  }

  $grid.innerHTML = '';
  if (!list.length) {
    $empty.hidden = false;
    $empty.innerHTML = state.cards.length
      ? '没有匹配 <strong>' + esc(state.query || state.category) + '</strong> 的服务'
      : '还没有服务卡片，点右上角 <strong>管理</strong> 添加第一张。';
    $grid.setAttribute('aria-busy', 'false');
    return;
  }
  $empty.hidden = true;
  var frag = document.createDocumentFragment();
  list.forEach(function (c) { frag.appendChild(buildCard(c)); });
  $grid.appendChild(frag);
  $grid.setAttribute('aria-busy', 'false');
}

/* ---------------- 主刷新 ---------------- */
function refresh() {
  if (state.busy) return;
  state.busy = true;
  $btnRefresh.disabled = true;
  $btnRefresh.classList.add('spinning');

  Promise.all([
    api(API.cards),
    api(API.snapshot).catch(function (e) { console.warn('快照拉取失败（角标降级）：', e.message); return null; }),
    api(API.summary).catch(function () { return null; }),
    api(API.uptime).catch(function () { return null; })
  ]).then(function (res) {
    state.cards = (res[0] && res[0].data) || [];

    state.health = {};
    if (res[1] && res[1].data) {
      res[1].data.forEach(function (s) {
        if (s && s.service_id) state.health[s.service_id] = s;
      });
    }

    state.uptime = {};
    if (res[3] && res[3].data) {
      res[3].data.forEach(function (u) {
        if (u && u.service_id) state.uptime[u.service_id] = u;
      });
    }

    state.summary = (res[2] && res[2].data) || null;
    paintSummary(state.summary);

    /* cards 未变则跳过 chips 重绘，减少 DOM 抖动（角标 / uptime / 延迟仍由 renderGrid 更新） */
    var cardsKey = JSON.stringify(state.cards);
    var catFixed = fallbackCategory();
    if (cardsKey !== state.cardsKey || catFixed) {
      state.cardsKey = cardsKey;
      paintChips();
    }
    renderGrid();
    $refreshedAt.textContent = '更新于 ' + nowText();
  }).catch(function (err) {
    console.error('[portal] 加载失败：', err);
    $grid.innerHTML = '';
    $empty.hidden = false;
    $empty.innerHTML = '无法加载服务列表：<strong>' + esc(err.message) +
      '</strong><br>请确认后端服务运行中，然后点右上角刷新。';
    $refreshedAt.textContent = '加载失败 ' + nowText();
  }).finally(function () {
    state.busy = false;
    $btnRefresh.disabled = false;
    $btnRefresh.classList.remove('spinning');
  });
}

/* ---------------- 管理弹窗 ---------------- */
function anyModalOpen() {
  return !$('modal-manage').hidden || !$('modal-confirm').hidden;
}

/* 可聚焦元素列表（过滤隐藏项） */
function focusables(root) {
  var sel = 'a[href], button:not([disabled]), input:not([disabled]), select:not([disabled]), ' +
            'textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  return Array.prototype.filter.call(root.querySelectorAll(sel), function (el) {
    return el.offsetParent !== null || el === document.activeElement;
  });
}

function openModal(id) {
  if (!anyModalOpen()) lastFocused = document.activeElement;
  var m = $(id);
  m.hidden = false;
  document.body.style.overflow = 'hidden';
  /* 初始焦点移入弹窗容器，配合 focus trap 让 Tab 只在弹窗内循环 */
  var panel = m.querySelector('.modal__panel');
  if (panel && !panel.contains(document.activeElement)) panel.focus();
}

function closeModal(id) {
  $(id).hidden = true;
  if (anyModalOpen()) {
    /* 还有其他弹窗叠着：焦点交给最上层弹窗，不恢复页面滚动 */
    var top = !$('modal-confirm').hidden ? $('modal-confirm') : $('modal-manage');
    var topPanel = top.querySelector('.modal__panel');
    if (topPanel && !topPanel.contains(document.activeElement)) topPanel.focus();
    return;
  }
  document.body.style.overflow = '';
  if (lastFocused && document.contains(lastFocused) && typeof lastFocused.focus === 'function') {
    lastFocused.focus();  // 焦点归还给打开弹窗的触发元素
  }
  lastFocused = null;
}

function closeAllModals() { closeModal('modal-manage'); closeModal('modal-confirm'); }

/* Tab 焦点限制在弹窗内（首尾循环） */
function trapFocus(ev) {
  var panel = null;
  if (!$('modal-confirm').hidden) panel = $('modal-confirm').querySelector('.modal__panel');
  else if (!$('modal-manage').hidden) panel = $('modal-manage').querySelector('.modal__panel');
  if (!panel) return;
  var list = focusables(panel);
  if (!list.length) return;
  var first = list[0], last = list[list.length - 1];
  if (document.activeElement === panel || !panel.contains(document.activeElement)) {
    ev.preventDefault();
    (ev.shiftKey ? last : first).focus();
    return;
  }
  if (ev.shiftKey && document.activeElement === first) {
    ev.preventDefault();
    last.focus();
  } else if (!ev.shiftKey && document.activeElement === last) {
    ev.preventDefault();
    first.focus();
  }
}

function fillIconSelect() {
  var sel = $('f-icon');
  sel.innerHTML = '';
  Object.keys(ICONS).forEach(function (k) {
    var o = document.createElement('option');
    o.value = k;
    o.textContent = ICON_LABELS[k] || k;
    sel.appendChild(o);
  });
}

function resetForm() {
  state.editing = null;
  $('f-name').value = '';
  $('f-url').value = '';
  $('f-icon').value = 'grid';
  $('f-category').value = '';
  $('f-port').value = '';
  $('f-order').value = 0;
  $('f-status').value = 'ACTIVE';
  $('f-desc').value = '';
  $('f-maint').checked = false;
  $('btn-save').textContent = '新增卡片';
  $('btn-cancel-edit').hidden = true;
}

function startEdit(card) {
  state.editing = { id: card.id, version: card.version };
  $('f-name').value = card.name || '';
  $('f-url').value = card.url || '';
  $('f-icon').value = ICONS[card.icon] ? card.icon : 'grid';
  $('f-category').value = card.category || '';
  $('f-port').value = card.port || '';
  $('f-order').value = card.order != null ? card.order : 0;
  $('f-status').value = card.status || 'ACTIVE';
  $('f-desc').value = card.description || '';
  $('f-maint').checked = !!card.maintenance;
  $('btn-save').textContent = '保存修改';
  $('btn-cancel-edit').hidden = false;
  $('f-name').focus();
  $('modal-manage').querySelector('.modal__panel').scrollTo({ top: 0, behavior: 'smooth' });
}

function renderManageList() {
  var ul = $('card-list');
  ul.innerHTML = '';
  var all = state.cardsAll.slice().sort(function (a, b) { return (a.order || 0) - (b.order || 0); });
  $('manage-count').textContent = '(' + all.length + ')';

  all.forEach(function (c) {
    var li = document.createElement('li');
    li.className = 'mrow';
    li.setAttribute('draggable', 'true');
    li.setAttribute('data-id', String(c.id));
    li.innerHTML =
      '<div class="mrow__icon">' + iconSvg(c.icon) + '</div>' +
      '<div class="mrow__main">' +
        '<div class="mrow__name">' + esc(c.name) +
          (c.status === 'DISABLED' ? '<span class="off">停用</span>' : '') +
          (c.maintenance ? '<span class="maint">维护中</span>' : '') +
        '</div>' +
        '<div class="mrow__url" title="' + esc(c.url) + '">' + esc(hostOf(c.url)) + '</div>' +
      '</div>' +
      '<div class="mrow__actions">' +
        '<button class="iconbtn" type="button" data-act="edit" title="编辑"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M16.5 3.5a2.1 2.1 0 0 1 3 3L8 18l-4.5 1.5L5 15z"/></svg></button>' +
        '<button class="iconbtn" type="button" data-act="toggle" title="' + (c.status === 'DISABLED' ? '启用' : '停用') + '">' +
          (c.status === 'DISABLED'
            ? '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M12 3v8"/><path d="M6.3 6.5a8 8 0 1 0 11.4 0"/></svg>'
            : '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><rect x="6" y="6" width="12" height="12" rx="2"/></svg>') +
        '</button>' +
        '<button class="iconbtn" type="button" data-act="maint" title="' + (c.maintenance ? '结束维护' : '设为维护') + '">' +
          '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14.7 6.3a3.5 3.5 0 0 0 4.6 4.6L21 13l-8 8-2.1-2.1a3.5 3.5 0 0 0-4.6-4.6L4 12l8-8z"/></svg></button>' +
        '<button class="iconbtn" type="button" data-act="del" title="删除"><svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M4 7h16M9 7V5h6v2M7 7l1 13h8l1-13"/></svg></button>' +
      '</div>';

    /* 拖拽排序：仅桌面端 HTML5 drag 生效，不影响行内按钮点击 */
    li.addEventListener('dragstart', function (ev) {
      dragRow = li;
      li.classList.add('mrow--dragging');
      if (ev.dataTransfer) {
        ev.dataTransfer.effectAllowed = 'move';
        try { ev.dataTransfer.setData('text/plain', String(c.id)); } catch (e) {}
      }
    });
    li.addEventListener('dragend', function () {
      li.classList.remove('mrow--dragging');
      clearDragMarks();
      dragRow = null;
    });

    li.querySelector('[data-act="edit"]').addEventListener('click', function () { startEdit(c); });
    li.querySelector('[data-act="toggle"]').addEventListener('click', function () {
      var next = c.status === 'DISABLED' ? 'ACTIVE' : 'DISABLED';
      api(API.cards + '/' + c.id, {
        method: 'PUT',
        body: JSON.stringify({ status: next, version: c.version })
      }).then(function () {
        toast(next === 'ACTIVE' ? '已启用「' + c.name + '」' : '已停用「' + c.name + '」', 'ok');
        reloadAll();
      }).catch(function (e) { toast('操作失败：' + e.message, 'err'); });
    });
    li.querySelector('[data-act="maint"]').addEventListener('click', function () {
      api(API.cards + '/' + c.id, {
        method: 'PUT',
        body: JSON.stringify({ maintenance: !c.maintenance, version: c.version })
      }).then(function () {
        toast(!c.maintenance ? '「' + c.name + '」已进入维护模式' : '「' + c.name + '」已恢复探测', 'ok');
        reloadAll();
      }).catch(function (e) { toast('操作失败：' + e.message, 'err'); });
    });
    li.querySelector('[data-act="del"]').addEventListener('click', function () {
      state.deleting = c;
      $('confirm-text').textContent = '确定删除「' + c.name + '」吗？该操作可在数据库中恢复（软删）。';
      openModal('modal-confirm');
    });
    ul.appendChild(li);
  });
}

/* ---------------- 管理列表：拖拽排序 ---------------- */
function clearDragMarks() {
  Array.prototype.forEach.call($cardList.querySelectorAll('.mrow--over'), function (el) {
    el.classList.remove('mrow--over', 'mrow--over-below');
  });
  dragOverRow = null;
}

function onListDragOver(ev) {
  if (!dragRow) return;
  ev.preventDefault();
  if (ev.dataTransfer) ev.dataTransfer.dropEffect = 'move';
  var li = ev.target && ev.target.closest ? ev.target.closest('.mrow') : null;
  if (li === dragRow) li = null;
  if (!li) return;  // 指针落在行间空隙：保留上一次的插入指示线
  var rect = li.getBoundingClientRect();
  var below = (ev.clientY - rect.top) > rect.height / 2;
  if (li !== dragOverRow) {
    clearDragMarks();
    dragOverRow = li;
    li.classList.add('mrow--over');
  }
  li.classList.toggle('mrow--over-below', below);
}

function onListDrop(ev) {
  if (!dragRow) return;
  ev.preventDefault();
  var target = ev.target && ev.target.closest ? ev.target.closest('.mrow') : null;
  if (target === dragRow && !dragOverRow) { clearDragMarks(); return; }  // 原地放下，不改顺序
  var li = target === dragRow ? dragOverRow : target;
  if (!li) li = dragOverRow;  // 落在空隙时按上一次指示的行插入
  var before = null;
  if (li) {
    var rect = li.getBoundingClientRect();
    var below = (ev.clientY - rect.top) > rect.height / 2;
    before = below ? li.nextElementSibling : li;
  }
  if (before === dragRow) before = dragRow.nextElementSibling;
  $cardList.insertBefore(dragRow, before);  // before 为 null 时追加到末尾
  clearDragMarks();
  persistOrder();
}

/* 拖拽结束后按 10,20,30… 重排 order，仅对变化的卡片逐个 PUT（带各自 version 乐观锁） */
function persistOrder() {
  var byId = {};
  state.cardsAll.forEach(function (c) { byId[String(c.id)] = c; });

  var tasks = [];
  Array.prototype.forEach.call($cardList.querySelectorAll('.mrow'), function (li, i) {
    var c = byId[li.getAttribute('data-id')];
    if (!c) return;
    var next = (i + 1) * 10;
    if (Number(c.order) !== next) tasks.push({ id: c.id, version: c.version, order: next });
  });
  if (!tasks.length) return;

  var chain = Promise.resolve();
  tasks.forEach(function (t) {
    chain = chain.then(function () {
      return api(API.cards + '/' + t.id, {
        method: 'PUT',
        body: JSON.stringify({ order: t.order, version: t.version })
      });
    });
  });

  chain.then(function () {
    toast('排序已保存', 'ok');
    return reloadAll();
  }).catch(function (e) {
    if (e && e.status === 409) toast('排序冲突，已刷新', 'err');
    else toast('排序保存失败：' + ((e && e.message) || '未知错误'), 'err');
    reloadAll();  // 失败回滚：重新拉取真实顺序
  });
}

/* 重新拉取全量卡片（含停用）供管理列表使用 */
function reloadAll() {
  return api(API.cardsAll).then(function (res) {
    state.cardsAll = (res && res.data) || [];
    renderManageList();
    return refresh();
  }).catch(function (e) {
    toast('列表刷新失败：' + e.message, 'err');
  });
}

function submitForm(ev) {
  ev.preventDefault();
  var payload = {
    name: $('f-name').value.trim(),
    url: $('f-url').value.trim(),
    icon: $('f-icon').value,
    category: $('f-category').value.trim(),
    description: $('f-desc').value.trim(),
    maintenance: $('f-maint').checked,
    port: $('f-port').value.trim(),
    order: parseInt($('f-order').value, 10) || 0,
    status: $('f-status').value
  };
  if (!payload.name || !payload.url) { toast('名称和 URL 必填', 'err'); return; }

  var btn = $('btn-save');
  btn.disabled = true;

  var req;
  if (state.editing) {
    payload.version = state.editing.version;
    req = api(API.cards + '/' + state.editing.id, { method: 'PUT', body: JSON.stringify(payload) });
  } else {
    delete payload.status; // 新建默认 ACTIVE
    req = api(API.cards, { method: 'POST', body: JSON.stringify(payload) });
  }

  req.then(function () {
    toast(state.editing ? '已保存「' + payload.name + '」' : '已新增「' + payload.name + '」', 'ok');
    resetForm();
    return reloadAll();
  }).catch(function (e) {
    toast('保存失败：' + e.message, 'err');
  }).finally(function () { btn.disabled = false; });
}

/* ---------------- 事件绑定 ---------------- */
function bindEvents() {
  $btnRefresh.addEventListener('click', refresh);

  $btnManage.addEventListener('click', function () {
    fillIconSelect();
    resetForm();
    openModal('modal-manage');
    reloadAll();
  });

  $('card-form').addEventListener('submit', submitForm);
  $('btn-cancel-edit').addEventListener('click', function () { resetForm(); });

  $('btn-confirm-del').addEventListener('click', function () {
    var c = state.deleting;
    if (!c) return;
    api(API.cards + '/' + c.id, { method: 'DELETE' }).then(function () {
      toast('已删除「' + c.name + '」', 'ok');
      state.deleting = null;
      closeModal('modal-confirm');
      reloadAll();
    }).catch(function (e) { toast('删除失败：' + e.message, 'err'); });
  });

  document.querySelectorAll('[data-close]').forEach(function (el) {
    el.addEventListener('click', function () { closeModal('modal-' + el.getAttribute('data-close')); });
  });

  /* 搜索（150ms 防抖，避免每次按键全量重绘） */
  $search.addEventListener('input', function () {
    state.query = $search.value;
    saveFilters();
    clearTimeout(searchTimer);
    searchTimer = setTimeout(function () { renderGrid(); }, SEARCH_DEBOUNCE);
  });

  /* 管理列表拖拽排序（列表级监听，行内只负责标记状态） */
  $cardList.addEventListener('dragover', onListDragOver);
  $cardList.addEventListener('drop', onListDrop);
  $cardList.addEventListener('dragleave', function (ev) {
    if (!dragRow) return;
    if (!ev.relatedTarget || !$cardList.contains(ev.relatedTarget)) clearDragMarks();
  });

  document.addEventListener('keydown', function (ev) {
    if (ev.key === 'Tab') { trapFocus(ev); return; }
    if (ev.key === '/' && !anyModalOpen() && document.activeElement !== $search) {
      ev.preventDefault();
      $search.focus();
      $search.select();
    } else if (ev.key === 'Enter' && document.activeElement === $search) {
      /* 回车直达：打开当前筛选结果中的第一个卡片 */
      var first = $grid.querySelector('a.card');
      if (first) { ev.preventDefault(); first.click(); }
    } else if (ev.key === 'Escape') {
      if (!$('modal-manage').hidden || !$('modal-confirm').hidden) { closeAllModals(); }
      else if (document.activeElement === $search) {
        $search.value = ''; state.query = ''; clearTimeout(searchTimer); saveFilters();
        renderGrid(); $search.blur();
      }
    }
  });

  /* 主题 */
  $btnTheme.addEventListener('click', function () {
    var html = document.documentElement;
    var current = html.getAttribute('data-theme') || (matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light');
    var next = current === 'dark' ? 'light' : 'dark';
    html.setAttribute('data-theme', next);
    try { localStorage.setItem('portal-theme', next); } catch (e) {}
  });

  /* 回到前台刷新 */
  document.addEventListener('visibilitychange', function () {
    if (!document.hidden) refresh();
  });

  setInterval(function () { if (!document.hidden) refresh(); }, REFRESH_MS);

  /* 相对时间每 20s 就地刷新（不重新请求，节省盒子资源） */
  setInterval(function () {
    if (document.hidden) return;
    var nodes = document.querySelectorAll('.card__time[data-ts]');
    Array.prototype.forEach.call(nodes, function (el) {
      el.textContent = relTime(el.getAttribute('data-ts'));
    });
  }, 20000);

  /* 离线/恢复提示（家庭网络抖动时给明确反馈） */
  window.addEventListener('offline', function () { toast('网络已断开，显示最近缓存数据', 'err'); });
  window.addEventListener('online', function () { toast('网络已恢复', 'ok'); });
}

/* ---------------- 启动 ---------------- */
function registerServiceWorker() {
  /* PWA：仅 https / localhost 环境注册；失败静默（不影响页面功能） */
  if (!('serviceWorker' in navigator)) return;
  if (location.protocol !== 'https:' && location.hostname !== 'localhost' && location.hostname !== '127.0.0.1') return;
  window.addEventListener('load', function () {
    navigator.serviceWorker.register('./sw.js').catch(function () {});
  });
}

function initTheme() {
  var saved = null;
  try { saved = localStorage.getItem('portal-theme'); } catch (e) {}
  if (saved) document.documentElement.setAttribute('data-theme', saved);
}

function init() {
  initTheme();
  registerServiceWorker();
  loadFilters();  // 恢复上次的分类 / 搜索词（不自动聚焦搜索框）
  bindEvents();
  api(API.meta).then(function (res) {
    if (res && res.data && res.data.version) $version.textContent = 'v' + res.data.version;
  }).catch(function () {});
  refresh();
}

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', init);
} else {
  init();
}