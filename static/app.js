/* Prompt 图书馆 · 前端交互
 * 数据全部来自本机 FastAPI 服务；本文件不依赖任何外部库与 CDN。
 */
(function () {
  'use strict';

  var MD = window.FolioMarkdown;
  var $ = function (sel, root) { return (root || document).querySelector(sel); };
  var $$ = function (sel, root) { return Array.prototype.slice.call((root || document).querySelectorAll(sel)); };

  // -------------------------------------------------------------------------
  // 常量
  // -------------------------------------------------------------------------

  // 书脊装帧色：7 种深色布面 + 1 种羊皮纸浅色。
  // 全部满足 WCAG 正文对比度 AAA（≥ 7:1），徽记与馆藏号对比度 ≥ 5.3:1；
  // 深色书脊统一用暖象牙白字，浅色书脊用近黑墨字，避免赭黄 / 浅棕这类发灰的组合。
  var SPINE_PALETTE = [
    { name: 'oxblood',  bg: '#7A2E2A', fg: '#FAF0DD', accent: '#E3C183' }, // 绛红
    { name: 'navy',     bg: '#1E3A4C', fg: '#F5EDDD', accent: '#D8BB83' }, // 墨蓝
    { name: 'forest',   bg: '#2F5245', fg: '#F5F0E1', accent: '#E0C994' }, // 松绿
    { name: 'charcoal', bg: '#26231F', fg: '#F6EEDD', accent: '#D2B37C' }, // 炭黑
    { name: 'indigo',   bg: '#3B3E63', fg: '#F5EFE3', accent: '#D9C08C' }, // 黛紫
    { name: 'walnut',   bg: '#4A3529', fg: '#F7EFDF', accent: '#DABE8B' }, // 胡桃
    { name: 'teal',     bg: '#24494A', fg: '#F4EFE2', accent: '#DDC795' }, // 深青
    { name: 'parchment', bg: '#E4D5B7', fg: '#211913', accent: '#7A2E2A', light: true } // 羊皮纸
  ];
  var SHELF_MARK_PALETTE = SPINE_PALETTE.filter(function (p) { return !p.light; });

  var TYPE_META = {
    prompt: { label: '提示词', badge: '提', en: 'PROMPT', kind: '提示词手稿', popKind: '提示词手稿 · PROMPT', color: '#8E3B2E' },
    skill: { label: '技能', badge: '技', en: 'SKILL', kind: '技能卷轴', popKind: '技能卷轴 · SKILL', color: '#2F5D50' }
  };

  var READING_SIZES = [15.5, 17, 18.5, 20, 21.5, 23];
  var DEFAULT_READING_SIZE = 18.5;
  var BOOKS_PER_TIER = 11;
  var MAX_FILE_BYTES = 600 * 1024;
  var MAX_FILES = 300;
  var ALLOWED_EXT = ['.md', '.markdown', '.txt', '.prompt'];
  var SORTS = ['default', 'opened', 'updated', 'created', 'title'];
  var BASE_TITLE = 'Prompt 图书馆 · 提示词与技能馆藏';

  var LOADER_HTML = [
    '<div class="library-loader" aria-hidden="true">',
    '  <div class="loader-shelf">',
    '    <span style="--h:196px;--w:54px;--c:#7A2E2A"></span>',
    '    <span style="--h:214px;--w:62px;--c:#1E3A4C"></span>',
    '    <span style="--h:226px;--w:56px;--c:#2F5245"></span>',
    '    <span style="--h:232px;--w:64px;--c:#26231F"></span>',
    '    <span style="--h:220px;--w:60px;--c:#4A3529"></span>',
    '    <span style="--h:236px;--w:58px;--c:#E4D5B7"></span>',
    '    <span style="--h:204px;--w:56px;--c:#3B3E63"></span>',
    '  </div>',
    '  <p>正在整理书架…</p>',
    '</div>'
  ].join('');

  var EMPTY_ART = [
    '<svg class="empty-art" viewBox="0 0 132 96" aria-hidden="true">',
    '  <ellipse cx="66" cy="88" rx="52" ry="4" fill="#3A2A1C" opacity=".08"/>',
    '  <rect x="18" y="50" width="22" height="34" rx="1.5" fill="#7A2E2A"/>',
    '  <rect x="22" y="55" width="2" height="23" fill="#E3C183" opacity=".75"/>',
    '  <rect x="42" y="40" width="24" height="44" rx="1.5" fill="#1E3A4C"/>',
    '  <rect x="46" y="45" width="2" height="32" fill="#D8BB83" opacity=".75"/>',
    '  <rect x="68" y="54" width="20" height="30" rx="1.5" fill="#2F5245"/>',
    '  <g transform="rotate(-8 58 38)">',
    '    <rect x="16" y="32" width="22" height="52" rx="1.5" fill="#E4D5B7"/>',
    '    <rect x="20" y="37" width="2" height="40" fill="#7A2E2A" opacity=".7"/>',
    '  </g>',
    '  <rect x="12" y="84" width="108" height="4" rx="1" fill="#4A3225"/>',
    '</svg>'
  ].join('');

  // -------------------------------------------------------------------------
  // 状态
  // -------------------------------------------------------------------------

  var state = {
    view: 'shelf',
    lastListView: 'shelf',
    typeFilter: 'all',
    shelfFilter: 'all',
    favOnly: false,
    q: '',
    sort: 'default',
    books: [],
    meta: { stats: { total: 0, prompts: 0, skills: 0, shelves: 0, favorites: 0, words: 0, last_updated: null }, shelves: [] },
    loading: true,
    refreshSeq: 0,

    currentBook: null,
    readerOpen: false,
    opening: false,
    readerFrom: 'shelf',
    readerLang: 'source',
    readerLangUserSet: false,
    translatePollTimer: null,
    editingId: null,
    editingFromReader: false,
    editorTab: 'write',
    modalReturnFocus: null,

    importTab: 'upload',
    importFiles: [],
    importBusy: false,

    llm: null,
    llmLoading: false,
    llmError: '',
    llmForm: { base_url: '', api_key: '', model: '' },
    llmFormReady: false,
    llmShowKey: false,
    llmTest: null,
    llmBusy: '',

    font: { size: DEFAULT_READING_SIZE, family: 'serif' },
    searchTimer: null,
    popTimer: null,
    popHideTimer: null,
    confirmResolver: null,
    scrollRaf: null
  };

  var els = {};

  // -------------------------------------------------------------------------
  // 基础工具
  // -------------------------------------------------------------------------

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function storeGet(key) {
    try { return window.localStorage.getItem(key); } catch (e) { return null; }
  }
  function storeSet(key, value) {
    try { window.localStorage.setItem(key, value); } catch (e) { /* 忽略隐私模式限制 */ }
  }

  function hashString(str) {
    var h = 0;
    for (var i = 0; i < str.length; i++) h = ((h << 5) - h + str.charCodeAt(i)) | 0;
    return Math.abs(h);
  }

  function typeMeta(type) { return TYPE_META[type] || TYPE_META.prompt; }
  function paletteFor(book) { return SPINE_PALETTE[Math.abs(Number(book.id) || 0) % SPINE_PALETTE.length]; }
  function shelfColor(name) { return SHELF_MARK_PALETTE[hashString(String(name)) % SHELF_MARK_PALETTE.length].bg; }

  function parseDate(iso) {
    if (!iso) return null;
    var d = new Date(iso);
    return isNaN(d.getTime()) ? null : d;
  }
  function fmtDate(iso) {
    var d = parseDate(iso);
    if (!d) return '—';
    var now = new Date();
    var md = (d.getMonth() + 1) + '\u2060月\u00a0' + d.getDate() + '\u2060日';
    return d.getFullYear() === now.getFullYear() ? md : d.getFullYear() + '年' + md;
  }
  function fmtFullDate(iso) {
    var d = parseDate(iso);
    if (!d) return '—';
    function pad(n) { return n < 10 ? '0' + n : '' + n; }
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }
  function fmtNumber(n) { return Number(n || 0).toLocaleString('zh-CN'); }
  function fmtWords(n) {
    n = Number(n || 0);
    if (n >= 10000) return (n / 10000).toFixed(1).replace(/\.0$/, '') + ' 万';
    return fmtNumber(n);
  }
  function fmtBytes(n) {
    n = Number(n || 0);
    if (n < 1024) return n + ' B';
    if (n < 1024 * 1024) return (n / 1024).toFixed(n < 10240 ? 1 : 0) + ' KB';
    return (n / 1024 / 1024).toFixed(1) + ' MB';
  }
  function sanitizeFilename(name) {
    return String(name || '未命名').replace(/[<>:"/\\|?*\x00-\x1f]/g, '').replace(/\s+/g, '-').replace(/-+/g, '-').replace(/^[-.]+|[-.]+$/g, '').slice(0, 48) || 'untitled';
  }

  function toast(message, kind) {
    var el = document.createElement('div');
    el.className = 'toast' + (kind === 'error' ? ' is-error' : '');
    el.textContent = message;
    els.toastStack.appendChild(el);
    var life = kind === 'error' ? 4200 : 2800;
    window.setTimeout(function () {
      el.classList.add('is-leaving');
      window.setTimeout(function () { if (el.parentNode) el.parentNode.removeChild(el); }, 240);
    }, life);
  }

  function api(path, options) {
    options = options || {};
    var opts = { method: options.method || 'GET', headers: {} };
    if (options.body !== undefined && options.body !== null) {
      opts.headers['Content-Type'] = 'application/json';
      opts.body = JSON.stringify(options.body);
    }
    return window.fetch(path, opts).then(function (res) {
      var ct = res.headers.get('content-type') || '';
      var parse = ct.indexOf('application/json') !== -1 ? res.json().catch(function () { return null; }) : Promise.resolve(null);
      return parse.then(function (data) {
        if (!res.ok) {
          var msg = data && data.detail;
          if (Array.isArray(msg)) msg = msg.map(function (x) { return x.msg || ''; }).join('；');
          throw new Error(msg || '请求失败（' + res.status + '）');
        }
        return data;
      });
    }, function () {
      throw new Error('无法连接本地服务，请确认「Prompt 图书馆」仍在运行。');
    });
  }

  // -------------------------------------------------------------------------
  // 书脊几何与卡片
  // -------------------------------------------------------------------------

  // 书脊竖排时尽量在语义边界换列，避免把词从中间劈开
  var TITLE_CONNECTORS = '与和的或为对在将把用从到让向给等及';
  var TITLE_SEGMENTS = [
    '提示词', '技能', '官方', '模型', '身份', '声明', '名称', '工具', '调用', '总结',
    '长文', '写作', '格式', '数学', '公式', '演示', '文稿', '主动', '执行', '谨慎',
    '并行', '降低', '选定', '方案', '克制', '思考', '上下文', '压缩', '长任务',
    '规划', '复杂', '研究', '子智能体', '委派', '清理', '临时', '文件', '避免',
    '过度', '工程', '通用', '解法', '硬编码', '代码', '前端', '审美', '约束',
    '结果', '反思', '架构', '草图', '竞技', '择优', '养成', '模式', '文本', '清债',
    '复述', '目标', '演示', '实证', '状态机', '流程图', '上手', '改造', '仓库',
    '环境', '追赶', '进度', '例程', '事件', '驱动', '原则', '日常', '验证', '规则',
    '设计', '评审', '分析', '清单', '指南', '手册', '流程', '模板', '系统', '优化'
  ];

  function splitTitleColumns(chars, cols, perCol) {
    var n = chars.length;
    if (cols === 1) return [chars.join('')];
    if (cols === 2 && n <= perCol * 2) {
      var lo = Math.max(1, n - perCol);
      var hi = Math.min(perCol, n - 1);
      var candidates = [];
      for (var b = lo; b <= hi; b++) candidates.push(b);
      candidates.sort(function (a, b2) { return Math.abs(a - n / 2) - Math.abs(b2 - n / 2) || a - b2; });
      for (var i = 0; i < candidates.length; i++) {
        var cut = candidates[i];
        var left = chars.slice(0, cut).join('').trim();
        var right = chars.slice(cut).join('').trim();
        if (!left || !right) continue;
        var prev = chars[cut - 1];
        var next = chars[cut];
        var natural = prev === ' ' || next === ' ' ||
          TITLE_CONNECTORS.indexOf(prev) !== -1 || TITLE_CONNECTORS.indexOf(next) !== -1;
        for (var w = 0; w < TITLE_SEGMENTS.length && !natural; w++) {
          var word = TITLE_SEGMENTS[w];
          if (chars.slice(Math.max(0, cut - word.length), cut).join('') === word) natural = true;
          if (chars.slice(cut, cut + word.length).join('') === word) natural = true;
        }
        if (natural) return [left, right];
      }
    }
    var base = Math.ceil(n / cols);
    var out = [];
    for (var c = 0; c < cols; c++) {
      var chunk = chars.slice(c * base, (c + 1) * base);
      if (chunk.length) out.push(chunk.join(''));
    }
    return out;
  }

  function spineGeometry(title) {
    var chars = Array.from(String(title || ''));
    var len = chars.length;
    // 字号 16px 时：6 / 8 / 9 个字一列，对应三种书脊高度
    var h = len <= 6 ? 216 : (len <= 16 ? 242 : 260);
    var avail = h - 84;
    var perCol = Math.max(5, Math.floor(avail / 19.0));
    var cols = Math.min(3, Math.max(1, Math.ceil(len / perCol)));
    var arr = chars;
    if (len > cols * perCol) arr = chars.slice(0, cols * perCol - 1).concat('…');
    return { h: h, w: 52 + (cols - 1) * 17, cols: cols, lines: splitTitleColumns(arr, cols, perCol) };
  }

  function spineHTML(book) {
    var tm = typeMeta(book.type);
    var pal = paletteFor(book);
    var geo = spineGeometry(book.title);
    var verticalTitle = geo.lines.map(esc).join('<br>');
    return '<button type="button" class="spine' + (pal.light ? ' is-light' : '') + '" data-id="' + book.id + '"' +
      ' style="--w:' + geo.w + 'px;--h:' + geo.h + 'px;--bg:' + pal.bg + ';--fg:' + pal.fg + ';--accent:' + pal.accent + ';"' +
      ' aria-label="《' + esc(book.title) + '》，' + tm.label + '，书架：' + esc(book.shelf) + '，点击取阅">' +
      (book.favorite ? '<span class="spine-ribbon" aria-hidden="true"></span>' : '') +
      '<span class="spine-band spine-band-top" aria-hidden="true"></span>' +
      '<span class="spine-badge" aria-hidden="true">' + tm.badge + '</span>' +
      '<span class="spine-title" aria-hidden="true"><span>' + verticalTitle + '</span></span>' +
      '<span class="spine-band spine-band-bottom" aria-hidden="true"></span>' +
      '<span class="spine-no" aria-hidden="true">' + esc(book.catalog_no) + '</span>' +
      '</button>';
  }

  function ghostSpineHTML(shelfName) {
    return '<button type="button" class="spine spine-ghost" data-new="' + esc(shelfName) + '"' +
      ' aria-label="在「' + esc(shelfName) + '」新书入馆">' +
      '<span class="ghost-plus" aria-hidden="true">＋</span>' +
      '<span class="spine-title" aria-hidden="true"><span>新书入馆</span></span>' +
      '</button>';
  }

  function schedulePop(el) {
    window.clearTimeout(state.popHideTimer);
    window.clearTimeout(state.popTimer);
    state.popTimer = window.setTimeout(function () { showPop(el); }, 95);
  }
  function hidePopSoon() {
    window.clearTimeout(state.popTimer);
    window.clearTimeout(state.popHideTimer);
    state.popHideTimer = window.setTimeout(hidePop, 70);
  }
  function hidePop() {
    window.clearTimeout(state.popTimer);
    window.clearTimeout(state.popHideTimer);
    if (els.bookPop) els.bookPop.hidden = true;
  }
  function showPop(el) {
    var id = Number(el.getAttribute('data-id'));
    var book = state.books.filter(function (b) { return b.id === id; })[0];
    if (!book || !els.bookPop) return;
    var tm = typeMeta(book.type);
    var pal = paletteFor(book);
    var tags = (book.tags || []).slice(0, 4).map(function (t) { return '<span class="pop-tag">' + esc(t) + '</span>'; }).join('');
    els.bookPop.style.setProperty('--pop-color', pal.light ? pal.accent : pal.bg);
    els.bookPop.innerHTML =
      '<div class="pop-top"><span class="pop-kind">' + tm.popKind + '</span><span>' + esc(book.catalog_no) + '</span></div>' +
      '<div class="pop-title">' + esc(book.title) + '</div>' +
      '<p class="pop-summary">' + esc(book.summary || '还没有写简介，打开读一读吧。') + '</p>' +
      (tags ? '<div class="pop-tags">' + tags + '</div>' : '') +
      '<div class="pop-foot"><span>' + fmtWords(book.word_count) + ' 字 · ' + (book.read_count ? '取阅 ' + book.read_count + ' 次' : '尚未取阅') +
      (book.zh_status === 'done' ? ' · 中文版' : (book.zh_status === 'pending' || book.zh_status === 'translating' ? ' · 翻译中' : '')) +
      '</span><span class="pop-cta">点击取阅 →</span></div>';

    els.bookPop.style.visibility = 'hidden';
    els.bookPop.hidden = false;
    var rect = el.getBoundingClientRect();
    var popW = 314;
    var popH = els.bookPop.offsetHeight;
    var left = rect.right + 14;
    if (left + popW > window.innerWidth - 12) left = rect.left - popW - 14;
    if (left < 12) left = 12;
    var top = rect.top + 8;
    var maxTop = window.innerHeight - popH - 12;
    if (top > maxTop) top = maxTop;
    if (top < 12) top = 12;
    els.bookPop.style.left = left + 'px';
    els.bookPop.style.top = top + 'px';
    els.bookPop.style.visibility = 'visible';
  }

  // -------------------------------------------------------------------------
  // 视图：侧栏、标题、书架、目录
  // -------------------------------------------------------------------------

  function buildQuery() {
    var p = new URLSearchParams();
    if (state.q.trim()) p.set('q', state.q.trim());
    if (state.typeFilter !== 'all') p.set('type', state.typeFilter);
    if (state.shelfFilter !== 'all') p.set('shelf', state.shelfFilter);
    if (state.favOnly) p.set('favorite', '1');
    if (state.sort !== 'default') p.set('sort', state.sort);
    var s = p.toString();
    return s ? '?' + s : '';
  }

  function hasActiveFilters() {
    return !!(state.q.trim() || state.typeFilter !== 'all' || state.favOnly || state.shelfFilter !== 'all');
  }

  function refreshAll(opts) {
    opts = opts || {};
    var seq = ++state.refreshSeq;
    if (!opts.silent && state.books.length === 0) {
      state.loading = true;
      renderSkeleton();
    }
    return Promise.all([
      api('/api/meta'),
      api('/api/books' + buildQuery()),
      api('/api/settings/llm').catch(function () { return null; })
    ]).then(function (results) {
      if (seq !== state.refreshSeq) return;
      var meta = results[0];
      var list = results[1];
      var llmStatus = results[2];
      state.meta = meta;
      state.books = list.items || [];
      state.loading = false;
      if (llmStatus && typeof llmStatus.configured === 'boolean') {
        state.llm = llmStatus;
        syncLlmForm(llmStatus, false);
      }
      if (state.shelfFilter !== 'all' && !meta.shelves.some(function (s) { return s.name === state.shelfFilter; })) {
        state.shelfFilter = 'all';
        return refreshAll({ silent: true });
      }
      renderSidebar();
      renderDatalist();
      renderHead();
      renderView();
    }).catch(function (err) {
      if (seq !== state.refreshSeq) return;
      state.loading = false;
      renderLoadError(err.message);
      toast(err.message, 'error');
    });
  }

  function renderSidebar() {
    var stats = state.meta.stats || {};
    els.countAll.textContent = stats.total || 0;
    els.countFav.textContent = stats.favorites || 0;

    var inLibrary = state.view !== 'settings';
    $$('#quickNav .side-item').forEach(function (btn) {
      var nav = btn.getAttribute('data-nav');
      var active = nav === 'favorite' ? (inLibrary && state.favOnly) : (inLibrary && !state.favOnly && state.shelfFilter === 'all');
      btn.classList.toggle('is-active', active);
      if (active) btn.setAttribute('aria-current', 'true'); else btn.removeAttribute('aria-current');
    });

    var shelves = state.meta.shelves || [];
    els.shelfNav.innerHTML = shelves.map(function (s) {
      var active = inLibrary && !state.favOnly && state.shelfFilter === s.name;
      return '<button type="button" class="side-item' + (active ? ' is-active' : '') + '" data-shelf="' + esc(s.name) + '"' + (active ? ' aria-current="true"' : '') + '>' +
        '<span class="shelf-mark" style="background:' + shelfColor(s.name) + '" aria-hidden="true"></span>' +
        '<span class="side-label" title="' + esc(s.name) + '">' + esc(s.name) + '</span>' +
        '<span class="side-count">' + s.count + '</span>' +
        '</button>';
    }).join('') || '<p class="side-empty">还没有书架</p>';

    if (els.llmNavBtn) {
      var llmOn = state.view === 'settings';
      els.llmNavBtn.classList.toggle('is-active', llmOn);
      if (llmOn) els.llmNavBtn.setAttribute('aria-current', 'true'); else els.llmNavBtn.removeAttribute('aria-current');
      updateLlmSideStatus();
    }
  }

  function updateLlmSideStatus() {
    if (!els.llmSideStatus) return;
    var configured = !!(state.llm && state.llm.configured);
    els.llmSideStatus.textContent = configured ? '已接入' : '未接入';
    els.llmSideStatus.classList.toggle('is-on', configured);
  }

  function renderDatalist() {
    els.shelfOptions.innerHTML = (state.meta.shelves || []).map(function (s) {
      return '<option value="' + esc(s.name) + '"></option>';
    }).join('');
  }

  function renderHead() {
    var stats = state.meta.stats || {};
    var shelfMeta = (state.meta.shelves || []).filter(function (s) { return s.name === state.shelfFilter; })[0];
    var isAll = !state.favOnly && state.shelfFilter === 'all';

    var eyebrow = state.favOnly ? '我的收藏' : (state.shelfFilter !== 'all' ? '书架' : '全部馆藏');
    var title = state.favOnly ? '我的收藏' : (state.shelfFilter !== 'all' ? state.shelfFilter : (state.view === 'shelf' ? '我的书架' : '馆藏目录'));
    var sub = '';

    if (!stats.total) {
      sub = '书架还空着。写一本新书，或把散落在各个项目里的文件收进来。';
    } else if (state.favOnly) {
      sub = '已收藏 ' + (stats.favorites || 0) + ' 本，方便随时反复取阅。';
      if (hasActiveFilters()) sub += ' 当前显示 ' + state.books.length + ' 本。';
    } else if (state.shelfFilter !== 'all' && shelfMeta) {
      sub = '本架共 ' + shelfMeta.count + ' 本藏书，其中提示词 ' + shelfMeta.prompt_count + ' 本、技能 ' + shelfMeta.skill_count + ' 本。';
      if (hasActiveFilters()) sub += ' 当前筛出 ' + state.books.length + ' 本。';
    } else {
      sub = '共 ' + (stats.total || 0) + ' 本藏书，分在 ' + (stats.shelves || 0) + ' 座书架上，约 ' + fmtWords(stats.words) + ' 字';
      if (stats.last_updated) sub += ' · 最近整理 ' + fmtDate(stats.last_updated);
      sub += '。';
      if (hasActiveFilters()) sub += ' 当前筛出 ' + state.books.length + ' 本。';
    }

    if (state.view === 'settings') {
      eyebrow = '设置';
      title = 'LLM 接入';
      sub = '把大模型 API 接到本馆 —— 英文提示词与技能的中文版自动翻译，都走这里配置的接口。';
    }

    els.collectionEyebrow.textContent = eyebrow;
    els.collectionTitle.textContent = title;
    els.collectionSub.textContent = sub;
    els.collectionTools.hidden = state.view === 'settings';

    $$('.view-tab').forEach(function (tab) {
      var on = state.view !== 'settings' && tab.getAttribute('data-view') === state.view;
      tab.classList.toggle('is-active', on);
      if (on) tab.setAttribute('aria-current', 'page'); else tab.removeAttribute('aria-current');
    });
    $$('#typePills .pill').forEach(function (pill) {
      var on = pill.getAttribute('data-type') === state.typeFilter;
      pill.classList.toggle('is-active', on);
      pill.setAttribute('aria-pressed', String(on));
    });
    els.sortSelect.value = state.sort;

    if (state.view !== 'settings' && state.q.trim()) {
      els.activeSearch.hidden = false;
      els.activeSearchText.textContent = '搜索「' + state.q.trim() + '」 · 找到 ' + state.books.length + ' 本';
    } else {
      els.activeSearch.hidden = true;
    }

    if (!state.readerOpen) document.title = BASE_TITLE;
  }

  function renderView() {
    els.shelfView.hidden = state.view !== 'shelf';
    els.catalogView.hidden = state.view !== 'catalog';
    els.settingsView.hidden = state.view !== 'settings';
    if (state.view === 'shelf') renderShelfView();
    else if (state.view === 'catalog') renderCatalogView();
    else renderSettingsView();
  }

  function emptyStateHTML(kind) {
    if (kind === 'empty') {
      return '<div class="empty-state">' + EMPTY_ART +
        '<h3 class="empty-title">书架还空着</h3>' +
        '<p class="empty-text">把散落在不同项目里的 Prompt 和 Skill 收进来。可以手写一本新书，也可以直接导入文件，或扫描本机上的技能目录。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-primary" data-empty-action="new">＋ 新书入馆</button>' +
        '<button type="button" class="btn btn-ghost" data-empty-action="import">导入文件 / 扫描目录</button></div></div>';
    }
    if (kind === 'favorite') {
      return '<div class="empty-state">' + EMPTY_ART +
        '<h3 class="empty-title">还没有收藏的书</h3>' +
        '<p class="empty-text">在阅览室右上角，或目录每一行的末尾点一下书签，把常读的书收进来。</p>' +
        '<div class="empty-actions"><button type="button" class="btn btn-ghost" data-empty-action="clear">回到全部馆藏</button></div></div>';
    }
    return '<div class="empty-state">' + EMPTY_ART +
      '<h3 class="empty-title">没有找到符合条件的书</h3>' +
      '<p class="empty-text">换个关键词，或者放宽类型与书架筛选试试。也可以直接写一本新书。</p>' +
      '<div class="empty-actions"><button type="button" class="btn btn-ghost" data-empty-action="clear">清除全部筛选</button>' +
      '<button type="button" class="btn btn-primary" data-empty-action="new">＋ 新书入馆</button></div></div>';
  }

  function emptyStateForCurrent() {
    if (!state.books.length && !(state.meta.stats && state.meta.stats.total)) return emptyStateHTML('empty');
    if (state.favOnly && !state.typeFilter.match(/^(prompt|skill)$/) && !state.q.trim() && state.shelfFilter === 'all') return emptyStateHTML('favorite');
    return emptyStateHTML('nomatch');
  }

  function renderSkeleton() {
    if (state.view === 'shelf') els.shelfView.innerHTML = LOADER_HTML;
    else if (state.view === 'catalog') els.catalogView.innerHTML = '';
  }

  function renderLoadError(message) {
    var html = '<div class="empty-state"><h3 class="empty-title">没能连上图书馆服务</h3>' +
      '<p class="empty-text">' + esc(message || '请确认本机服务正在运行，然后重试。') + '</p>' +
      '<div class="empty-actions"><button type="button" class="btn btn-primary" data-empty-action="retry">重新加载</button></div></div>';
    if (state.view === 'settings') els.settingsView.innerHTML = html;
    else if (state.view === 'shelf') els.shelfView.innerHTML = html;
    else els.catalogView.innerHTML = html;
  }

  function bindSpines() {
    if (!window.matchMedia || !window.matchMedia('(hover: hover) and (pointer: fine)').matches) return;
    $$('.spine[data-id]', els.shelfView).forEach(function (el) {
      el.addEventListener('mouseenter', function () { schedulePop(el); });
      el.addEventListener('mouseleave', hidePopSoon);
      el.addEventListener('focus', function () { schedulePop(el); });
      el.addEventListener('blur', hidePopSoon);
    });
  }

  function renderShelfView() {
    if (!state.books.length) {
      els.shelfView.innerHTML = emptyStateForCurrent();
      return;
    }
    var groups = [];
    var map = {};
    state.books.forEach(function (book) {
      if (!map[book.shelf]) { map[book.shelf] = []; groups.push({ name: book.shelf, books: map[book.shelf] }); }
      map[book.shelf].push(book);
    });
    var shelfOrder = (state.meta.shelves || []).map(function (s) { return s.name; });

    var html = groups.map(function (group) {
      var idx = shelfOrder.indexOf(group.name);
      if (idx < 0) idx = 0;
      var letter = idx < 26 ? String.fromCharCode(65 + idx) : 'A' + (Math.floor(idx / 26) + 1);
      var sm = (state.meta.shelves || []).filter(function (s) { return s.name === group.name; })[0];
      var total = sm ? sm.count : group.books.length;
      var promptCount = sm ? sm.prompt_count : group.books.filter(function (b) { return b.type === 'prompt'; }).length;
      var skillCount = sm ? sm.skill_count : group.books.filter(function (b) { return b.type === 'skill'; }).length;

      var tiers = [];
      for (var i = 0; i < group.books.length; i += BOOKS_PER_TIER) {
        var chunk = group.books.slice(i, i + BOOKS_PER_TIER);
        var isLast = i + BOOKS_PER_TIER >= group.books.length;
        tiers.push(
          '<div class="shelf-tier" aria-label="' + esc(group.name) + ' 第 ' + (tiers.length + 1) + ' 层">' +
          chunk.map(spineHTML).join('') +
          (isLast ? ghostSpineHTML(group.name) : '') +
          '</div><div class="shelf-board" aria-hidden="true"></div>'
        );
      }

      return '<section class="shelf-unit" aria-label="书架：' + esc(group.name) + '">' +
        '<div class="shelf-head">' +
        '<span class="shelf-letter" aria-hidden="true">' + letter + '</span>' +
        '<h2 class="shelf-name">' + esc(group.name) + '</h2>' +
        '<div class="shelf-meta" title="本架共 ' + total + ' 本，当前显示 ' + group.books.length + ' 本">' +
        '<span><strong>' + group.books.length + '</strong> / ' + total + ' 册</span>' +
        '<span class="sep sep-types" aria-hidden="true"></span>' +
        '<span class="shelf-type-counts">提示词 ' + promptCount + ' · 技能 ' + skillCount + '</span>' +
        '</div></div>' +
        tiers.join('') +
        '</section>';
    }).join('');

    els.shelfView.innerHTML = html;
    bindSpines();
  }

  function renderCatalogView() {
    if (!state.books.length) {
      els.catalogView.innerHTML = emptyStateForCurrent();
      return;
    }
    var rows = state.books.map(function (b) {
      var tm = typeMeta(b.type);
      var zhFlag = '';
      if (b.zh_status === 'done') zhFlag = '<span class="zh-flag" title="已有中文版">中文版</span>';
      else if (b.zh_status === 'pending' || b.zh_status === 'translating') zhFlag = '<span class="zh-flag is-pending" title="中文版生成中">翻译中…</span>';
      return '<div class="catalog-row" tabindex="0" data-id="' + b.id + '" style="--row-color:' + tm.color + ';"' +
        ' aria-label="《' + esc(b.title) + '》，' + tm.label + '，书架：' + esc(b.shelf) + '，点击取阅">' +
        '<span class="cat-no">' + esc(b.catalog_no) + '</span>' +
        '<div class="cat-main"><div class="cat-title">' + esc(b.title) + '</div>' +
        '<div class="cat-type-inline"><span class="type-tag is-' + b.type + '">' + tm.label + '</span>' + zhFlag + '</div>' +
        '<div class="cat-summary">' + esc(b.summary || '暂无简介') + '</div></div>' +
        '<span class="cat-type-cell"><span class="cell-tags"><span class="type-tag is-' + b.type + '">' + tm.label + '</span>' + zhFlag + '</span></span>' +
        '<span class="cat-shelf" title="' + esc(b.shelf) + '">' + esc(b.shelf) + '</span>' +
        '<span class="cat-date" title="' + esc(fmtFullDate(b.updated_at)) + '">' + fmtDate(b.updated_at) + '</span>' +
        '<div class="row-actions">' +
        '<button type="button" class="fav-btn js-fav' + (b.favorite ? ' is-fav' : '') + '" data-id="' + b.id + '"' +
        ' aria-pressed="' + String(!!b.favorite) + '" aria-label="' + (b.favorite ? '取消收藏' : '收入收藏') + '：' + esc(b.title) + '"' +
        ' title="' + (b.favorite ? '取消收藏' : '收入收藏') + '">' +
        '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M12 3.6l2.6 5.3 5.8.9-4.2 4.1 1 5.8L12 17l-5.2 2.7 1-5.8-4.2-4.1 5.8-.9L12 3.6z"/></svg></button>' +
        '<button type="button" class="act-btn js-edit" data-id="' + b.id + '" aria-label="编辑：' + esc(b.title) + '" title="编辑这本书">' +
        '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 20h4L19 9l-4-4L4 16v4zM14 6l4 4"/></svg></button>' +
        '<button type="button" class="act-btn is-danger js-del" data-id="' + b.id + '" aria-label="删除：' + esc(b.title) + '" title="删除这本书">' +
        '<svg class="icon" viewBox="0 0 24 24" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 13h10l1-13M10 11v6M14 11v6"/></svg></button>' +
        '</div></div>';
    }).join('');

    var latest = state.books.reduce(function (max, b) { return (!max || b.updated_at > max) ? b.updated_at : max; }, '');
    els.catalogView.innerHTML =
      '<div class="catalog-card">' +
      '<div class="catalog-header" aria-hidden="true"><span>目录号</span><span>书名<span class="h-summary"> / 简介</span></span><span class="h-type">类型</span>' +
      '<span class="h-shelf">书架</span><span class="h-date">最近整理</span><span>操作</span></div>' +
      rows +
      '</div>' +
      '<div class="catalog-foot"><span>当前共 ' + state.books.length + ' 本' + (hasActiveFilters() ? '（已按条件筛选）' : '') + '</span>' +
      '<span>最近整理 ' + fmtDate(latest) + '</span></div>';
  }

  // -------------------------------------------------------------------------
  // 收藏、弹窗基础
  // -------------------------------------------------------------------------

  function isAnyModalOpen() {
    return !els.bookModal.hidden || !els.importModal.hidden || !els.confirmModal.hidden;
  }
  function syncBodyLock() {
    document.body.classList.toggle('has-overlay', !!state.readerOpen || isAnyModalOpen());
  }

  function openModalLayer(layer, focusEl) {
    state.modalReturnFocus = document.activeElement && document.activeElement.focus ? document.activeElement : null;
    layer.hidden = false;
    syncBodyLock();
    window.requestAnimationFrame(function () {
      if (!layer.hidden && focusEl && focusEl.focus) {
        try { focusEl.focus({ preventScroll: true }); } catch (e) { focusEl.focus(); }
      }
    });
  }
  function closeModalLayer(layer) {
    if (!layer || layer.hidden) return;
    layer.hidden = true;
    syncBodyLock();
    var back = state.modalReturnFocus;
    state.modalReturnFocus = null;
    if (back && document.contains(back) && !isAnyModalOpen()) {
      window.requestAnimationFrame(function () {
        try { back.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
      });
    }
  }

  function askConfirm(opts) {
    return new Promise(function (resolve) {
      state.confirmResolver = resolve;
      els.confirmTitle.textContent = opts.title || '确认操作';
      els.confirmText.textContent = opts.text || '';
      els.confirmOk.textContent = opts.okText || '确认';
      els.confirmCancel.textContent = opts.cancelText || '取消';
      openModalLayer(els.confirmModal, els.confirmCancel);
    });
  }
  function settleConfirm(value) {
    if (!state.confirmResolver) return;
    var resolve = state.confirmResolver;
    state.confirmResolver = null;
    closeModalLayer(els.confirmModal);
    resolve(value);
  }

  function toggleFavorite(id) {
    var book = state.currentBook && state.currentBook.id === id ? state.currentBook : state.books.filter(function (b) { return b.id === id; })[0];
    if (!book) return Promise.resolve();
    var next = !book.favorite;
    return api('/api/books/' + id + '/favorite', { method: 'PATCH', body: { favorite: next } }).then(function () {
      book.favorite = next;
      if (state.currentBook && state.currentBook.id === id) {
        state.currentBook.favorite = next;
        updateReaderFav();
      }
      toast(next ? '已收藏《' + book.title + '》' : '已取消收藏《' + book.title + '》');
      return refreshAll({ silent: true });
    }).catch(function (err) {
      toast(err.message, 'error');
    });
  }

  // -------------------------------------------------------------------------
  // 阅览室
  // -------------------------------------------------------------------------

  function nearestReadingIndex() {
    var best = 0;
    var bestDiff = Infinity;
    READING_SIZES.forEach(function (size, i) {
      var diff = Math.abs(size - state.font.size);
      if (diff < bestDiff) { bestDiff = diff; best = i; }
    });
    return best;
  }
  function loadPrefs() {
    var v = storeGet('folio.view');
    state.view = v === 'catalog' ? 'catalog' : (v === 'settings' ? 'settings' : 'shelf');
    state.lastListView = v === 'catalog' ? 'catalog' : 'shelf';
    var s = storeGet('folio.sort');
    state.sort = SORTS.indexOf(s) !== -1 ? s : 'default';

    var size = parseFloat(storeGet('folio.fontSize'));
    state.font.size = isFinite(size) && size >= 15.5 && size <= 23 ? size : DEFAULT_READING_SIZE;
    var fam = storeGet('folio.fontFamily');
    state.font.family = fam === 'sans' ? 'sans' : 'serif';
  }
  function applyFontPrefs() {
    if (!els.reader) return;
    els.reader.style.setProperty('--reading-size', state.font.size + 'px');
    els.readerScroll.classList.toggle('font-sans', state.font.family === 'sans');
    els.fontSizeLabel.textContent = state.font.size === Math.round(state.font.size) ? String(state.font.size) : state.font.size.toFixed(1);
    $$('#fontFamilySeg button').forEach(function (b) {
      b.classList.toggle('is-active', b.getAttribute('data-font') === state.font.family);
    });
  }
  function setFontSize(delta) {
    var idx = nearestReadingIndex() + delta;
    idx = Math.max(0, Math.min(READING_SIZES.length - 1, idx));
    state.font.size = READING_SIZES[idx];
    storeSet('folio.fontSize', String(state.font.size));
    applyFontPrefs();
    window.requestAnimationFrame(updateReaderProgress);
  }
  function setFontFamily(family) {
    state.font.family = family === 'sans' ? 'sans' : 'serif';
    storeSet('folio.fontFamily', state.font.family);
    applyFontPrefs();
  }
  function closeAaPanel() {
    if (!els.aaPanel) return;
    els.aaPanel.hidden = true;
    els.aaBtn.setAttribute('aria-expanded', 'false');
  }
  function toggleAaPanel() {
    var willOpen = els.aaPanel.hidden;
    els.aaPanel.hidden = !willOpen;
    els.aaBtn.setAttribute('aria-expanded', String(willOpen));
  }

  function openReader(id, fromView) {
    if (state.opening || state.readerOpen) return;
    hidePop();
    state.opening = true;
    api('/api/books/' + id).then(function (book) {
      state.opening = false;
      state.currentBook = book;
      state.readerOpen = true;
      state.readerFrom = fromView || state.view;
      state.readerLangUserSet = false;
      state.readerLang = hasZh(book) ? 'zh' : 'source';
      state.modalReturnFocus = document.activeElement && document.activeElement.focus ? document.activeElement : null;
      els.reader.hidden = false;
      els.reader.setAttribute('aria-hidden', 'false');
      applyFontPrefs();
      renderReader(book, { restore: true });
      startTranslationPollIfNeeded(book);
      syncBodyLock();
      try { els.readerScroll.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
    }).catch(function (err) {
      state.opening = false;
      toast(err.message, 'error');
      refreshAll({ silent: true });
    });
  }

  function closeReader() {
    if (!state.readerOpen) return;
    stopTranslationPoll();
    state.readerOpen = false;
    els.reader.hidden = true;
    els.reader.setAttribute('aria-hidden', 'true');
    state.currentBook = null;
    state.readerLang = 'source';
    state.readerLangUserSet = false;
    closeAaPanel();
    document.title = BASE_TITLE;
    syncBodyLock();
    var back = state.modalReturnFocus;
    state.modalReturnFocus = null;
    if (back && document.contains(back)) {
      try { back.focus({ preventScroll: true }); } catch (e) { /* 忽略 */ }
    }
    refreshAll({ silent: true });
  }

  function updateReaderFav() {
    var fav = !!(state.currentBook && state.currentBook.favorite);
    els.readerFav.setAttribute('aria-pressed', String(fav));
    els.readerFavText.textContent = fav ? '已收藏' : '收藏';
    els.readerFav.title = fav ? '取消收藏' : '收入收藏';
  }

  function hasZh(book) {
    return !!(book && book.zh_status === 'done' && book.zh_content);
  }
  function readerDisplayContent(book, lang) {
    return (lang === 'zh' && hasZh(book)) ? book.zh_content : ((book && book.content) || '');
  }
  function charCount(text) {
    return String(text || '').replace(/\s+/g, '').length;
  }
  function readerProgressRatio() {
    var sc = els.readerScroll;
    var max = sc.scrollHeight - sc.clientHeight;
    return max > 0 ? Math.min(1, Math.max(0, sc.scrollTop / max)) : 0;
  }
  function stopTranslationPoll() {
    if (state.translatePollTimer) {
      window.clearTimeout(state.translatePollTimer);
      state.translatePollTimer = null;
    }
  }

  function renderReader(book, opts) {
    opts = opts || {};
    if (state.readerLang === 'zh' && !hasZh(book)) state.readerLang = 'source';
    var tm = typeMeta(book.type);
    els.readerCrumb.textContent = book.catalog_no + ' · ' + book.shelf;
    els.plateType.className = 'plate-type is-' + book.type;
    els.plateType.innerHTML = '<span>' + tm.kind + '</span><span class="en">' + tm.en + '</span>';
    els.plateTitle.textContent = book.title;
    els.plateSummary.textContent = book.summary || '这本书还没有写简介。';
    els.plateSummary.classList.toggle('is-empty', !book.summary);
    els.plateTags.innerHTML = (book.tags || []).map(function (t) { return '<span class="plate-tag">' + esc(t) + '</span>'; }).join('');

    var metaPairs = [
      ['书架', esc(book.shelf), true],
      ['馆藏号', esc(book.catalog_no), false],
      ['入馆', esc(fmtDate(book.created_at)), false],
      ['最近取阅', esc(book.opened_at ? fmtDate(book.opened_at) : '刚刚'), false],
      ['篇幅', '约 ' + fmtNumber(book.word_count) + ' 字', false],
      ['来源', book.source === 'file' ? '导入副本' : '馆藏原稿', true]
    ];
    els.plateMeta.innerHTML = metaPairs.map(function (pair) {
      return '<dt>' + pair[0] + '</dt><dd class="' + (pair[2] ? 'is-text' : '') + '">' + pair[1] + '</dd>';
    }).join('');

    if (book.source === 'file' && book.source_path) {
      els.plateSource.hidden = false;
      els.plateSource.innerHTML = '<strong>来源文件</strong>　' + esc(String(book.source_path).replace(/^(file:\/\/|upload:\/\/)/, ''));
      els.plateSource.title = book.source_path;
    } else {
      els.plateSource.hidden = true;
      els.plateSource.textContent = '';
    }

    updateLangUI(book);
    updateReaderFav();
    document.title = book.title + ' · Prompt 图书馆';
    renderReaderBody(book, opts);
  }

  function updateLangUI(book, extraError) {
    if (!book) return;
    var status = book.zh_status || 'none';
    var needs = !!book.translatable || status !== 'none';
    if (!needs) {
      els.langBox.hidden = true;
      return;
    }
    els.langBox.hidden = false;
    var zhBtn = els.langSwitch.querySelector('[data-reader-lang="zh"]');
    var srcBtn = els.langSwitch.querySelector('[data-reader-lang="source"]');
    var canZh = hasZh(book);
    var activeLang = state.readerLang === 'zh' && canZh ? 'zh' : 'source';
    srcBtn.classList.toggle('is-active', activeLang === 'source');
    zhBtn.classList.toggle('is-active', activeLang === 'zh');
    srcBtn.setAttribute('aria-pressed', String(activeLang === 'source'));
    zhBtn.setAttribute('aria-pressed', String(activeLang === 'zh'));
    zhBtn.disabled = !canZh;
    zhBtn.textContent = (status === 'pending' || status === 'translating') ? '中文版 · 生成中' : (status === 'failed' ? '中文版 · 失败' : '中文版');
    els.langStatus.className = 'lang-status';
    if (canZh) {
      els.langStatus.innerHTML = '<span>自动翻译 · ' + esc(book.zh_model || 'DeepSeek') + ' · 以原文为准</span>' +
        '<button type="button" class="link-btn js-retranslate">重新翻译</button>';
    } else if (status === 'pending' || status === 'translating') {
      els.langStatus.classList.add('is-loading');
      els.langStatus.innerHTML = '<span class="lang-dot" aria-hidden="true"></span><span>' +
        (state.readerLangUserSet ? '正在生成中文版…' : '正在生成中文版，完成后自动切换…') + '</span>';
    } else if (status === 'failed') {
      els.langStatus.classList.add('is-error');
      els.langStatus.innerHTML = '<span>翻译失败：' + esc(book.zh_error || extraError || '未知错误') + '</span>' +
        '<button type="button" class="link-btn js-retranslate">重试</button>';
    } else {
      els.langStatus.innerHTML = '<span>尚未生成中文版</span>' +
        '<button type="button" class="link-btn js-retranslate">生成中文版</button>';
    }
  }

  function renderReaderBody(book, opts) {
    opts = opts || {};
    var lang = state.readerLang === 'zh' && hasZh(book) ? 'zh' : 'source';
    var displayContent = readerDisplayContent(book, lang);
    var rendered = MD.renderMarkdown(displayContent, { skipFirstH1: true });
    els.readerContent.innerHTML = rendered.html || '<p class="editor-empty">这本书还没有正文。</p>';

    if (lang === 'zh') {
      els.translationBanner.hidden = false;
      els.translationBanner.className = 'translation-banner is-zh';
      els.translationBanner.innerHTML = '<strong>中文版</strong> · 由 ' + esc(book.zh_model || 'DeepSeek') +
        ' 自动翻译；代码、命令与标签保持原样，如有出入以英文原文为准。';
    } else if (book.zh_status === 'pending' || book.zh_status === 'translating') {
      els.translationBanner.hidden = false;
      els.translationBanner.className = 'translation-banner is-loading';
      els.translationBanner.innerHTML = '<strong>中文版</strong> · 正在自动翻译，完成后会出现在左侧的「中文版」里。';
    } else {
      els.translationBanner.hidden = true;
      els.translationBanner.innerHTML = '';
    }

    var heads = rendered.headings || [];
    if (heads.length) {
      els.plateToc.hidden = false;
      els.plateToc.innerHTML = '<div class="toc-title">目次</div>' + heads.map(function (h) {
        return '<button type="button" class="toc-link' + (h.level === 3 ? ' is-sub' : '') + '" data-target="' + h.id + '">' + esc(h.text) + '</button>';
      }).join('');
    } else {
      els.plateToc.hidden = true;
      els.plateToc.innerHTML = '';
    }

    var words = lang === 'zh' ? charCount(displayContent) : book.word_count;
    els.readerEnd.innerHTML = '<div class="end-mark">— 终 —</div><p>Prompt 图书馆 · 馆藏号 ' + esc(book.catalog_no) +
      ' · 约 ' + fmtNumber(words) + ' 字' + (lang === 'zh' ? ' · 中文版（自动翻译）' : '') + '</p>';

    var prevTop = els.readerScroll.scrollTop;
    if (opts.restore) {
      window.requestAnimationFrame(function () {
        if (!state.readerOpen || !state.currentBook || state.currentBook.id !== book.id) return;
        var saved = parseFloat(storeGet('folio.progress.' + book.id) || '0');
        if (!isFinite(saved)) saved = 0;
        var max = els.readerScroll.scrollHeight - els.readerScroll.clientHeight;
        els.readerScroll.scrollTop = max > 0 ? Math.max(0, Math.min(max, saved * max)) : 0;
        updateReaderProgress();
        updateTocActive();
      });
    } else if (opts.switchLang) {
      window.requestAnimationFrame(function () {
        if (!state.readerOpen || !state.currentBook || state.currentBook.id !== book.id) return;
        var max = els.readerScroll.scrollHeight - els.readerScroll.clientHeight;
        els.readerScroll.scrollTop = max > 0 ? Math.max(0, Math.min(max, (opts.ratio || 0) * max)) : 0;
        updateReaderProgress();
        updateTocActive();
      });
    } else {
      els.readerScroll.scrollTop = prevTop;
      updateReaderProgress();
      updateTocActive();
    }
  }

  function setReaderLanguage(lang, opts) {
    opts = opts || {};
    var book = state.currentBook;
    if (!book) return;
    if (lang === 'zh' && !hasZh(book)) lang = 'source';
    if (opts.userSet) state.readerLangUserSet = true;
    if (state.readerLang === lang && !opts.force) {
      updateLangUI(book);
      return;
    }
    var ratio = readerProgressRatio();
    state.readerLang = lang;
    updateLangUI(book);
    renderReaderBody(book, { switchLang: true, ratio: ratio });
  }

  function startTranslationPollIfNeeded(book) {
    stopTranslationPoll();
    if (!book || !state.readerOpen || !state.currentBook || state.currentBook.id !== book.id) return;
    if (book.zh_status === 'pending' || book.zh_status === 'translating') {
      var bookId = book.id;
      state.translatePollTimer = window.setTimeout(function () { pollTranslation(bookId); }, 1100);
    }
  }

  function finishTranslation(book) {
    stopTranslationPoll();
    if (!state.readerOpen || !state.currentBook || state.currentBook.id !== book.id) return;
    state.currentBook = book;
    if (book.zh_status === 'failed') {
      updateLangUI(book);
      toast('中文版生成失败：' + (book.zh_error || '未知错误'), 'error');
      refreshAll({ silent: true });
      return;
    }
    var shouldSwitch = hasZh(book) && !state.readerLangUserSet;
    updateLangUI(book);
    if (shouldSwitch) {
      var ratio = readerProgressRatio();
      state.readerLang = 'zh';
      updateLangUI(book);
      renderReaderBody(book, { switchLang: true, ratio: ratio });
      toast('中文版已生成');
    } else {
      toast(hasZh(book) ? '中文版已生成，可在左侧切换查看' : '中文版状态已更新');
    }
    refreshAll({ silent: true });
  }

  function pollTranslation(bookId) {
    if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) {
      stopTranslationPoll();
      return;
    }
    api('/api/books/' + bookId + '/peek').then(function (book) {
      if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) return;
      state.currentBook = book;
      updateLangUI(book);
      if (book.zh_status === 'done' || book.zh_status === 'failed') {
        finishTranslation(book);
        return;
      }
      if (book.zh_status === 'none') {
        updateLangUI(book);
        stopTranslationPoll();
        return;
      }
      state.translatePollTimer = window.setTimeout(function () { pollTranslation(bookId); }, 1400);
    }).catch(function (err) {
      if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) return;
      updateLangUI(state.currentBook, err.message);
      state.translatePollTimer = window.setTimeout(function () { pollTranslation(bookId); }, 3000);
    });
  }

  function requestTranslation(bookId) {
    if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) return;
    var book = state.currentBook;
    if (book.zh_status === 'pending' || book.zh_status === 'translating') return;
    stopTranslationPoll();
    var ratio = readerProgressRatio();
    book.zh_status = 'pending';
    book.zh_error = '';
    book.zh_content = '';
    book.zh_model = '';
    if (state.readerLang === 'zh') state.readerLang = 'source';
    updateLangUI(book);
    renderReaderBody(book, { switchLang: true, ratio: ratio });
    api('/api/books/' + bookId + '/translate', { method: 'POST' }).then(function (updated) {
      if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) return;
      var cur = state.currentBook;
      cur.zh_status = updated.zh_status || 'pending';
      cur.zh_content = updated.zh_content || '';
      cur.zh_error = updated.zh_error || '';
      cur.zh_model = updated.zh_model || '';
      cur.zh_updated_at = updated.zh_updated_at || null;
      cur.translatable = !!updated.translatable;
      if (cur.zh_status === 'done' || cur.zh_status === 'failed') {
        finishTranslation(cur);
      } else {
        updateLangUI(cur);
        startTranslationPollIfNeeded(cur);
      }
    }).catch(function (err) {
      if (!state.readerOpen || !state.currentBook || state.currentBook.id !== bookId) return;
      state.currentBook.zh_status = 'failed';
      state.currentBook.zh_error = err.message || '翻译请求失败';
      updateLangUI(state.currentBook);
      toast(err.message || '翻译请求失败', 'error');
      refreshAll({ silent: true });
    });
  }

  function updateReaderProgress() {
    if (!state.readerOpen || !state.currentBook) return;
    var sc = els.readerScroll;
    var max = sc.scrollHeight - sc.clientHeight;
    var p = max <= 0 ? 1 : Math.min(1, Math.max(0, sc.scrollTop / max));
    els.readerProgressBar.style.width = (p * 100).toFixed(1) + '%';
    els.readerPercent.textContent = Math.round(p * 100) + '%';
    storeSet('folio.progress.' + state.currentBook.id, p.toFixed(4));
  }

  function updateTocActive() {
    if (!state.readerOpen) return;
    var links = $$('.toc-link', els.plateToc);
    if (!links.length || els.plateToc.hidden) return;
    var scTop = els.readerScroll.getBoundingClientRect().top;
    var activeId = null;
    for (var i = 0; i < links.length; i++) {
      var target = document.getElementById(links[i].getAttribute('data-target'));
      if (!target) continue;
      var rel = target.getBoundingClientRect().top - scTop;
      if (rel <= 112) activeId = links[i].getAttribute('data-target'); else break;
    }
    var sc = els.readerScroll;
    if (sc.scrollTop + sc.clientHeight >= sc.scrollHeight - 4) {
      activeId = links[links.length - 1].getAttribute('data-target');
    }
    links.forEach(function (link) {
      link.classList.toggle('is-active', link.getAttribute('data-target') === activeId);
    });
  }

  function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) {
      return navigator.clipboard.writeText(text).then(function () { return true; }).catch(function () { return legacyCopy(text); });
    }
    return Promise.resolve(legacyCopy(text));
  }
  function legacyCopy(text) {
    var ta = document.createElement('textarea');
    ta.value = text;
    ta.setAttribute('readonly', '');
    ta.style.position = 'fixed';
    ta.style.top = '-2000px';
    ta.style.left = '0';
    document.body.appendChild(ta);
    ta.select();
    var ok = false;
    try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
    document.body.removeChild(ta);
    return ok;
  }

  function buildExportMarkdown(book, lang) {
    lang = (lang === 'zh' && hasZh(book)) ? 'zh' : 'source';
    var lines = [
      '---',
      'title: ' + JSON.stringify(book.title),
      'type: ' + book.type,
      'shelf: ' + JSON.stringify(book.shelf),
      'summary: ' + JSON.stringify(book.summary || ''),
      'tags: ' + JSON.stringify(book.tags || []),
      'catalog_no: ' + book.catalog_no,
      'favorite: ' + (book.favorite ? 'true' : 'false')
    ];
    if (lang === 'zh') {
      lines.push('language: "zh-CN"');
      lines.push('translated_from: "en"');
      lines.push('translation_model: ' + JSON.stringify(book.zh_model || 'DeepSeek'));
    }
    lines.push('exported_at: ' + JSON.stringify(new Date().toISOString()), '---', '');
    var source = lang === 'zh' ? book.zh_content : book.content;
    var body = String(source || '').replace(/\r\n?/g, '\n').replace(/^\n+/, '');
    if (!/^#\s+\S/.test(body)) body = '# ' + book.title + '\n\n' + body;
    return lines.join('\n') + '\n' + body.replace(/\s+$/, '') + '\n';
  }

  function downloadMarkdown(book, lang) {
    try {
      var actualLang = (lang === 'zh' && hasZh(book)) ? 'zh' : 'source';
      var blob = new Blob([buildExportMarkdown(book, actualLang)], { type: 'text/markdown;charset=utf-8' });
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url;
      a.download = book.catalog_no + '-' + sanitizeFilename(book.title) + (actualLang === 'zh' ? '-zh' : '') + '.md';
      document.body.appendChild(a);
      a.click();
      a.remove();
      window.setTimeout(function () { URL.revokeObjectURL(url); }, 1500);
      toast(actualLang === 'zh' ? '已导出中文版 Markdown 文件' : '已导出 Markdown 文件');
    } catch (e) {
      toast('导出失败，请重试。', 'error');
    }
  }

  function deleteBookFlow(book, fromReader) {
    if (!book) return;
    var text = book.source === 'file'
      ? '《' + book.title + '》会从馆藏与 vault/ 中删除，源文件不会被删除。中文版译文也会一并删除。此操作不能撤销。'
      : '《' + book.title + '》会从馆藏中删除，vault/ 中的副本会移入 .trash/；中文版译文也会一并删除。此操作不能撤销。';
    askConfirm({ title: '删除这本书？', text: text, okText: '删除' }).then(function (ok) {
      if (!ok) return;
      return api('/api/books/' + book.id, { method: 'DELETE' }).then(function () {
        if (fromReader) closeReader(); else refreshAll({ silent: true });
        toast('《' + book.title + '》已删除');
      }).catch(function (err) {
        toast(err.message, 'error');
      });
    });
  }

  function deleteCurrentBook() {
    deleteBookFlow(state.currentBook, true);
  }

  function openEditById(id) {
    api('/api/books/' + id + '/edit').then(function (book) {
      if (state.readerOpen && state.currentBook && state.currentBook.id === id) {
        openBookModal({ book: state.currentBook, fromReader: true });
      } else {
        openBookModal({ book: book });
      }
    }).catch(function (err) {
      toast(err.message, 'error');
      refreshAll({ silent: true });
    });
  }

  // -------------------------------------------------------------------------
  // 新书 / 修订弹窗
  // -------------------------------------------------------------------------

  function setEditorTab(tab) {
    state.editorTab = tab === 'preview' ? 'preview' : 'write';
    $$('#bookForm [data-editor-tab]').forEach(function (b) {
      var on = b.getAttribute('data-editor-tab') === state.editorTab;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', String(on));
    });
    var preview = state.editorTab === 'preview';
    els.bookContent.hidden = preview;
    els.bookPreview.hidden = !preview;
    if (preview) {
      var text = els.bookContent.value;
      if (!text.trim()) {
        els.bookPreviewInner.innerHTML = '<p class="editor-empty">还没有正文。切回「编辑」写点什么吧。</p>';
      } else {
        var res = MD.renderMarkdown(text, { skipFirstH1: true });
        els.bookPreviewInner.innerHTML = res.html || '<p class="editor-empty">预览为空。</p>';
      }
    }
  }

  function openBookModal(opts) {
    opts = opts || {};
    var book = opts.book || null;
    state.editingId = book ? book.id : null;
    state.editingFromReader = !!(book && opts.fromReader);
    els.bookModalTitle.textContent = book ? '修订藏书' : '新书入馆';
    els.bookModalSub.textContent = book
      ? '正在修订 ' + book.catalog_no + (book.source === 'file' ? ' · 导入副本，改动保存在馆藏里，不会写回源文件。' : ' · 改动会同步到 vault/ 中的 Markdown。') + ' 正文改动后，英文书的中文版会自动重新翻译。'
      : '写下一条值得反复使用的指令，或一份可以复用的流程。英文正文保存后会自动生成中文版。';

    var type = book ? book.type : 'prompt';
    $$('input[name="bookType"]', els.bookForm).forEach(function (r) { r.checked = r.value === type; });
    els.bookTitle.value = book ? book.title : '';
    els.bookShelf.value = book ? book.shelf : (opts.shelf || (state.shelfFilter !== 'all' ? state.shelfFilter : ''));
    els.bookTags.value = book ? (book.tags || []).join(', ') : '';
    els.bookSummary.value = book ? (book.summary || '') : '';
    els.bookContent.value = book ? (book.content || '') : '';
    els.bookFormError.hidden = true;
    els.bookFormError.textContent = '';
    els.bookSaveBtn.disabled = false;
    els.bookSaveBtn.textContent = book ? '保存修订' : '入馆';
    setEditorTab('write');
    openModalLayer(els.bookModal, els.bookTitle);
  }

  function submitBookForm() {
    var title = els.bookTitle.value.trim();
    var shelf = els.bookShelf.value.trim();
    var summary = els.bookSummary.value.trim();
    var tags = els.bookTags.value;
    var content = els.bookContent.value;
    var type = (els.bookForm.querySelector('input[name="bookType"]:checked') || {}).value || 'prompt';

    function showError(msg) {
      els.bookFormError.textContent = msg;
      els.bookFormError.hidden = false;
      try { els.bookFormError.scrollIntoView({ block: 'nearest' }); } catch (e) { /* 忽略 */ }
    }

    if (!title) {
      showError('请先给这本书起个书名。');
      if (state.editorTab === 'preview') setEditorTab('write');
      els.bookTitle.focus();
      return;
    }
    if (!content.trim()) {
      showError('正文不能为空，至少写一句可复用的指令或步骤。');
      if (state.editorTab === 'preview') setEditorTab('write');
      els.bookContent.focus();
      return;
    }
    els.bookFormError.hidden = true;

    var wasEditing = !!state.editingId;
    var savedId = state.editingId;
    var oldLabel = els.bookSaveBtn.textContent;
    els.bookSaveBtn.disabled = true;
    els.bookSaveBtn.textContent = wasEditing ? '保存中…' : '入馆中…';

    var payload = { title: title, type: type, shelf: shelf || '未分类', summary: summary, tags: tags, content: content };
    var request = wasEditing
      ? api('/api/books/' + savedId, { method: 'PUT', body: payload })
      : api('/api/books', { method: 'POST', body: payload });

    request.then(function (saved) {
      closeModalLayer(els.bookModal);
      state.editingId = null;
      if (state.currentBook && state.currentBook.id === saved.id) {
        stopTranslationPoll();
        state.currentBook = saved;
        state.readerLangUserSet = false;
        if (state.readerLang === 'zh' && !hasZh(saved)) state.readerLang = 'source';
        renderReader(saved, { restore: false });
        startTranslationPollIfNeeded(saved);
      }
      return refreshAll({ silent: true }).then(function () {
        toast(wasEditing ? '《' + saved.title + '》已修订' : '《' + saved.title + '》已入馆，馆藏号 ' + saved.catalog_no);
      });
    }).catch(function (err) {
      showError(err.message || '保存失败，请稍后重试。');
    }).then(function () {
      els.bookSaveBtn.disabled = false;
      els.bookSaveBtn.textContent = oldLabel;
    });
  }

  // -------------------------------------------------------------------------
  // 导入弹窗
  // -------------------------------------------------------------------------

  function setImportError(message) {
    if (!message) {
      els.importError.hidden = true;
      els.importError.textContent = '';
      return;
    }
    els.importError.textContent = message;
    els.importError.hidden = false;
    try { els.importError.scrollIntoView({ block: 'nearest' }); } catch (e) { /* 忽略 */ }
  }

  function setImportTab(tab) {
    state.importTab = tab === 'scan' ? 'scan' : 'upload';
    $$('.import-tab', els.importModal).forEach(function (b) {
      var on = b.getAttribute('data-itab') === state.importTab;
      b.classList.toggle('is-active', on);
      b.setAttribute('aria-selected', String(on));
    });
    els.importPaneUpload.hidden = state.importTab !== 'upload';
    els.importPaneScan.hidden = state.importTab !== 'scan';
    els.importFootNote.textContent = state.importTab === 'scan'
      ? '源目录只读，不会被修改；单次最多收录 500 个候选文件'
      : '同一文件重复导入不会重复上架；单文件不超过 600 KB';
    updateImportButton();
  }

  function updateImportButton() {
    var label;
    if (state.importBusy) {
      label = state.importTab === 'scan' ? '正在扫描…' : '正在整理…';
    } else if (state.importTab === 'scan') {
      label = '开始扫描';
    } else {
      label = state.importFiles.length ? '收入馆藏（' + state.importFiles.length + ' 本）' : '收入馆藏';
    }
    els.importSubmitBtn.textContent = label;
    els.importSubmitBtn.disabled = state.importBusy;
  }

  function openImportModal(tab) {
    state.importFiles = [];
    state.importBusy = false;
    els.importShelf.value = state.shelfFilter !== 'all' ? state.shelfFilter : '导入书架';
    els.scanPath.value = '';
    setImportError(null);
    renderPicked();
    setImportTab(tab || 'upload');
    openModalLayer(els.importModal, tab === 'scan' ? els.scanPath : els.pickFilesBtn);
  }

  function renderPicked() {
    var n = state.importFiles.length;
    els.pickedHead.hidden = n === 0;
    els.pickedList.hidden = n === 0;
    els.pickedTitle.textContent = '已选 ' + n + ' 个文件';
    els.pickedList.innerHTML = state.importFiles.map(function (f, idx) {
      return '<li><span class="picked-name" title="' + esc(f.path) + '">' + esc(f.path) + '</span>' +
        '<span class="picked-size">' + fmtBytes(f.size) + '</span>' +
        '<button type="button" class="picked-remove" data-remove="' + idx + '" aria-label="移除 ' + esc(f.name) + '">×</button></li>';
    }).join('');
    if (state.importTab === 'upload') updateImportButton();
  }

  // 上传整个文件夹时，与「扫描本机目录」采用同一套识别规则，跳过 README、参考资料等无关文档
  function isRecognizedInFolder(relPath) {
    var parts = String(relPath || '').toLowerCase().replace(/\\/g, '/').split('/');
    var name = parts.pop() || '';
    var dirs = parts;
    if (name === 'skill.md') return true;
    if (/\.(prompt\.md|prompt)$/.test(name)) return true;
    if (!/\.(md|markdown)$/.test(name)) return false;
    if (dirs.indexOf('prompts') !== -1 || dirs.indexOf('prompt') !== -1) return true;
    if (dirs.length && (dirs[dirs.length - 1] === 'skills' || dirs[dirs.length - 1] === 'skill')) return true;
    return false;
  }

  function addImportFiles(fileList, strictFolder) {
    if (state.importBusy || !fileList || !fileList.length) return;
    var rejected = [];
    var existing = {};
    state.importFiles.forEach(function (f) { existing[f.path + '|' + f.size + '|' + f.file.lastModified] = true; });

    Array.prototype.slice.call(fileList).forEach(function (file) {
      var path = String(file.webkitRelativePath || file.name || '未命名').replace(/\\/g, '/');
      if (strictFolder && !isRecognizedInFolder(path)) return;
      var lower = String(file.name || '').toLowerCase();
      var okExt = ALLOWED_EXT.some(function (ext) { return lower.slice(-ext.length) === ext; });
      if (!okExt) { rejected.push(path + '（不支持的文件类型）'); return; }
      if (file.size > MAX_FILE_BYTES) { rejected.push(path + '（' + fmtBytes(file.size) + '，超过 600 KB）'); return; }
      if (!file.size) { rejected.push(path + '（空文件）'); return; }
      var key = path + '|' + file.size + '|' + file.lastModified;
      if (existing[key]) return;
      if (state.importFiles.length >= MAX_FILES) { rejected.push(path + '（一次最多 ' + MAX_FILES + ' 个文件）'); return; }
      existing[key] = true;
      state.importFiles.push({ file: file, path: path, name: file.name, size: file.size });
    });

    renderPicked();
    if (rejected.length) {
      var lines = rejected.slice(0, 8).join('\n');
      if (rejected.length > 8) lines += '\n…另有 ' + (rejected.length - 8) + ' 个文件未加入';
      setImportError('以下文件未加入本次导入：\n' + lines);
    } else if (state.importFiles.length) {
      setImportError(null);
    }
  }

  function fileToBase64(file) {
    return file.arrayBuffer().then(function (buf) {
      var bytes = new Uint8Array(buf);
      var chunk = 0x8000;
      var binary = '';
      for (var i = 0; i < bytes.length; i += chunk) {
        binary += String.fromCharCode.apply(null, bytes.subarray(i, i + chunk));
      }
      return window.btoa(binary);
    });
  }

  function handleImportResult(res, mode) {
    var added = res.added || 0;
    var updated = res.updated || 0;
    var unchanged = res.unchanged || 0;
    var skipped = res.skipped || 0;
    if (added + updated === 0) {
      var lines = [];
      if (mode === 'scan' && !res.candidates) {
        lines.push('在目录「' + (res.path || '') + '」中没有找到可识别的 Prompt / Skill 文件。');
      } else {
        lines.push('没有新的文件需要入馆。');
      }
      if (unchanged) lines.push('内容未变化的同名文件 ' + unchanged + ' 个，没有重复上架。');
      if (skipped) lines.push('跳过 ' + skipped + ' 个文件。');
      if (res.skipped_files && res.skipped_files.length) {
        lines.push(res.skipped_files.slice(0, 6).join('\n'));
        if (res.skipped_files.length > 6) lines.push('…另有 ' + (res.skipped_files.length - 6) + ' 个文件被跳过');
      }
      setImportError(lines.join('\n'));
      return;
    }

    closeModalLayer(els.importModal);
    var parts = [];
    if (added) parts.push('新入馆 ' + added + ' 本');
    if (updated) parts.push('更新 ' + updated + ' 本');
    if (unchanged) parts.push('未变化 ' + unchanged + ' 本');
    if (skipped) parts.push('跳过 ' + skipped + ' 个文件');
    toast('已收入「' + res.shelf + '」：' + parts.join('，'));

    // 导入完成后直接切到目标书架，让新书马上出现在眼前
    state.shelfFilter = res.shelf;
    state.favOnly = false;
    state.typeFilter = 'all';
    state.q = '';
    els.searchInput.value = '';
    refreshAll({ silent: true });
  }

  function submitImport() {
    if (state.importBusy) return;
    setImportError(null);

    if (state.importTab === 'upload') {
      if (!state.importFiles.length) {
        setImportError('请先选择要导入的文件或文件夹。');
        return;
      }
      var shelf = els.importShelf.value.trim() || '导入书架';
      state.importBusy = true;
      updateImportButton();
      var chain = Promise.resolve();
      var files = [];
      state.importFiles.forEach(function (item) {
        chain = chain.then(function () {
          return fileToBase64(item.file).then(function (b64) {
            files.push({ path: item.path, name: item.name, content_b64: b64 });
          });
        });
      });
      chain.then(function () {
        return api('/api/import/files', { method: 'POST', body: { files: files, shelf: shelf } });
      }).then(function (res) {
        state.importBusy = false;
        updateImportButton();
        handleImportResult(res, 'upload');
      }).catch(function (err) {
        state.importBusy = false;
        updateImportButton();
        setImportError(err.message || '导入失败，请稍后重试。');
      });
      return;
    }

    var path = els.scanPath.value.trim();
    if (!path) {
      setImportError('请填写要扫描的本机目录路径，例如 C:/Users/你/.workbuddy/skills。');
      els.scanPath.focus();
      return;
    }
    var scanShelf = els.importShelf.value.trim() || '导入书架';
    state.importBusy = true;
    updateImportButton();
    api('/api/import/scan', { method: 'POST', body: { path: path, shelf: scanShelf } }).then(function (res) {
      state.importBusy = false;
      updateImportButton();
      handleImportResult(res, 'scan');
    }).catch(function (err) {
      state.importBusy = false;
      updateImportButton();
      setImportError(err.message || '扫描失败，请检查路径后重试。');
    });
  }

  // -------------------------------------------------------------------------
  // 空状态操作与筛选重置
  // -------------------------------------------------------------------------

  function resetFilters() {
    state.q = '';
    state.typeFilter = 'all';
    state.favOnly = false;
    state.shelfFilter = 'all';
    els.searchInput.value = '';
    refreshAll({ silent: true });
  }

  function handleEmptyAction(evt) {
    var act = evt.target.closest('[data-empty-action]');
    if (!act) return false;
    var action = act.getAttribute('data-empty-action');
    if (action === 'new') openBookModal({ shelf: state.shelfFilter !== 'all' ? state.shelfFilter : null });
    else if (action === 'import') openImportModal('upload');
    else if (action === 'clear') resetFilters();
    else if (action === 'retry') refreshAll({ silent: true });
    return true;
  }

  // -------------------------------------------------------------------------
  // LLM 接入
  // -------------------------------------------------------------------------

  var LLM_PRESETS = [
    { id: 'deepseek', name: 'DeepSeek', base_url: 'https://api.deepseek.com', model: 'deepseek-chat', hint: '官方接口，chat 模型' },
    { id: 'openai', name: 'OpenAI', base_url: 'https://api.openai.com/v1', model: 'gpt-4o-mini', hint: '需要可访问 OpenAI 的网络' },
    { id: 'kimi', name: 'Kimi', base_url: 'https://api.moonshot.cn/v1', model: 'moonshot-v1-8k', hint: '月之暗面开放平台' }
  ];
  var llmRefreshTimer = null;

  function trimSlash(url) {
    return String(url || '').trim().replace(/\/+$/, '').replace(/\/chat\/completions$/i, '').replace(/\/+$/, '');
  }

  function llmFormFromStatus(status) {
    status = status || {};
    return {
      base_url: status.saved_base_url || status.base_url || '',
      model: status.saved_model || status.model || '',
      api_key: ''
    };
  }

  function syncLlmForm(status, reset) {
    if (reset || !state.llmFormReady) {
      state.llmForm = llmFormFromStatus(status);
      state.llmFormReady = true;
      state.llmShowKey = false;
    }
  }

  function loadLlmSettings(opts) {
    opts = opts || {};
    state.llmLoading = true;
    return api('/api/settings/llm').then(function (status) {
      state.llmLoading = false;
      state.llm = status;
      state.llmError = '';
      syncLlmForm(status, !!opts.resetForm);
      if (state.view === 'settings') renderSettingsView();
      updateLlmSideStatus();
      var st = status.stats || {};
      if ((st.pending || 0) > 0) scheduleLlmRefresh();
    }).catch(function (err) {
      state.llmLoading = false;
      state.llmError = err.message || '读取 LLM 配置失败';
      if (state.view === 'settings') renderSettingsView();
    });
  }

  function scheduleLlmRefresh() {
    if (llmRefreshTimer) window.clearTimeout(llmRefreshTimer);
    llmRefreshTimer = window.setTimeout(function () {
      llmRefreshTimer = null;
      if (state.view !== 'settings') return;
      api('/api/settings/llm').then(function (status) {
        if (state.view !== 'settings') return;
        state.llm = status;
        updateLlmSideStatus();
        var focused = document.activeElement && els.settingsView.contains(document.activeElement);
        if (!focused) renderSettingsView();
        var st = status.stats || {};
        if ((st.pending || 0) > 0) scheduleLlmRefresh();
      }).catch(function () { /* 轮询失败不打扰用户，下次进入再刷新 */ });
    }, 2500);
  }

  function llmTestHTML() {
    var t = state.llmTest;
    if (!t) return '';
    if (t.ok) {
      return '<div class="llm-test is-ok"><strong>连接成功</strong><span>模型 ' + esc(t.model || '') +
        ' · 耗时 ' + fmtNumber(t.latency_ms || 0) + ' ms' +
        (t.reply ? ' · 返回「' + esc(t.reply) + '」' : '') + '</span></div>';
    }
    return '<div class="llm-test is-fail"><strong>连接失败</strong><span>' + esc(t.error || '未知错误') + '</span></div>';
  }

  function llmStatHTML(label, value, cls) {
    return '<div class="llm-stat' + (cls ? ' ' + cls : '') + '"><span class="llm-stat-num">' + fmtNumber(value || 0) +
      '</span><span class="llm-stat-label">' + label + '</span></div>';
  }

  function renderSettingsView() {
    if (!els.settingsView) return;
    var s = state.llm;
    if (!s) {
      if (state.llmError) {
        els.settingsView.innerHTML = '<div class="llm-card llm-load-error"><h2 class="llm-card-title">没能读取 LLM 配置</h2>' +
          '<p class="llm-error-text">' + esc(state.llmError) + '</p>' +
          '<div class="llm-form-actions"><button type="button" class="btn btn-primary js-llm-retry">重新读取</button></div></div>';
      } else {
        els.settingsView.innerHTML = '<div class="llm-card llm-loading"><span class="lang-dot" aria-hidden="true"></span>正在读取 LLM 接入配置…</div>';
      }
      return;
    }
    var form = state.llmForm;
    var stats = s.stats || {};
    var configured = !!s.configured;
    var sourceWord = s.source === 'custom' ? '自定义 API' : (s.source === 'env' ? '环境变量' : '未接入');
    var busy = !!state.llmBusy;

    var facts =
      '<div class="llm-fact"><dt>接口地址</dt><dd class="is-mono">' + (configured ? esc(s.base_url) : '尚未配置') + '</dd></div>' +
      '<div class="llm-fact"><dt>模型</dt><dd class="is-mono">' + (configured ? esc(s.model) : '—') + '</dd></div>' +
      '<div class="llm-fact"><dt>API Key</dt><dd class="is-mono">' + (configured ? esc(s.key_hint || '••••') : '未填写') + '</dd></div>' +
      '<div class="llm-fact"><dt>配置来源</dt><dd>' + (s.source === 'custom'
        ? '保存在本机 data/library.db' + (s.updated_at ? ' · ' + esc(fmtFullDate(s.updated_at)) : '')
        : (s.source === 'env' ? '环境变量 DEEPSEEK_API_KEY / FOLIO_TRANSLATE_*' : '尚未接入任何 LLM')) + '</dd></div>';

    var statusCard =
      '<section class="llm-card llm-status-card">' +
        '<div class="llm-card-head">' +
          '<div class="llm-status-line">' +
            '<span class="llm-dot' + (configured ? ' is-on' : '') + '" aria-hidden="true"></span>' +
            '<h2 class="llm-card-title">' + (configured ? '已接入' : '尚未接入') + '</h2>' +
            '<span class="llm-badge' + (configured ? ' is-on' : '') + '">' + sourceWord + '</span>' +
            (s.auto_translate ? '' : '<span class="llm-badge is-warn">自动翻译已关闭</span>') +
          '</div>' +
          (s.has_saved ? '<button type="button" class="llm-link js-llm-clear"' + (busy ? ' disabled' : '') + '>清除已保存配置</button>' : '') +
        '</div>' +
        '<dl class="llm-facts">' + facts + '</dl>' +
        '<div class="llm-stats" aria-label="中文版进度">' +
          llmStatHTML('已有中文版', stats.translated) +
          llmStatHTML('排队 / 翻译中', stats.pending) +
          llmStatHTML('翻译失败', stats.failed, stats.failed ? 'is-warn' : '') +
          llmStatHTML('缺少中文版', stats.untranslated) +
          llmStatHTML('英文藏书', stats.english_total) +
        '</div>' +
        (s.source === 'env' ? '<p class="llm-note">当前使用的是环境变量里的密钥与接口。在下面保存配置后，本馆会改用你填写的 API；不保存则继续沿用环境变量。</p>' : '') +
        (!s.auto_translate ? '<p class="llm-note is-warn">本服务启动时关闭了自动翻译（环境变量 FOLIO_AUTO_TRANSLATE=0）：保存 API 后不会自动排队，需要在书牌里逐本点「生成中文版」。</p>' : '') +
        (stats.failed > 0 ? '<p class="llm-note is-warn">有 ' + fmtNumber(stats.failed) + ' 本书翻译失败。确认 API 可用后，在下面重新保存一次配置即可把它们重新排队；也可以到书牌里点「重试」。</p>' : '') +
      '</section>';

    var presets = LLM_PRESETS.map(function (p) {
      var on = trimSlash(form.base_url) === p.base_url && String(form.model || '').trim() === p.model;
      return '<button type="button" class="llm-preset' + (on ? ' is-active' : '') + '" data-preset="' + p.id + '" title="' + esc(p.hint) + '">' + esc(p.name) + '</button>';
    }).join('');

    var keyPlaceholder = s.has_saved ? '已保存 ' + (s.key_hint || '••••') + '（留空则保持不变）' : 'sk-…';
    var formCard =
      '<form class="llm-card llm-form-card" id="llmSettingsForm" autocomplete="off" novalidate>' +
        '<div class="llm-card-head"><div>' +
          '<h2 class="llm-card-title">接入 API</h2>' +
          '<p class="llm-card-sub">支持 OpenAI 兼容的 <code>/chat/completions</code> 接口：DeepSeek、OpenAI、Kimi、硅基流动、本地 Ollama 等。</p>' +
        '</div></div>' +
        '<div class="llm-presets" role="group" aria-label="常用接口预设"><span class="llm-presets-label">常用</span>' + presets + '</div>' +
        '<div class="llm-fields">' +
          '<label class="field llm-field"><span class="field-label">接口地址<span class="field-hint">Base URL，不要带 /chat/completions</span></span>' +
            '<input class="input is-mono" id="llmBaseUrl" type="url" inputmode="url" spellcheck="false" placeholder="https://api.deepseek.com" value="' + esc(form.base_url) + '"></label>' +
          '<label class="field llm-field"><span class="field-label">模型名称<span class="field-hint">接口里的 model 字段</span></span>' +
            '<input class="input is-mono" id="llmModel" type="text" spellcheck="false" placeholder="deepseek-chat" value="' + esc(form.model) + '"></label>' +
          '<div class="field llm-field llm-field-wide"><label class="field-label" for="llmApiKey">API Key<span class="field-hint">' +
            (s.has_saved ? '只保存在这台电脑上，留空表示沿用已保存的密钥' : '只保存在这台电脑上，页面只显示掩码') + '</span></label>' +
            '<div class="llm-key-row">' +
              '<input class="input is-mono" id="llmApiKey" type="' + (state.llmShowKey ? 'text' : 'password') + '" autocomplete="new-password" spellcheck="false" placeholder="' + esc(keyPlaceholder) + '" value="' + esc(form.api_key) + '">' +
              '<button type="button" class="btn btn-ghost llm-key-toggle js-llm-toggle-key" aria-pressed="' + String(state.llmShowKey) + '">' + (state.llmShowKey ? '隐藏' : '显示') + '</button>' +
            '</div>' +
          '</div>' +
        '</div>' +
        '<p class="llm-security">密钥会随请求发往上面填写的接口地址，请只填写可信服务。它不会写入 <code>vault/</code>，也不会被任何接口返回给页面。</p>' +
        '<div class="llm-test-result"' + (state.llmTest ? '' : ' hidden') + '>' + llmTestHTML() + '</div>' +
        '<p class="form-error llm-error"' + (state.llmError ? '' : ' hidden') + '>' + esc(state.llmError) + '</p>' +
        '<div class="llm-form-actions">' +
          '<button type="button" class="btn btn-ghost" id="llmTestBtn"' + (busy ? ' disabled' : '') + '>' + (state.llmBusy === 'test' ? '正在测试…' : '测试连接') + '</button>' +
          '<button type="submit" class="btn btn-primary" id="llmSaveBtn"' + (busy ? ' disabled' : '') + '>' + (state.llmBusy === 'save' ? '正在保存…' : '保存并启用') + '</button>' +
          '<span class="llm-form-note">测试只发一条极短请求，不会保存配置。</span>' +
        '</div>' +
      '</form>';

    var helpCard =
      '<section class="llm-card llm-help-card">' +
        '<h2 class="llm-card-title">接入之后</h2>' +
        '<ul class="llm-help-list">' +
          '<li><strong>补齐中文版</strong>：保存后自动把缺少或翻译失败的英文书重新排队；已经生成的中文版保持不动，不重复消耗额度。</li>' +
          '<li><strong>阅览室</strong>：默认显示中文版，左侧书牌可随时切回原文；新译文会记录当时使用的模型名。</li>' +
          '<li><strong>自动重译</strong>：修改英文正文、或新增英文书时，按当前配置自动重新翻译；只改书名、简介、标签不会触发重译。</li>' +
          '<li><strong>手动入口</strong>：书牌里的「重新翻译」「生成中文版」「重试」都走这个接口。</li>' +
        '</ul>' +
      '</section>';

    els.settingsView.innerHTML = '<div class="settings-panel">' + statusCard + formCard + helpCard + '</div>';
  }

  function runLlmTest() {
    if (state.llmBusy) return;
    var f = state.llmForm;
    state.llmBusy = 'test';
    state.llmError = '';
    state.llmTest = null;
    renderSettingsView();
    api('/api/settings/llm/test', {
      method: 'POST',
      body: { base_url: String(f.base_url || '').trim(), api_key: String(f.api_key || '').trim(), model: String(f.model || '').trim() }
    }).then(function (res) {
      state.llmBusy = '';
      state.llmTest = res;
      renderSettingsView();
    }).catch(function (err) {
      state.llmBusy = '';
      state.llmTest = { ok: false, error: err.message || '测试失败' };
      renderSettingsView();
    });
  }

  function runLlmSave() {
    if (state.llmBusy) return;
    var f = state.llmForm;
    state.llmBusy = 'save';
    state.llmError = '';
    renderSettingsView();
    api('/api/settings/llm', {
      method: 'PUT',
      body: { base_url: String(f.base_url || '').trim(), api_key: String(f.api_key || '').trim(), model: String(f.model || '').trim() }
    }).then(function (status) {
      state.llmBusy = '';
      var queued = status.queued || 0;
      state.llm = status;
      state.llmForm = llmFormFromStatus(status);
      state.llmFormReady = true;
      state.llmShowKey = false;
      state.llmTest = null;
      state.llmError = '';
      renderSettingsView();
      updateLlmSideStatus();
      toast('已保存并启用 · 模型 ' + status.model + (queued ? '，正在补齐 ' + queued + ' 本书的中文版' : ''));
      refreshAll({ silent: true });
      if (queued) scheduleLlmRefresh();
    }).catch(function (err) {
      state.llmBusy = '';
      state.llmError = err.message || '保存失败';
      renderSettingsView();
    });
  }

  function clearLlmSettings() {
    if (state.llmBusy) return;
    var s = state.llm || {};
    var text = s.env_available
      ? '会删除保存在本机的 API Key 与接口配置，回退到环境变量里的配置。已生成的中文版不会受影响。'
      : '会删除保存在本机的 API Key 与接口配置。回退后没有可用的大模型接口，已生成的中文版仍会保留，但不能再自动翻译。';
    askConfirm({ title: '清除已保存的配置？', text: text, okText: '清除配置' }).then(function (ok) {
      if (!ok) return;
      state.llmBusy = 'clear';
      state.llmError = '';
      renderSettingsView();
      api('/api/settings/llm', { method: 'DELETE' }).then(function (status) {
        state.llmBusy = '';
        state.llm = status;
        state.llmForm = llmFormFromStatus(status);
        state.llmShowKey = false;
        state.llmTest = null;
        renderSettingsView();
        updateLlmSideStatus();
        toast('已清除保存的 LLM 配置');
        refreshAll({ silent: true });
      }).catch(function (err) {
        state.llmBusy = '';
        state.llmError = err.message || '清除失败';
        renderSettingsView();
      });
    });
  }

  // -------------------------------------------------------------------------
  // 事件绑定
  // -------------------------------------------------------------------------

  function cacheEls() {
    els = {
      brandLink: $('#brandLink'),
      searchInput: $('#searchInput'),
      importBtn: $('#importBtn'),
      newBookBtn: $('#newBookBtn'),
      quickNav: $('#quickNav'),
      countAll: $('#countAll'),
      countFav: $('#countFav'),
      shelfNav: $('#shelfNav'),
      toolNav: $('#toolNav'),
      llmNavBtn: $('#llmNavBtn'),
      llmSideStatus: $('#llmSideStatus'),
      collectionTools: $('#collectionTools'),
      settingsView: $('#settingsView'),
      importSideBtn: $('#importSideBtn'),
      collectionEyebrow: $('#collectionEyebrow'),
      collectionTitle: $('#collectionTitle'),
      collectionSub: $('#collectionSub'),
      typePills: $('#typePills'),
      sortSelect: $('#sortSelect'),
      activeSearch: $('#activeSearch'),
      activeSearchText: $('#activeSearchText'),
      clearSearchBtn: $('#clearSearchBtn'),
      shelfView: $('#shelfView'),
      catalogView: $('#catalogView'),
      shelfOptions: $('#shelfOptions'),
      bookPop: $('#bookPop'),
      toastStack: $('#toastStack'),

      reader: $('#reader'),
      readerBack: $('#readerBack'),
      readerCrumb: $('#readerCrumb'),
      readerPercent: $('#readerPercent'),
      readerFav: $('#readerFav'),
      readerFavText: $('#readerFavText'),
      aaBtn: $('#aaBtn'),
      aaPanel: $('#aaPanel'),
      fontMinus: $('#fontMinus'),
      fontPlus: $('#fontPlus'),
      fontSizeLabel: $('#fontSizeLabel'),
      fontFamilySeg: $('#fontFamilySeg'),
      readerCopy: $('#readerCopy'),
      readerDownload: $('#readerDownload'),
      readerEdit: $('#readerEdit'),
      readerDeleteTop: $('#readerDeleteTop'),
      readerProgressBar: $('#readerProgressBar'),
      plateType: $('#plateType'),
      plateTitle: $('#plateTitle'),
      plateSummary: $('#plateSummary'),
      plateTags: $('#plateTags'),
      langBox: $('#langBox'),
      langSwitch: $('#langSwitch'),
      langStatus: $('#langStatus'),
      plateMeta: $('#plateMeta'),
      plateSource: $('#plateSource'),
      plateToc: $('#plateToc'),
      plateEdit: $('#plateEdit'),
      plateDelete: $('#plateDelete'),
      readerScroll: $('#readerScroll'),
      translationBanner: $('#translationBanner'),
      readerContent: $('#readerContent'),
      readerEnd: $('#readerEnd'),

      bookModal: $('#bookModal'),
      bookModalTitle: $('#bookModalTitle'),
      bookModalSub: $('#bookModalSub'),
      bookForm: $('#bookForm'),
      bookTitle: $('#bookTitle'),
      bookShelf: $('#bookShelf'),
      bookTags: $('#bookTags'),
      bookSummary: $('#bookSummary'),
      bookContent: $('#bookContent'),
      bookPreview: $('#bookPreview'),
      bookPreviewInner: $('#bookPreviewInner'),
      bookFormError: $('#bookFormError'),
      bookSaveBtn: $('#bookSaveBtn'),

      importModal: $('#importModal'),
      importShelf: $('#importShelf'),
      scanPath: $('#scanPath'),
      dropzone: $('#dropzone'),
      pickFilesBtn: $('#pickFilesBtn'),
      pickFolderBtn: $('#pickFolderBtn'),
      fileInput: $('#fileInput'),
      folderInput: $('#folderInput'),
      pickedHead: $('#pickedHead'),
      pickedTitle: $('#pickedTitle'),
      pickedList: $('#pickedList'),
      clearPickedBtn: $('#clearPickedBtn'),
      importPaneUpload: $('#importPaneUpload'),
      importPaneScan: $('#importPaneScan'),
      importFootNote: $('#importFootNote'),
      importError: $('#importError'),
      importSubmitBtn: $('#importSubmitBtn'),

      confirmModal: $('#confirmModal'),
      confirmTitle: $('#confirmTitle'),
      confirmText: $('#confirmText'),
      confirmOk: $('#confirmOk'),
      confirmCancel: $('#confirmCancel')
    };
  }

  function isTypingTarget(target) {
    if (!target) return false;
    var tag = target.tagName;
    return tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT' || target.isContentEditable;
  }

  function trapFocus(e) {
    var layer = [els.confirmModal, els.bookModal, els.importModal].filter(function (l) { return !l.hidden; })[0];
    if (!layer) return;
    var focusables = $$('button:not([disabled]), [href], input:not([disabled]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])', layer).filter(function (el) {
      return el.offsetParent !== null;
    });
    if (!focusables.length) return;
    var first = focusables[0];
    var last = focusables[focusables.length - 1];
    var active = document.activeElement;
    if (!layer.contains(active)) { e.preventDefault(); first.focus(); return; }
    if (e.shiftKey && active === first) { e.preventDefault(); last.focus(); }
    else if (!e.shiftKey && active === last) { e.preventDefault(); first.focus(); }
  }

  function bindEvents() {
    // 类型卡片的强调色
    $$('.type-card-wrap', els.bookForm).forEach(function (w) {
      var input = w.querySelector('input');
      w.classList.toggle('is-skill', input && input.value === 'skill');
    });

    // 顶栏搜索
    els.searchInput.addEventListener('input', function () {
      state.q = els.searchInput.value;
      if (state.view === 'settings' && els.searchInput.value.trim()) {
        // 在设置页搜索时自动回到藏书视图，结果才看得见
        state.view = state.lastListView === 'catalog' ? 'catalog' : 'shelf';
        storeSet('folio.view', state.view);
        renderHead();
        renderView();
      }
      window.clearTimeout(state.searchTimer);
      state.searchTimer = window.setTimeout(function () { refreshAll({ silent: true }); }, 170);
    });
    els.searchInput.addEventListener('keydown', function (e) {
      if (e.key === 'Escape' && els.searchInput.value) {
        e.stopPropagation();
        els.searchInput.value = '';
        state.q = '';
        window.clearTimeout(state.searchTimer);
        refreshAll({ silent: true });
      }
    });
    els.clearSearchBtn.addEventListener('click', function () {
      els.searchInput.value = '';
      state.q = '';
      window.clearTimeout(state.searchTimer);
      refreshAll({ silent: true });
      els.searchInput.focus();
    });

    // 视图切换
    $$('.view-tab').forEach(function (tab) {
      tab.addEventListener('click', function () {
        var view = tab.getAttribute('data-view') === 'catalog' ? 'catalog' : 'shelf';
        if (state.view === view) return;
        state.view = view;
        state.lastListView = view;
        storeSet('folio.view', view);
        if (els.llmNavBtn) els.llmNavBtn.classList.remove('is-active');
        renderSidebar();
        renderHead();
        renderView();
        hidePop();
      });
    });

    // 回到首页
    els.brandLink.addEventListener('click', function (e) {
      e.preventDefault();
      if (state.readerOpen) closeReader();
      state.view = 'shelf';
      state.lastListView = 'shelf';
      storeSet('folio.view', 'shelf');
      resetFilters();
    });

    // 侧栏
    els.quickNav.addEventListener('click', function (e) {
      var btn = e.target.closest('.side-item');
      if (!btn) return;
      var nav = btn.getAttribute('data-nav');
      if (state.view === 'settings') {
        state.view = state.lastListView === 'catalog' ? 'catalog' : 'shelf';
        storeSet('folio.view', state.view);
      }
      state.typeFilter = 'all';
      state.q = '';
      els.searchInput.value = '';
      if (nav === 'favorite') {
        state.favOnly = true;
        state.shelfFilter = 'all';
      } else {
        state.favOnly = false;
        state.shelfFilter = 'all';
      }
      hidePop();
      refreshAll({ silent: true });
    });
    els.shelfNav.addEventListener('click', function (e) {
      var btn = e.target.closest('.side-item[data-shelf]');
      if (!btn) return;
      if (state.view === 'settings') {
        state.view = state.lastListView === 'catalog' ? 'catalog' : 'shelf';
        storeSet('folio.view', state.view);
      }
      state.shelfFilter = btn.getAttribute('data-shelf');
      state.favOnly = false;
      state.typeFilter = 'all';
      state.q = '';
      els.searchInput.value = '';
      hidePop();
      refreshAll({ silent: true });
    });
    els.toolNav.addEventListener('click', function (e) {
      var btn = e.target.closest('.side-item[data-tool="llm"]');
      if (!btn) return;
      if (state.view !== 'settings') {
        state.view = 'settings';
        storeSet('folio.view', 'settings');
        hidePop();
        renderSidebar();
        renderHead();
        renderView();
        loadLlmSettings();
      } else {
        loadLlmSettings();
      }
    });

    // LLM 接入表单
    els.settingsView.addEventListener('input', function (e) {
      var id = e.target && e.target.id;
      if (id === 'llmBaseUrl') state.llmForm.base_url = e.target.value;
      else if (id === 'llmModel') state.llmForm.model = e.target.value;
      else if (id === 'llmApiKey') state.llmForm.api_key = e.target.value;
      if (state.llmError) {
        state.llmError = '';
        var errEl = els.settingsView.querySelector('.llm-error');
        if (errEl) { errEl.hidden = true; errEl.textContent = ''; }
      }
    });
    els.settingsView.addEventListener('click', function (e) {
      var presetBtn = e.target.closest('.js-llm-preset, .llm-preset[data-preset]');
      if (presetBtn) {
        var pid = presetBtn.getAttribute('data-preset');
        var preset = null;
        LLM_PRESETS.forEach(function (p) { if (p.id === pid) preset = p; });
        if (preset) {
          state.llmForm.base_url = preset.base_url;
          state.llmForm.model = preset.model;
          state.llmTest = null;
          state.llmError = '';
          renderSettingsView();
          var keyEl = $('#llmApiKey');
          if (keyEl && !state.llmForm.api_key) keyEl.focus();
        }
        return;
      }
      if (e.target.closest('.js-llm-toggle-key')) {
        state.llmShowKey = !state.llmShowKey;
        var input = $('#llmApiKey');
        var btn = e.target.closest('.js-llm-toggle-key');
        if (input) input.type = state.llmShowKey ? 'text' : 'password';
        if (btn) {
          btn.textContent = state.llmShowKey ? '隐藏' : '显示';
          btn.setAttribute('aria-pressed', String(state.llmShowKey));
        }
        return;
      }
      if (e.target.closest('#llmTestBtn')) { runLlmTest(); return; }
      if (e.target.closest('.js-llm-clear')) { clearLlmSettings(); return; }
      if (e.target.closest('.js-llm-retry')) { state.llmError = ''; loadLlmSettings({ resetForm: true }); return; }
    });
    els.settingsView.addEventListener('submit', function (e) {
      if (e.target && e.target.id === 'llmSettingsForm') {
        e.preventDefault();
        runLlmSave();
      }
    });

    // 类型与排序
    els.typePills.addEventListener('click', function (e) {
      var btn = e.target.closest('.pill');
      if (!btn) return;
      var type = btn.getAttribute('data-type');
      if (state.typeFilter === type) return;
      state.typeFilter = type;
      refreshAll({ silent: true });
    });
    els.sortSelect.addEventListener('change', function () {
      state.sort = SORTS.indexOf(els.sortSelect.value) !== -1 ? els.sortSelect.value : 'default';
      storeSet('folio.sort', state.sort);
      refreshAll({ silent: true });
    });

    // 新书 / 导入入口
    els.newBookBtn.addEventListener('click', function () { openBookModal({ shelf: state.shelfFilter !== 'all' ? state.shelfFilter : null }); });
    els.importBtn.addEventListener('click', function () { openImportModal('upload'); });
    els.importSideBtn.addEventListener('click', function () { openImportModal('upload'); });

    // 书架点击
    els.shelfView.addEventListener('click', function (e) {
      if (handleEmptyAction(e)) return;
      var newBtn = e.target.closest('.spine-ghost');
      if (newBtn) {
        hidePop();
        openBookModal({ shelf: newBtn.getAttribute('data-new') });
        return;
      }
      var spine = e.target.closest('.spine[data-id]');
      if (spine) openReader(Number(spine.getAttribute('data-id')), 'shelf');
    });
    els.shelfView.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      if (e.target.closest('[data-empty-action]')) return;
      var spine = e.target.closest('.spine');
      if (!spine) return;
      e.preventDefault();
      if (spine.classList.contains('spine-ghost')) openBookModal({ shelf: spine.getAttribute('data-new') });
      else openReader(Number(spine.getAttribute('data-id')), 'shelf');
    });
    window.addEventListener('scroll', hidePop, true);
    window.addEventListener('resize', hidePop);

    // 目录点击
    els.catalogView.addEventListener('click', function (e) {
      if (handleEmptyAction(e)) return;
      var fav = e.target.closest('.js-fav');
      if (fav) {
        e.stopPropagation();
        toggleFavorite(Number(fav.getAttribute('data-id')));
        return;
      }
      var editBtn = e.target.closest('.js-edit');
      if (editBtn) {
        e.stopPropagation();
        openEditById(Number(editBtn.getAttribute('data-id')));
        return;
      }
      var delBtn = e.target.closest('.js-del');
      if (delBtn) {
        e.stopPropagation();
        var delId = Number(delBtn.getAttribute('data-id'));
        var targetBook = state.books.filter(function (b) { return b.id === delId; })[0];
        if (targetBook) deleteBookFlow(targetBook, false);
        return;
      }
      var row = e.target.closest('.catalog-row');
      if (row) openReader(Number(row.getAttribute('data-id')), 'catalog');
    });
    els.catalogView.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter' && e.key !== ' ') return;
      if (e.target.closest('button') || e.target.closest('[data-empty-action]')) return;
      var row = e.target.closest('.catalog-row');
      if (!row) return;
      e.preventDefault();
      openReader(Number(row.getAttribute('data-id')), 'catalog');
    });

    // 阅览室
    els.readerBack.addEventListener('click', closeReader);
    els.readerFav.addEventListener('click', function () {
      if (state.currentBook) toggleFavorite(state.currentBook.id);
    });
    els.aaBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      toggleAaPanel();
    });
    document.addEventListener('click', function (e) {
      if (!els.aaPanel.hidden && !e.target.closest('.aa-wrap')) closeAaPanel();
    });
    els.fontMinus.addEventListener('click', function () { setFontSize(-1); });
    els.fontPlus.addEventListener('click', function () { setFontSize(1); });
    els.fontFamilySeg.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-font]');
      if (btn) setFontFamily(btn.getAttribute('data-font'));
    });
    els.readerCopy.addEventListener('click', function () {
      if (!state.currentBook) return;
      var lang = state.readerLang;
      copyText(readerDisplayContent(state.currentBook, lang)).then(function (ok) {
        var label = lang === 'zh' ? '已复制中文版正文' : '已复制正文 Markdown';
        toast(ok ? label : '复制失败，请手动选择正文复制。', ok ? undefined : 'error');
      });
    });
    els.readerDownload.addEventListener('click', function () {
      if (state.currentBook) downloadMarkdown(state.currentBook, state.readerLang);
    });
    function editCurrentBook() {
      if (state.currentBook) openBookModal({ book: state.currentBook, fromReader: true });
    }
    els.readerEdit.addEventListener('click', editCurrentBook);
    els.plateEdit.addEventListener('click', editCurrentBook);
    els.readerDeleteTop.addEventListener('click', deleteCurrentBook);
    els.plateDelete.addEventListener('click', deleteCurrentBook);
    els.langSwitch.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-reader-lang]');
      if (!btn || btn.disabled) return;
      setReaderLanguage(btn.getAttribute('data-reader-lang'), { userSet: true });
    });
    els.langStatus.addEventListener('click', function (e) {
      if (e.target.closest('.js-retranslate') && state.currentBook) requestTranslation(state.currentBook.id);
    });
    els.readerContent.addEventListener('click', function (e) {
      var btn = e.target.closest('.code-copy');
      if (!btn) return;
      var block = btn.closest('.code-block');
      var code = block ? block.querySelector('code') : null;
      if (!code) return;
      copyText(code.textContent || '').then(function (ok) {
        if (!ok) { toast('复制失败，请手动选择代码复制。', 'error'); return; }
        var old = btn.textContent;
        btn.textContent = '已复制';
        window.setTimeout(function () { btn.textContent = old; }, 1400);
      });
    });
    els.plateToc.addEventListener('click', function (e) {
      var btn = e.target.closest('.toc-link');
      if (!btn) return;
      var target = document.getElementById(btn.getAttribute('data-target'));
      if (!target) return;
      var sc = els.readerScroll;
      var top = target.getBoundingClientRect().top - sc.getBoundingClientRect().top + sc.scrollTop - 24;
      sc.scrollTo({ top: Math.max(0, top), behavior: 'smooth' });
    });
    els.readerScroll.addEventListener('scroll', function () {
      if (state.scrollRaf) return;
      state.scrollRaf = window.requestAnimationFrame(function () {
        state.scrollRaf = null;
        updateReaderProgress();
        updateTocActive();
      });
    }, { passive: true });

    // 新书表单
    els.bookForm.addEventListener('submit', function (e) {
      e.preventDefault();
      submitBookForm();
    });
    $$('#bookForm [data-editor-tab]').forEach(function (btn) {
      btn.addEventListener('click', function () { setEditorTab(btn.getAttribute('data-editor-tab')); });
    });
    els.bookContent.addEventListener('keydown', function (e) {
      if (e.key !== 'Tab' || e.shiftKey) return;
      e.preventDefault();
      var start = els.bookContent.selectionStart;
      var end = els.bookContent.selectionEnd;
      var val = els.bookContent.value;
      els.bookContent.value = val.slice(0, start) + '  ' + val.slice(end);
      els.bookContent.selectionStart = els.bookContent.selectionEnd = start + 2;
    });

    // 导入弹窗
    $$('.import-tab', els.importModal).forEach(function (btn) {
      btn.addEventListener('click', function () {
        if (state.importBusy) return;
        var tab = btn.getAttribute('data-itab');
        if (state.importTab === tab) return;
        setImportError(null);
        setImportTab(tab);
      });
    });
    els.pickFilesBtn.addEventListener('click', function (e) { e.stopPropagation(); els.fileInput.click(); });
    els.pickFolderBtn.addEventListener('click', function (e) { e.stopPropagation(); els.folderInput.click(); });
    els.dropzone.addEventListener('click', function (e) {
      if (e.target.closest('button')) return;
      if (!state.importBusy) els.fileInput.click();
    });
    els.dropzone.addEventListener('keydown', function (e) {
      if ((e.key === 'Enter' || e.key === ' ') && !e.target.closest('button')) {
        e.preventDefault();
        if (!state.importBusy) els.fileInput.click();
      }
    });
    els.fileInput.addEventListener('change', function () {
      addImportFiles(els.fileInput.files);
      els.fileInput.value = '';
    });
    els.folderInput.addEventListener('change', function () {
      addImportFiles(els.folderInput.files, true);
      els.folderInput.value = '';
    });
    ['dragenter', 'dragover'].forEach(function (name) {
      els.dropzone.addEventListener(name, function (e) {
        e.preventDefault();
        e.stopPropagation();
        if (!state.importBusy) els.dropzone.classList.add('is-drag');
      });
    });
    els.dropzone.addEventListener('dragleave', function (e) {
      if (!els.dropzone.contains(e.relatedTarget)) els.dropzone.classList.remove('is-drag');
    });
    els.dropzone.addEventListener('drop', function (e) {
      e.preventDefault();
      e.stopPropagation();
      els.dropzone.classList.remove('is-drag');
      if (state.importBusy) return;
      if (e.dataTransfer && e.dataTransfer.files && e.dataTransfer.files.length) addImportFiles(e.dataTransfer.files);
    });
    els.pickedList.addEventListener('click', function (e) {
      var btn = e.target.closest('[data-remove]');
      if (!btn || state.importBusy) return;
      var idx = Number(btn.getAttribute('data-remove'));
      if (idx >= 0 && idx < state.importFiles.length) {
        state.importFiles.splice(idx, 1);
        renderPicked();
      }
    });
    els.clearPickedBtn.addEventListener('click', function () {
      if (state.importBusy) return;
      state.importFiles = [];
      renderPicked();
      setImportError(null);
    });
    els.importSubmitBtn.addEventListener('click', submitImport);
    els.scanPath.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); if (!state.importBusy) submitImport(); }
    });

    // 弹窗关闭
    document.addEventListener('click', function (e) {
      var closer = e.target.closest('[data-close]');
      if (!closer) return;
      var layer = document.getElementById(closer.getAttribute('data-close'));
      if (layer === els.confirmModal) settleConfirm(false);
      else if (layer === els.importModal && state.importBusy) return;
      else closeModalLayer(layer);
    });
    [els.bookModal, els.importModal].forEach(function (layer) {
      layer.addEventListener('mousedown', function (e) {
        if (e.target !== layer) return;
        if (layer === els.importModal && state.importBusy) return;
        closeModalLayer(layer);
      });
    });
    els.confirmModal.addEventListener('mousedown', function (e) {
      if (e.target === els.confirmModal) settleConfirm(false);
    });
    els.confirmOk.addEventListener('click', function () { settleConfirm(true); });
    els.confirmCancel.addEventListener('click', function () { settleConfirm(false); });

    // 全局键盘
    document.addEventListener('keydown', function (e) {
      if (e.key === 'Escape') {
        if (!els.confirmModal.hidden) { settleConfirm(false); e.preventDefault(); return; }
        if (!els.bookModal.hidden) { closeModalLayer(els.bookModal); e.preventDefault(); return; }
        if (!els.importModal.hidden) {
          if (!state.importBusy) closeModalLayer(els.importModal);
          e.preventDefault();
          return;
        }
        if (!els.aaPanel.hidden) { closeAaPanel(); e.preventDefault(); return; }
        if (state.readerOpen) { closeReader(); e.preventDefault(); return; }
      }
      if (e.key === 'k' && (e.ctrlKey || e.metaKey)) {
        if (!state.readerOpen && !isAnyModalOpen()) {
          e.preventDefault();
          els.searchInput.focus();
          els.searchInput.select();
        }
        return;
      }
      if (e.key === '/' && !isTypingTarget(e.target) && !state.readerOpen && !isAnyModalOpen()) {
        e.preventDefault();
        els.searchInput.focus();
        els.searchInput.select();
        return;
      }
      if (e.key === 'Tab' && isAnyModalOpen()) trapFocus(e);
    });
  }

  // -------------------------------------------------------------------------
  // 启动
  // -------------------------------------------------------------------------

  function init() {
    cacheEls();
    loadPrefs();
    applyFontPrefs();
    els.shelfView.hidden = state.view !== 'shelf';
    els.catalogView.hidden = state.view !== 'catalog';
    els.settingsView.hidden = state.view !== 'settings';
    bindEvents();
    document.title = BASE_TITLE;
    refreshAll();
  }

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', init);
  else init();
})();
