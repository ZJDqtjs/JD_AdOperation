/* ============================================================================
 * 京东广告运营 · 移动版
 * 纯原生 JS（无框架、无构建）：首屏只拉一份精简 JSON，图表全部自绘 SVG，
 * 不加载桌面端那 1MB 的 ECharts —— 手机弱网下这是最省的一笔。
 * ========================================================================== */
(function () {
  'use strict';

  /* ------------------------------------------------------------------ 基础 */
  // 页面在 /phone/ 下（可能还带反代前缀 /jdfenxi），接口在同前缀的 /api 下
  const API = (() => {
    const p = location.pathname.replace(/\/+$/, '');
    const i = p.lastIndexOf('/phone');
    return (i >= 0 ? p.slice(0, i) : '') + '/api';
  })();

  const $ = (s, r) => (r || document).querySelector(s);
  const $$ = (s, r) => Array.from((r || document).querySelectorAll(s));

  const S = {
    view: 'home',
    account: localStorage.getItem('m.acct') || 'all',
    viewRanges: {},       // 每个页签各自记住选的区间（利润页选上月，切到广告页不受影响）
    actTab: 'leader',    // 活动页的子页签：团长活动 / 常规推广
    priceTab: 'price',   // 价格页的子页签：SKU 前台价 / 竞品销量
    profitScope: 'all',  // 利润页行集口径：all=全部商品（默认） / spend=仅投放 SKU
    custom: null,         // 利润页自定义区间 {start, end}
    ranges: {},
    meta: null,
    data: {},
    busy: false,
    sort: { ads: 'cost', profit: 'net', price: 'amt', act: 'orderCnt', reg: 'gmv' },
    q: { price: '', profit: '' },   // 价格页 / 利润页搜索词
    orders: { account: '', range: null, preset: 'cutoff', q: '', status: '', skus: [], details: false,
      accounts: [], data: null, serial: 0, fetching: false, jobTimer: null },
    // 竞品销量状态
    mc: {
      sub: 'own',            // own | pool
      poolAccount: '',       // 空 = 服务端默认（main）
      day: '',               // 快照日期
      sku: '',               // 非空时进入单品对标下钻页
      scope: 'smart',        // smart | cate3 | pinned
      tempKw: null,          // null 表示沿用 custom/auto
      flags: { onlySales: false, onlyOpp: false, sameSpec: false, includeOwnOther: false },
      chart: 'bar',          // bar | scatter
      scatterX: 'price',     // price | unitPrice
      ownSort: 'pool7d',     // pool7d | qty7d | amt7d
      ownPoolOnly: false,
      ownQ: '',
      overview: null,
      match: null,
      pool: { q: '', cate3: '', filter: 'all', sort: 'sales7d', rows: [], total: 0, offset: 0, hasMore: false, loading: false },
      pollTimer: null,
      pollErrs: 0,
      job: null,
    },
  };

  // 构建标记：每次改动前端都顺手 +1，页面上能看到当前是哪个版本。
  // 遇到「我刷新了但没变化」时，先看这里 —— 如果还是旧号，说明手机
  // 拿的是本地缓存，不是服务端没更新。
  // 注意：index.html 里 app.js / app.css 的 ?v= 也要同步改成这个号
  // （旧缓存条目是按完整 URL 存的，换 URL 才能强制绕过它）。
  const BUILD = 'b20270101-2';

  const VIEWS = {
    home: { title: '概览', api: '/mobile/overview' },
    ads: { title: '广告效果', api: '/mobile/ads' },
    profit: { title: '月度利润', api: '/mobile/profit' },
    price: { title: 'SKU 前台价', api: '/mobile/price' },
    activity: { title: '团长活动', api: '/mobile/activity' },
    orders: { title: 'POP 店订单', api: '/mobile/pop/orders' },
  };

  /* ------------------------------------------------------------------ 格式化 */
  const num = (v) => (v == null || v === '' || isNaN(v) ? null : Number(v));

  function money(v, dec) {
    const n = num(v);
    if (n == null) return '—';
    const d = dec == null ? 0 : dec;
    if (Math.abs(n) >= 10000) return (n / 10000).toFixed(d === 0 ? 2 : d) + '万';
    return n.toLocaleString('zh-CN', { minimumFractionDigits: d, maximumFractionDigits: d });
  }
  const yuan = (v, dec) => '¥' + money(v, dec);
  const kMoney = (v) => (num(v) == null ? '—' : num(v).toLocaleString('zh-CN',
    { minimumFractionDigits: 0, maximumFractionDigits: 0 }));
  // 带 2 位小数的金额：佣金这类要跟桌面端对得上的数不能用整数四舍五入
  const kMoney2 = (v) => (num(v) == null ? '—' : num(v).toLocaleString('zh-CN',
    { minimumFractionDigits: 2, maximumFractionDigits: 2 }));
  const yuan2 = (v) => (num(v) == null ? '—' : '¥' + kMoney2(v));
  const pct = (v, d) => {
    const n = num(v);
    if (n == null) return '—';
    return (n > 0 ? '+' : '') + n.toFixed(d == null ? 1 : d) + '%';
  };
  const pctPlain = (v, d) => {
    const n = num(v);
    if (n == null) return '—';
    return n.toFixed(d == null ? 2 : d) + '%';
  };
  const esc = (s) => String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  const short = (s, n) => {
    const t = String(s == null ? '' : s).trim();
    return t.length > n ? t.slice(0, n) + '…' : t;
  };
  const md = (d) => (d || '').replace(/^(\d{4})-(\d{2})-(\d{2})$/, '$2/$3');

  /* 日期一律走「本地日历日」，不要用 toISOString().
   * toISOString() 转的是 UTC，在东八区会把 00:00~08:00 的日期退成前一天 ——
   * 表现就是凌晨看「今天」变成昨天，区间整体错一天。 */
  const pad2 = (n) => (n < 10 ? '0' + n : '' + n);
  function fmtDay(x) {
    return x.getFullYear() + '-' + pad2(x.getMonth() + 1) + '-' + pad2(x.getDate());
  }
  function parseDay(s) {
    const p = String(s || '').split('-');
    return new Date(+p[0], (+p[1] || 1) - 1, +p[2] || 1);
  }
  function addDays(s, n) {
    const x = parseDay(s);
    x.setDate(x.getDate() + n);
    return fmtDay(x);
  }
  function todayStr() {
    return fmtDay(new Date());
  }

  function deltaHtml(v, invert) {
    const n = num(v);
    if (n == null) return '<div class="d flat">— 环比</div>';
    const good = invert ? n < 0 : n > 0;
    const cls = Math.abs(n) < 0.05 ? 'flat' : good ? 'up' : 'dn';
    const arrow = Math.abs(n) < 0.05 ? '—' : n > 0 ? '▲' : '▼';
    return '<div class="d ' + cls + '">' + arrow + ' ' + pct(n) + ' <em>环比</em></div>';
  }

  /* ------------------------------------------------------------------ SVG 图表 */
  // X 轴刻度下标：均匀取 count 个，两端都保留。
  // 之前是「每 step 个取一个 + 末尾必取」，末尾会和倒数第二个挤在一起
  // （30 天时 12/21 和 12/22 叠成「12/2122」）。
  function axisTicks(n, count) {
    if (n <= 0) return [];
    if (n <= count) {
      const all = [];
      for (let i = 0; i < n; i++) all.push(i);
      return all;
    }
    const step = (n - 1) / (count - 1);
    const out = [];
    for (let i = 0; i < count; i++) out.push(Math.round(i * step));
    return out;
  }

  // 迷你走势：跳过空值但保留横坐标位置（断点连成一条线，和股票图一致）
  function sparkSVG(vals, w, h, cls) {
    const arr = vals || [];
    const idx = [], vs = [];
    arr.forEach((v, i) => {
      const n = num(v);
      if (n != null) { idx.push(i); vs.push(n); }
    });
    if (vs.length < 2) return '';
    const min = Math.min.apply(null, vs), max = Math.max.apply(null, vs);
    const span = (max - min) || 1;
    const step = w / Math.max(arr.length - 1, 1);
    const pts = idx.map((i, k) => [i * step, h - 2 - ((vs[k] - min) / span) * (h - 4)]);
    const line = pts.map((p, k) => (k ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const area = line + ' L' + pts[pts.length - 1][0].toFixed(1) + ' ' + h +
                ' L' + pts[0][0].toFixed(1) + ' ' + h + ' Z';
    const c = cls || 'flat';
    return '<svg class="chart" viewBox="0 0 ' + w + ' ' + h + '" width="' + w + '" height="' + h +
      '" preserveAspectRatio="none" aria-hidden="true">' +
      '<path class="sparkfill" d="' + area + '"/>' +
      '<path class="spark ' + c + '" d="' + line + '" vector-effect="non-scaling-stroke"/>' +
      '</svg>';
  }

  // 每日花费（柱）+ 每日 ROI（线）：两套纵轴，柱在下、线在上
  function trendChart(rows) {
    if (!rows || !rows.length) return '<div class="empty"><div class="s">暂无逐日数据</div></div>';
    const W = 340, H = 156, padL = 4, padR = 4, padT = 12, padB = 22;
    const iw = W - padL - padR, ih = H - padT - padB;
    const maxCost = Math.max.apply(null, rows.map((r) => num(r.cost) || 0)) || 1;
    const rois = rows.map((r) => num(r.roi) || 0);
    const rMin = Math.min.apply(null, rois), rMax = Math.max.apply(null, rois);
    const rPad = (rMax - rMin) * 0.18 || 1;
    const rLo = Math.max(0, rMin - rPad), rHi = rMax + rPad;
    const rSpan = (rHi - rLo) || 1;
    const slot = iw / rows.length;
    const bw = Math.max(3, Math.min(slot * 0.56, 16));
    let bars = '', dots = '', line = '', labels = '';
    rows.forEach((r, i) => {
      const cx = padL + slot * i + slot / 2;
      const c = num(r.cost) || 0;
      const bh = Math.max(c > 0 ? 1.5 : 0, (c / maxCost) * (ih - 14));
      const y = padT + ih - bh;
      bars += '<rect class="bar" x="' + (cx - bw / 2).toFixed(1) + '" y="' + y.toFixed(1) +
        '" width="' + bw.toFixed(1) + '" height="' + bh.toFixed(1) + '" rx="2"><title>' +
        esc(r.day) + ' 花费 ' + yuan(r.cost) + '</title></rect>';
      const roi = num(r.roi) || 0;
      const py = padT + 6 + (1 - (roi - rLo) / rSpan) * (ih - 16);
      if (i === 0) line += 'M' + cx.toFixed(1) + ' ' + py.toFixed(1);
      else line += ' L' + cx.toFixed(1) + ' ' + py.toFixed(1);
      dots += '<circle class="dot" cx="' + cx.toFixed(1) + '" cy="' + py.toFixed(1) + '" r="2.4"><title>' +
        esc(r.day) + ' ROI ' + roi + '</title></circle>';
    });
    const step = Math.max(1, Math.floor(rows.length / 4));
    axisTicks(rows.length, rows.length <= 4 ? rows.length : 4).forEach((i) => {
      const r = rows[i];
      const cx = padL + slot * i + slot / 2;
      labels += '<text class="axis" x="' + cx.toFixed(1) + '" y="' + (H - 6) +
        '" text-anchor="middle">' + md(r.day) + '</text>';
    });
    let grid = '';
    for (let g = 0; g <= 2; g++) {
      const y = padT + (ih / 2) * g;
      grid += '<line class="grid" x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' +
        (W - padR) + '" y2="' + y.toFixed(1) + '"/>';
    }
    return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
      '" role="img" aria-label="每日花费与投产比走势">' + grid + bars +
      '<path class="line" d="' + line + '"/>' + dots + labels + '</svg>' +
      '<div class="legend"><span><i style="background:var(--primary)"></i>每日花费</span>' +
      '<span><i style="background:var(--teal)"></i>每日 ROI</span></div>';
  }

  // 大图（抽屉里用）：单条价格曲线
  function lineChart(vals, days, w, h) {
    const arr = vals || [];
    const idx = [], vs = [];
    arr.forEach((v, i) => { const n = num(v); if (n != null) { idx.push(i); vs.push(n); } });
    if (vs.length < 2) return '<div class="empty"><div class="s">价格数据不足</div></div>';
    const W = w || 340, H = h || 150, padL = 6, padR = 6, padT = 12, padB = 22;
    const iw = W - padL - padR, ih = H - padT - padB;
    const min = Math.min.apply(null, vs), max = Math.max.apply(null, vs);
    const pad = (max - min) * 0.12 || 0.5;
    const lo = min - pad, hi = max + pad, span = (hi - lo) || 1;
    const step = iw / Math.max(arr.length - 1, 1);
    const pts = idx.map((i, k) => [padL + i * step, padT + ih - ((vs[k] - lo) / span) * ih]);
    const line = pts.map((p, k) => (k ? 'L' : 'M') + p[0].toFixed(1) + ' ' + p[1].toFixed(1)).join(' ');
    const area = line + ' L' + pts[pts.length - 1][0].toFixed(1) + ' ' + (padT + ih) +
      ' L' + pts[0][0].toFixed(1) + ' ' + (padT + ih) + ' Z';
    let grid = '', labels = '';
    for (let g = 0; g <= 3; g++) {
      const y = padT + (ih / 3) * g;
      grid += '<line class="grid" x1="' + padL + '" y1="' + y.toFixed(1) + '" x2="' + (W - padR) +
        '" y2="' + y.toFixed(1) + '"/><text class="axis" x="' + (W - padR) + '" y="' +
        (y - 2).toFixed(1) + '" text-anchor="end">' + (hi - (span / 3) * g).toFixed(1) + '</text>';
    }
    const stepL = Math.max(1, Math.floor(arr.length / 4));
    axisTicks(arr.length, arr.length <= 4 ? arr.length : 4).forEach((i) => {
      const d = (days || [])[i] || '';
      labels += '<text class="axis" x="' + (padL + i * step).toFixed(1) + '" y="' + (H - 5) +
        '" text-anchor="middle">' + md(d) + '</text>';
    });
    return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
      '" role="img" aria-label="价格走势">' + grid +
      '<path class="area" d="' + area + '"/>' +
      '<path class="line" d="' + line + '"/>' + labels + '</svg>';
  }

  /* ------------------------------------------------------------------ 请求 */
  async function api(path, params) {
    const u = new URL(API + path, location.origin);
    Object.keys(params || {}).forEach((k) => {
      const v = params[k];
      if (v !== undefined && v !== null && v !== '') u.searchParams.set(k, v);
    });
    const res = await fetch(u.toString(), { headers: { accept: 'application/json' } });
    let body = null;
    try { body = await res.json(); } catch (e) { body = null; }
    if (!res.ok || (body && body.ok === false)) {
      const msg = (body && body.error) || ('请求失败（HTTP ' + res.status + '）');
      const err = new Error(msg);
      err.payload = body;
      throw err;
    }
    return body;
  }

  /* ------------------------------------------------------------------ 区间
   * 每个页签有自己的区间选项：利润页要的是「上月/上上月/自定义」，
   * 活动页要的是「今日实时」，其它页是常规的相对天数。
   */
  const CHIP_SETS = {
    home: ['d1', 'd3', 'd7', 'd30', 'mtd'],
    ads: ['d1', 'd3', 'd7', 'd30', 'mtd'],
    profit: ['lm', 'lm2', 'mtd', 'd30', 'custom'],
    price: ['rt', 'd1', 'd3', 'd7', 'd30', 'mtd'],
    // 活动页有「今日实时」：团长的实时数据是当天抓的，和广告/商品的分日口径不同
    activity: ['rt', 'd1', 'd7', 'd30', 'mtd'],
  };

  function monthStartOf(d) { return d.slice(0, 8) + '01'; }
  function monthEndOf(d) {
    const x = parseDay(d);
    x.setMonth(x.getMonth() + 1);
    x.setDate(0);
    return fmtDay(x);
  }
  // 上一个自然月的 1 号。
  // 注意不能写成 monthEndOf(昨天)：12/22 的月末还是 12/31，会算成当月。
  function prevMonthStart(day) {
    const x = parseDay(day);
    x.setDate(1);                 // 先落到 1 号，避免 29/30/31 号 setMonth 溢出
    x.setMonth(x.getMonth() - 1);
    return fmtDay(x);
  }

  function buildRanges() {
    const newest = (S.meta && S.meta.newest) || todayStr();
    const t = todayStr();
    const oneLabel = newest === t ? '今日'
      : (newest === addDays(t, -1) ? '昨天' : md(newest));
    // 上月 / 上上月按自然月（到月末），这样正好对上桌面端按月存的那几张利润表
    const lmStart = prevMonthStart(t);
    const lm2Start = prevMonthStart(lmStart);
    S.ranges = {
      rt: { start: t, end: t, label: '今日实时' },
      d1: { start: newest, end: newest, label: oneLabel },
      d3: { start: addDays(newest, -2), end: newest, label: '近3天' },
      d7: { start: addDays(newest, -6), end: newest, label: '近7天' },
      d30: { start: addDays(newest, -29), end: newest, label: '近30天' },
      mtd: { start: monthStartOf(newest), end: newest, label: '本月' },
      lm: { start: lmStart, end: monthEndOf(lmStart), label: '上月' },
      lm2: { start: lm2Start, end: monthEndOf(lm2Start), label: '上上月' },
    };
    if (!S.viewRanges.profit) S.viewRanges.profit = 'mtd';
    if (!S.viewRanges.activity) S.viewRanges.activity = 'rt';
    // 默认区间：概览/广告用近 7 天（一天的数据看不出趋势）；价格页默认**今天**
    // （看价就是要看此刻的到手价）；活动用今日实时；利润按自然月
    const DEF = { home: 'd7', ads: 'd7', price: 'rt', profit: 'mtd', activity: 'rt' };
    Object.keys(DEF).forEach((v) => {
      if (!S.viewRanges[v]) S.viewRanges[v] = DEF[v];
    });
    renderChips();
  }

  function renderChips() {
    const box = $('#rangeChips');
    if (S.view === 'orders') {
      const o = S.orders;
      const labels = [['cutoff', '24h 截单'], ['yesterday', '昨日截单'], ['natural', '今天自然日'], ['week', '近7天'], ['month', '近30天'],
        ['custom', o.preset === 'custom' && o.range ? md(o.range.start) + '~' + md(o.range.end) : '自选日期']];
      box.innerHTML = labels.map(([key, label]) =>
        '<button class="chip' + (o.preset === key ? ' on' : '') +
        '" type="button" data-order-range="' + key + '">' + esc(label) + '</button>').join('');
      return;
    }
    if (S.view === 'price' && S.priceTab === 'compete') {
      const mc = S.mc;
      const meta = (mc.overview && mc.overview.meta) || {};
      const poolLab = meta.accountLabel ? short(meta.accountLabel, 6) : '换池';
      const dayLab = meta.day ? md(meta.day) : '快照';
      const running = mc.job && mc.job.running;
      box.innerHTML =
        '<button class="chip' + (mc.sub === 'own' ? ' on' : '') + '" type="button" data-mc-sub="own">我的SKU</button>' +
        '<button class="chip' + (mc.sub === 'pool' ? ' on' : '') + '" type="button" data-mc-sub="pool">全池榜单</button>' +
        '<button class="chip" type="button" data-mc-act="pick-pool">' + esc(poolLab + '·' + dayLab) + '</button>' +
        '<button class="chip" type="button" data-mc-act="run-fetch">' + (running ? '抓取中…' : '拉取') + '</button>';
      return;
    }
    const keys = CHIP_SETS[S.view] || CHIP_SETS.home;
    const cur = S.viewRanges[S.view];
    box.innerHTML = keys.map((k) => {
      const r = S.ranges[k];
      // rt 在活动页叫「今日实时」（团长实时是当天抓的），在价格页叫「今天」
      // （价格就是要看此刻的到手价）
      let label = k === 'custom' ? '自定义区间' : (r ? r.label : k);
      if (k === 'rt' && S.view !== 'activity') label = '今天';
      const on = k === cur ? ' on' : '';
      return '<button class="chip' + on + '" type="button" data-range="' + k + '">' +
        esc(label) + '</button>';
    }).join('');
  }

  function curRange() {
    const key = S.viewRanges[S.view] || 'd7';
    if (key === 'custom' && S.custom) return S.custom;
    return S.ranges[key] || S.ranges.d7;
  }

  /* ------------------------------------------------------------------ 顶栏 */
  function renderAccountLabel() {
    if (S.view === 'orders') {
      const o = S.orders;
      const a = o.accounts.find((x) => x.key === o.account);
      $('#acctLabel').textContent = a ? a.label : 'POP 店';
      return;
    }
    if (S.account === 'all') { $('#acctLabel').textContent = '全部账号'; return; }
    const a = ((S.meta && S.meta.accounts) || []).filter((x) => x.key === S.account)[0];
    $('#acctLabel').textContent = a ? a.label : S.account;
  }

  /* ------------------------------------------------------------------ 排序
   * 每个列表要能按不同口径排，且方向要符合「先看该处理的」：
   *   利润 —— 亏钱的排前面（净利降序把亏损 SKU 埋在最后一屏）
   *   价格 —— 跌得最狠的排前面（降价是最该马上看的）
   * 用 {field, dir} 描述方向，比用字段名硬编码排序方向省事。
   */
  const SORTERS = {
    'ads:cost': { field: 'cost', dir: -1, label: '按花费' },
    'ads:roi': { field: 'roi', dir: -1, label: '按 ROI' },
    'ads:ord': { field: 'ord', dir: -1, label: '按订单' },
    'profit:net': { field: 'net', dir: -1, label: '按净利' },
    // 只看亏损时按亏得最狠的排前面（净利升序：-112 在 -1 前面）
    'profit:loss': { field: 'net', dir: 1, label: '只看亏损' },
    'profit:netRate': { field: 'netRate', dir: -1, label: '按净利率' },
    'profit:qty': { field: 'qty', dir: -1, label: '按销量' },
    'profit:jztCost': { field: 'jztCost', dir: -1, label: '按花费' },
    'price:amt': { field: 'amt', dir: -1, label: '按成交额' },
    'price:drop': { field: 'changeDodPct', dir: 1, label: '按跌幅' },
    'price:rise': { field: 'changeDodPct', dir: -1, label: '按涨幅' },
    'price:priceLatest': { field: 'priceLatest', dir: -1, label: '按价格' },
    'price:swingPct': { field: 'swingPct', dir: -1, label: '按波动' },
    // 活动页 SKU 效果：下单口径与完成口径分开排，别混着看
    'act:fiOrderCnt': { field: 'fiOrderCnt', dir: -1, label: '按成交件数' },
    'act:orderCnt': { field: 'orderCnt', dir: -1, label: '按下单量' },
    'act:fiGmv': { field: 'fiGmv', dir: -1, label: '按完成金额' },
    'act:orderGmv': { field: 'orderGmv', dir: -1, label: '按下单金额' },
    'act:clicks': { field: 'clicks', dir: -1, label: '按点击' },
    // 常规推广 SKU 明细
    'reg:gmv': { field: 'gmv', dir: -1, label: '按下单金额' },
    'reg:orders': { field: 'orders', dir: -1, label: '按下单量' },
    'reg:fee': { field: 'fee', dir: -1, label: '按预估佣金' },
    'reg:clicks': { field: 'clicks', dir: -1, label: '按点击' },
  };

  function sortRows(rows, key) {
    const sp = SORTERS[key] || SORTERS['ads:cost'];
    const f = sp.field, d = sp.dir;
    return rows.slice().sort((x, y) => {
      const a = num(x[f]), b = num(y[f]);
      if (a == null && b == null) return 0;
      if (a == null) return 1;
      if (b == null) return -1;
      return (a - b) * d;
    });
  }

  function sortChip(key, label) {
    return '<button class="chip' + (S.sort[key.split(':')[0]] === key.split(':')[1] ? ' on' : '') +
      '" data-sort="' + key + '">' + label + '</button>';
  }

  // 右下角那组数：大数是 ROI，小字是成交额。
  // 之前写成「ROI 68,765」——标签写着 ROI、值却是成交额，看着就像写反了。
  function roiCell(roi, amt, cls) {
    return '<div class="m"><div class="mv">' +
      '<i class="ml">ROI</i>' + (num(roi) || 0).toFixed(2) + '</div>' +
      '<div class="ms">成交 ' + kMoney(amt) + '</div></div>';
  }

  // 保本线徽标：ROI 低于保本 = 花钱买亏，高于放量线 = 可以加投。
  // 没有保本线，ROI 4.88 这个数字本身说明不了任何事。
  function beBadge(roi, be, grow) {
    if (!be) return '';
    const r = num(roi) || 0;
    if (r < be) {
      return '<span class="tag red">低于保本 ' + be + '</span>';
    }
    if (grow && r >= grow) {
      return '<span class="tag green">可放量 ' + grow + '+</span>';
    }
    return '<span class="tag grey">保本 ' + be + '</span>';
  }

  /* ------------------------------------------------------------------ 渲染 */
  function kpi(label, value, delta, extra) {
    return '<div class="kpi"><div class="k">' + esc(label) + '</div><div class="v">' +
      value + '</div>' + (delta !== undefined ? delta : '') +
      (extra ? '<div class="d flat">' + extra + '</div>' : '') + '</div>';
  }

  function skeleton(n) {
    let h = '<div class="kpis">';
    for (let i = 0; i < (n || 4); i++) h += '<div class="sk kpi"></div>';
    return h + '</div>';
  }

  // 区间条：把「这页数据到底是哪一段」摆到最上面。
  // 利润页会命中历史缓存，顶部 chips 选的区间和实际看到的数据经常不是一段。
  function errBox(msg, retry) {    return '<div class="card"><div class="empty err"><div class="ic">⚠</div>' +
      '<div class="t">加载失败</div><div class="s">' + esc(msg) + '</div>' +
      (retry ? '<button class="btn" type="button" data-act="retry">重试</button>' : '') +
      '</div></div>';
  }

  function emptyBox(title, desc, action) {
    return '<div class="card"><div class="empty"><div class="ic">◔</div>' +
      '<div class="t">' + esc(title) + '</div><div class="s">' + desc + '</div>' +
      (action || '') + '</div></div>';
  }

  /* ------------------------------------------------------------------ 概览 */
  function renderHome(d) {
    const a = d.ads || {};
    const dl = d.delta || {};
    let h = installHint();

    // 实时（活动页的今日实时；广告没有实时口径就不显示）
    const act = d.activity || {};
    if (act.available) {
      h += '<div class="live"><i class="pulse"></i><div><div class="t">团长活动今日实时</div>' +
        '<div class="s">' + (act.orders || 0) + ' 单 · ' + (act.leaders || 0) + ' 个团长</div></div>' +
        '<div class="s">' + esc((act.fetchedAt || '').replace('T', ' ').slice(5, 16)) + ' 更新</div></div>';
    }

    // 主 KPI
    h += '<div class="kpis k4">';
    h += kpi('广告花费', yuan(a.cost), deltaHtml(dl.cost, true));
    h += kpi('广告成交额', yuan(a.amt), deltaHtml(dl.amt));
    h += kpi('投产比 ROI', (num(a.roi) || 0).toFixed(2), deltaHtml(dl.roi),
      a.breakeven ? '保本 ' + a.breakeven + ' · 放量 ' + (a.growLine || '—') : '');
    h += kpi('广告订单', kMoney(a.ord), deltaHtml(dl.ord));
    h += '</div>';

    // 保本线是 ROI 的参照：低于保本 = 整体在花钱买亏
    if (a.breakeven) {
      const r = num(a.roi) || 0;
      const below = r < a.breakeven;
      h += '<div class="verdict' + (below ? ' bad' : (a.growLine && r >= a.growLine ? ' good' : '')) + '">' +
        '<div class="v-t">' + (below ? '低于保本线' : (a.growLine && r >= a.growLine ? '达到放量线' : '在保本线之上')) + '</div>' +
        '<div class="v-d">本期 ROI <b>' + r.toFixed(2) + '</b> · 保本线 <b>' + a.breakeven +
        '</b> · 放量线 <b>' + (a.growLine || '—') + '</b> · 加权毛利率 ' +
        (num(a.margin) == null ? '—' : pctPlain(a.margin * 100, 1)) + '</div></div>';
    }

    // 趋势
    h += '<div class="card"><div class="card-h"><h3>逐日走势</h3><span class="sub">' +
      esc(md(d.range.start)) + ' ~ ' + esc(md(d.range.end)) + '</span></div>' +
      '<div class="card-b">' + trendChart(d.daily) + '</div></div>';

    // 预警
    if ((d.alerts || []).length) {
      h += '<div class="sec-title">待处理</div><div class="alerts">';
      d.alerts.forEach((al) => {
        h += '<div class="alert ' + al.level + '" data-tab="' + esc(al.tab) + '">' +
          '<i class="dot"></i><div><div class="t">' + esc(al.title) + '</div>' +
          '<div class="s">' + esc(al.desc) + '</div></div>' +
          '<div class="go"><svg viewBox="0 0 24 24" width="16" height="16"><path d="M9 5l7 7-7 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></div>' +
          '</div>';
      });
      h += '</div>';
    }

    // 三个摘要
    const pr = d.profit || {};
    const pc = d.price || {};
    h += '<div class="sec-title">本期速览</div><div class="kpis k3">';
    h += '<div class="kpi" data-tab="profit"><div class="k">净利</div><div class="v">' +
      (pr.available ? yuan(pr.net) : '—') + '</div><div class="d flat">' +
      (pr.available ? '全部商品 · 净利率 ' + pctPlain(pr.netRate, 1) +
        (pr.range ? ' · ' + md(pr.range.start) : '') : '暂无缓存') + '</div></div>';
    h += '<div class="kpi" data-tab="price"><div class="k">前台价</div><div class="v">' +
      (pc.available ? (num(pc.up) + '/' + num(pc.down)) : '—') + '</div><div class="d flat">' +
      (pc.available ? '涨 / 跌 SKU 数' : '暂无数据') + '</div></div>';
    h += '<div class="kpi" data-tab="activity"><div class="k">团长活动</div><div class="v">' +
      (act.available ? (act.endingSoon || 0) : '—') + '</div><div class="d flat">' +
      (act.available ? '3 天内到期' : '暂无数据') + '</div></div>';
    h += '</div>';

    // 竞品销量快捷入口
    const cp = d.compete || {};
    if (cp.available) {
      h += '<button class="mc-sumcard" type="button" data-mc-jump="" style="margin-top:11px">' +
        '<div class="sc-ico"><svg viewBox="0 0 24 24" aria-hidden="true">' +
        '<path d="M4 19V5m0 14h16M8 14l3-4 3.5 3L19 7" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg></div>' +
        '<div class="sc-mid">' +
        '<div class="sc-t">竞品销量 · 收品池对标</div>' +
        '<div class="sc-s">池 ' + kMoney(cp.total) + ' SKU · 本店在池 ' + kMoney(cp.ownInPool) +
        ' · 快照 ' + esc(md(cp.day)) + '</div>' +
        '</div>' +
        '<div class="sc-r"><b>' + money(cp.sales7d) + '</b><span>7日总销量</span></div>' +
        '</button>';
    }

    // 账号明细
    if ((a.accounts || []).length > 1) {
      h += '<div class="card"><div class="card-h"><h3>账号对比</h3></div><div class="list">';
      a.accounts.forEach((acc) => {
        h += '<div class="row" style="cursor:default"><div class="grow"><div class="t">' +
          esc(acc.label) + '</div><div class="s">花费 ' + kMoney(acc.cost) + ' · 订单 ' +
          kMoney(acc.ord) + '</div></div>' + roiCell(acc.roi, acc.amt) + '</div>';
      });
      h += '</div></div>';
    }

    // 全站营销（独立口径，单独标注）
    const swa = a.swa || {};
    if (swa.available && num(swa.cost)) {
      h += '<div class="card"><div class="card-h"><h3>全站营销</h3>' +
        '<span class="sub">独立口径 · 不与上方相加</span></div><div class="card-b">' +
        '<div class="kpis k3">' +
        kpi('花费', yuan(swa.cost)) + kpi('成交额', yuan(swa.amt)) +
        kpi('投产比', (num(swa.roi) || 0).toFixed(2)) + '</div></div></div>';
    }

    const note = '数据口径与桌面端报表一致（京准通概览-计划按天聚合）。' +
      '区间 ' + d.range.start + ' ~ ' + d.range.end + '。';
    h += '<p class="note">' + esc(note) +
      ' <span style="opacity:.7">版本 ' + esc(BUILD) + '</span></p>';
    $('#homeWrap').innerHTML = h;
  }

  /* ------------------------------------------------------------------ 广告 */
  function renderAds(d) {
    const a = d.totals || {}, dl = d.delta || {};
    let h = '';

    h += '<div class="kpis">';
    h += kpi('花费', yuan(a.cost), deltaHtml(dl.cost, true));
    h += kpi('成交额', yuan(a.amt), deltaHtml(dl.amt));
    h += kpi('ROI', (num(a.roi) || 0).toFixed(2), deltaHtml(dl.roi),
      a.breakeven ? '保本 ' + a.breakeven + ' · 放量 ' + (a.growLine || '—') : '');
    h += kpi('订单', kMoney(a.ord), deltaHtml(dl.ord));
    h += kpi('点击', kMoney(a.clk), deltaHtml(dl.clk));
    h += kpi('展现', kMoney(a.imp), deltaHtml(dl.imp));
    h += kpi('点击率', pctPlain(a.ctr, 2), deltaHtml(dl.ctr));
    h += kpi('转化率', pctPlain(a.cvr, 2), deltaHtml(dl.cvr));
    h += kpi('平均点击单价', '¥' + (num(a.cpc) || 0).toFixed(2), deltaHtml(dl.cpc, true));
    h += kpi('客单价', '¥' + (num(a.aov) || 0).toFixed(2), deltaHtml(dl.aov));
    h += kpi('加购率', pctPlain(a.cartRate, 1));
    h += kpi('单笔成本', '¥' + (num(a.cpa) || 0).toFixed(2));
    h += '</div>';

    if (a.breakeven) {
      const r = num(a.roi) || 0;
      const below = r < a.breakeven;
      h += '<div class="verdict' + (below ? ' bad' : (a.growLine && r >= a.growLine ? ' good' : '')) + '">' +
        '<div class="v-t">' + (below ? 'ROI 低于保本线，这一篮广告在花钱买亏'
          : (a.growLine && r >= a.growLine ? 'ROI 已过放量线，可以加投' : 'ROI 在保本线之上')) + '</div>' +
        '<div class="v-d">ROI <b>' + r.toFixed(2) + '</b> · 保本线 <b>' + a.breakeven +
        '</b> · 放量线 <b>' + (a.growLine || '—') + '</b> · 加权毛利率 ' +
        (num(a.margin) == null ? '—' : pctPlain(a.margin * 100, 1)) + '</div></div>';
    }

    h += '<div class="card"><div class="card-h"><h3>逐日走势</h3><span class="sub">' +
      esc(md(d.range.start)) + ' ~ ' + esc(md(d.range.end)) + '</span></div>' +
      '<div class="card-b">' + trendChart(d.daily) + '</div></div>';

    if ((a.accounts || []).length > 1) {
      h += '<div class="card"><div class="card-h"><h3>账号对比</h3></div><div class="list">';
      a.accounts.forEach((acc) => {
        h += '<div class="row" style="cursor:default"><div class="grow"><div class="t">' +
          esc(acc.label) + '</div><div class="s">' + (acc.days || 0) + ' 天 · 花费 ' +
          kMoney(acc.cost) + '</div></div>' + roiCell(acc.roi, acc.amt) + '</div>';
      });
      h += '</div></div>';
    }

    const swa = a.swa || {};
    if (swa.available && num(swa.cost)) {
      h += '<div class="card"><div class="card-h"><h3>全站营销</h3>' +
        '<span class="sub">独立口径 · SPU 级</span></div><div class="card-b">' +
        '<div class="kpis k3">' + kpi('花费', yuan(swa.cost)) +
        kpi('成交额', yuan(swa.amt)) + kpi('投产比', (num(swa.roi) || 0).toFixed(2)) +
        '</div></div></div>';
    }

    // 计划榜 / SKU 榜
    h += '<div class="sec-title">计划效果</div>';
    h += '<div class="sortbar">' +
      sortChip('ads:cost', '按花费') + sortChip('ads:roi', '按 ROI') +
      sortChip('ads:ord', '按订单') + '</div>';
    const plans = sortRows(d.plans || [], 'ads:' + S.sort.ads);
    if (!plans.length) {
      h += '<div class="card"><div class="empty"><div class="s">该区间没有计划数据</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="plans">';
      plans.forEach((p, i) => {
        const roi = num(p.roi) || 0;
        const cls = roi >= 5 ? 'green' : roi >= 2 ? 'amber' : 'red';
        h += '<div class="row" style="cursor:default"><div class="idx' + (i < 3 ? ' top' : '') + '">' +
          (i + 1) + '</div><div class="grow"><div class="t">' + esc(short(p.name, 22)) + '</div>' +
          '<div class="s">花费 ' + kMoney(p.cost) + ' · 订单 ' + kMoney(p.ord) +
          ' · 转化 ' + pctPlain(p.cvr, 1) + '</div></div>' +
          roiCell(p.roi, p.amt) + '</div>';
      });
      h += '</div></div>';
    }

    h += '<div class="sec-title">商品效果</div>';
    const skus = sortRows(d.skus || [], 'ads:' + S.sort.ads);
    if (!skus.length) {
      h += '<div class="card"><div class="empty"><div class="s">该区间没有商品数据</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="skus">';
      skus.forEach((s, i) => {
        h += '<div class="row" style="cursor:default"><div class="idx' + (i < 3 ? ' top' : '') + '">' +
          (i + 1) + '</div><div class="grow"><div class="t">' +
          esc(s.shortName || s.name || s.skuId) + '</div>' +
          '<div class="s">' + esc(s.skuId) + ' · 花费 ' + kMoney(s.cost) +
          ' · 订单 ' + kMoney(s.ord) + '</div>' +
          '<div class="badgeRow">' + beBadge(s.roi, s.breakeven, s.growLine) +
          (s.grossPerOrder != null ? '<span class="tag teal">单均毛利¥' +
            num(s.grossPerOrder).toFixed(2) + '</span>' : '') + '</div>' +
          '</div>' + roiCell(s.roi, s.amt) + '</div>';
      });
      h += '</div></div>';
    }
    $('#adsWrap').innerHTML = h;
  }

  /* ------------------------------------------------------------------ 利润 */
  function renderProfit(d) {
    let h = '';
    const want = curRange();
    const wantTxt = esc(md(want.start)) + ' ~ ' + esc(md(want.end));

    if (d.needRun) {
      const spans = ((S.meta && S.meta.profitSpans) || []).slice(-6).reverse();
      let alt = '';
      if (spans.length) {
        alt = '<div class="divider"></div><div class="card-b"><div class="mini-table">' +
          '<div style="font-size:11.5px;color:var(--muted2);margin-bottom:6px">已有缓存的区间（点一下直接看）</div>';
        spans.forEach((sp) => {
          alt += '<div class="r" data-profit-range="' + sp[0] + '_' + sp[1] + '">' +
            '<span class="k">可查看</span><span class="v">' + md(sp[0]) + ' ~ ' + md(sp[1]) +
            '</span><span style="color:var(--primary);margin-left:8px">›</span></div>';
        });
        alt += '</div></div>';
      }
      h += '<div class="rangebar warn"><span class="rk">所选区间</span>' +
        '<span class="rv">' + wantTxt + '</span><span class="rn">这一段还没有利润缓存</span></div>';
      h += '<div class="card"><div class="empty"><div class="ic">◷</div>' +
        '<div class="t">这个区间还没有利润结果</div>' +
        '<div class="s">月度利润需要抓商智成交并按 SKU 合并算成本，' +
        '会启动浏览器跑一次（几分钟）。确定要现在算吗？</div>' +
        '<button class="btn" type="button" data-act="run-profit">计算 ' +
        esc(md(want.start)) + ' ~ ' + esc(md(want.end)) + ' 的利润</button>' +
        '</div>' + alt + '</div>';
      $('#profitWrap').innerHTML = h;
      return;
    }

    const t = d.totals || {};
    const actual = d.range || {};
    const partial = d.partial;
    const scAll = d.scope !== 'spend';
    h += '<div class="segbar">' +
      '<button class="seg' + (scAll ? ' on' : '') + '" type="button" data-profit-scope="all">全部商品</button>' +
      '<button class="seg' + (!scAll ? ' on' : '') + '" type="button" data-profit-scope="spend">仅投放 SKU</button>' +
      '</div>';
    h += '<div class="rangebar' + (partial ? ' warn' : '') + '">' +
      '<span class="rk">数据区间</span>' +
      '<span class="rv">' + esc(md(actual.start)) + ' ~ ' + esc(md(actual.end)) + '</span>' +
      (partial ? '<span class="rn">与所选区间不同</span>' : '') +
      (d.stitched ? '<span class="rn">由 ' + (d.pieces || []).length + ' 段缓存拼接</span>' : '') +
      '</div>';
    h += '<div class="kpis k3">';
    h += kpi('净利', yuan(t.net));
    h += kpi('净利率', pctPlain(t.netRate, 1));
    h += kpi('毛利', yuan(t.gross));
    h += kpi('京准通花费', yuan(t.jztCost));
    h += kpi('CPS 花费', yuan(t.cpsCost));
    h += kpi('成交件数', kMoney(t.qty));
    h += '</div>';
    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">商智成交金额</span><span class="v">' + kMoney(t.szAmt) + '</span></div>' +
      '<div class="r"><span class="k">到手金额</span><span class="v">' + kMoney(t.arrival) + '</span></div>' +
      '<div class="r"><span class="k">SKU 数</span><span class="v">' + kMoney(t.skuCount) + '</span></div>' +
      (num(t.noSupply) ? '<div class="r"><span class="k">缺成本</span><span class="v" style="color:var(--amber)">' +
        kMoney(t.noSupply) + ' 个</span></div>' : '') +
      '<div class="r"><span class="k">缓存时间</span><span class="v">' + esc(d.savedAt || '—') + '</span></div>' +
      '</div></div></div>';
    h += '<p class="note" style="padding:0 2px 10px">' +
      (scAll
        ? '全部商品：本账号商智全部有成交的商品（含未投放）+ 本账号有京准通/CPS 花费的 SKU，成交件数 = 商智全店合计。'
        : '仅投放 SKU：只列本账号京准通有投放的商品，商智有成交但本账号没投的不显示。') +
      (num(t.noSupply) ? ' 缺成本 ' + kMoney(t.noSupply) + ' 个：有成交但 ERP 查不到有效到手结算价的 SKU' +
        '（到手金额留空、毛利按全店口径估算）。' : '') +
      '</p>';

    h += '<div class="sec-title">SKU 净利</div><div class="sortbar">' +
      sortChip('profit:net', '按净利') + sortChip('profit:netRate', '按净利率') +
      sortChip('profit:qty', '按销量') + sortChip('profit:jztCost', '按花费') +
      '<button class="chip' + (S.sort.profit === 'loss' ? ' on' : '') +
      '" data-sort="profit:loss">只看亏损</button>' +
      '</div>';

    // 搜索：商品名 / 类目 / SKU 号都能命中
    h += '<div class="searchbar">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16.5 16.5 21 21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>' +
      '<input type="search" id="profitSearch" placeholder="搜商品名 / 类目 / SKU 号" value="' +
      esc(S.q.profit) + '" autocomplete="off">' +
      (S.q.profit ? '<button class="ib-x" type="button" data-act="clear-profit-search" aria-label="清除">×</button>' : '') +
      '</div>';

    // 净利降序会把亏损 SKU 压在最后一屏（手机要划一万多像素），
    // 「只看亏损」一按就把该处理的顶到最前面。
    const all = d.rows || [];
    const lossRows = all.filter((r) => (num(r.net) || 0) < 0);
    const lossSum = lossRows.reduce((a, r) => a + (num(r.net) || 0), 0);
    if (lossRows.length) {
      h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
        '<div class="r"><span class="k">亏损 SKU</span><span class="v" style="color:var(--red)">' +
        lossRows.length + ' 个</span></div>' +
        '<div class="r"><span class="k">合计净利</span><span class="v" style="color:var(--red)">' +
        kMoney(lossSum) + '</span></div>' +
        '</div></div></div>';
    }
    // 搜索过滤在前端做，不再打接口
    const q = S.q.profit;
    const pool = S.sort.profit === 'loss' ? lossRows : all;
    const hits = pool.filter((r) => profitMatches(r, q));
    const rows = sortRows(hits, S.sort.profit === 'loss' ? 'profit:loss' : 'profit:' + S.sort.profit);
    if (q) {
      h += '<p class="searchnote">匹配 ' + hits.length + ' / ' + pool.length + ' 个 SKU</p>';
    }
    if (!rows.length) {
      h += '<div class="card"><div class="empty"><div class="s">' +
        (q ? '没有匹配「' + esc(q) + '」的 SKU' : '没有明细') +
        '</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="profit">';
      rows.forEach((r, i) => {
        const net = num(r.net) || 0;
        const rate = num(r.netRate);
        const cls = net < 0 ? 'dn' : '';
        h += '<div class="row" data-profit-row="' + esc(r.skuId) + '">' +
          '<div class="idx' + (i < 3 ? ' top' : '') + '">' + (i + 1) + '</div>' +
          '<div class="grow"><div class="t">' + esc(short(r.itemName, 20)) + '</div>' +
          '<div class="s">' + esc(r.category || '未分类') + ' · ' + kMoney(r.qty) + ' 件 · 毛利/件 ' +
          (num(r.grossPerOrder) == null ? '—' : '¥' + num(r.grossPerOrder).toFixed(2)) + '</div></div>' +
          '<div class="m"><div class="mv ' + cls + '">' + kMoney(net) + '</div>' +
          '<div class="ms">净利率 ' + (rate == null ? '—' : pctPlain(rate, 1)) + '</div></div></div>';
      });
      h += '</div></div>';
      if (d.truncated) h += '<p class="note">仅显示前 ' + (d.rows || []).length +
        ' 行，完整明细在桌面端「月度利润」页查看。</p>';
    }
    $('#profitWrap').innerHTML = h;
  }

  /* ------------------------------------------------------------------ 价格 */
  function priceBadges(r) {
    // 供货价 / 优惠券 / 秒杀 —— 手机上一眼要能判断「这个价还赚不赚、要不要调」
    // 这里只摆**事实**：供货价（扣点前采购额）、券、秒杀。
    // 真实毛利要把运费/包材/平台费都算进去，那个数在「广告」页的 SKU 行上
    // （带保本线），别在这儿用「前台价 - 供货价」凑一个会误导人的毛利率。
    const b = [];
    const supply = num(r.supplyGross);
    // 采购价保留 2 位小数（桌面端 money() 同口径）：供货价常是 21.35 这种，
    // 四舍五入成 21 会让人以为比实际便宜/贵了一块多
    if (supply != null) b.push({ cls: 'grey', text: '供货¥' + supply.toFixed(2) });
    if (r.coupon) b.push({ cls: 'amber', text: '券 ' + String(r.coupon).slice(0, 10) });
    const sec = r.unionSeckill || {};
    const psec = r.probeSeckill || {};
    const secOn = sec.on || psec.on;
    if (secOn) {
      const sp = num(sec.price != null ? sec.price : psec.price);
      b.push({ cls: 'red', text: '秒杀' + (sp != null ? '¥' + sp.toFixed(2) : '') });
    }
    return b;
  }

  function priceMatches(r, q) {
    if (!q) return true;
    const hay = [r.name, r.shortName, r.skuId, r.itemName].join(' ').toLowerCase();
    return hay.indexOf(q.toLowerCase()) >= 0;
  }

  // 利润页搜索：商品名 / 类目 / SKU 号
  function profitMatches(r, q) {
    if (!q) return true;
    const hay = [r.itemName, r.category, r.skuId].join(' ').toLowerCase();
    return hay.indexOf(q.toLowerCase()) >= 0;
  }

  function priceTabBar() {
    return '<div class="segbar">' +
      '<button class="seg' + (S.priceTab === 'price' ? ' on' : '') + '" type="button" data-price-tab="price">SKU 前台价</button>' +
      '<button class="seg' + (S.priceTab === 'compete' ? ' on' : '') + '" type="button" data-price-tab="compete">竞品销量</button>' +
      '</div>';
  }

  function renderPrice(d) {
    let h = priceTabBar();
    const s = d.summary || {};
    h += '<div class="kpis k4">';
    h += kpi('在售 SKU', kMoney(s.skuCount));
    h += kpi('均价', '¥' + (num((d.totals || {}).avgPrice) == null ? '—' : num((d.totals || {}).avgPrice).toFixed(2)));
    h += kpi('今日上涨', kMoney(s.up));
    h += kpi('今日下跌', kMoney(s.down));
    h += '</div>';

    if (d.fallback) {
      const why = d.fallback.requested === todayStr()
        ? '今天的实时价格还没生成（每天 08:00 后自动抓取）'
        : '这一天的商智商品明细还没出数（每天早上 08:00 后自动补抓）';
      const shown = md(d.fallback.shown);
      const span = d.start !== d.end
        ? '近 ' + (d.days || []).length + ' 天（最近有价 ' + shown + '）'
        : '最近有数据的一天 ' + shown;
      h += '<p class="note">' + why + '，先显示' + esc(span) + '。</p>';
    }

    const u = d.union || {}, p = d.probe || {};
    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">商品页实测</span><span class="v">' +
      (p.available ? p.count + ' 个 SKU' : '—') + '</span></div>' +
      '<div class="r"><span class="k">联盟券后</span><span class="v">' +
      (u.available ? u.count + ' 个 SKU' : '—') + '</span></div>' +
      '<div class="r"><span class="k">更新于</span><span class="v">' +
      esc(((p.updatedAt || u.updatedAt || '') + '').replace('T', ' ').slice(5, 16)) + '</span></div>' +
      '</div></div></div>';

    // 搜索：名称 / 短名 / SKU 号都能命中
    h += '<div class="searchbar">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16.5 16.5 21 21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>' +
      '<input type="search" id="priceSearch" placeholder="搜商品名 / SKU 号" value="' +
      esc(S.q.price) + '" autocomplete="off">' +
      (S.q.price ? '<button class="ib-x" type="button" data-act="clear-search" aria-label="清除">×</button>' : '') +
      '</div>';

    h += '<div class="sec-title">SKU 前台价</div>' +
      '<div class="sortbar">' +
      '<span class="rtag" style="align-self:center;margin-right:2px">' +
      esc(md(d.start)) + ' ~ ' + esc(md(d.end)) + '</span>' +
      sortChip('price:amt', '按成交额') +
      sortChip('price:drop', '按跌幅') + sortChip('price:rise', '按涨幅') +
      sortChip('price:priceLatest', '按价格') + sortChip('price:swingPct', '按波动') +
      '</div>';

    const all = d.rows || [];
    const hits = all.filter((r) => priceMatches(r, S.q.price));
    const rows = sortRows(hits, 'price:' + S.sort.price);
    if (S.q.price) {
      h += '<p class="searchnote">匹配 ' + hits.length + ' / ' + all.length + ' 个 SKU</p>';
    }
    if (!rows.length) {
      h += '<div class="card"><div class="empty"><div class="s">' +
        (S.q.price ? '没有匹配「' + esc(S.q.price) + '」的 SKU' : '该区间没有价格数据') +
        '</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="price">';
      rows.forEach((r) => {
        const ch = num(r.changeDodPct);
        const cls = ch == null ? 'flat' : ch > 0.5 ? 'up' : ch < -0.5 ? 'dn' : 'flat';
        const sp = sparkSVG(r.spark, 58, 20, cls);
        const badges = priceBadges(r);
        // 主价用**真实到手价**（与桌面端 realPriceOf 同优先级）：
        // 联盟含券到手价 > 商品页实测价 > 商智成交均价。
        // 只报商智均价会看不出实际到手多少（券后差几元很常见）。
        const real = num(r.realPrice);
        const latest = num(r.priceLatest);
        const srcTag = r.priceSource === 'union'
          ? '<span class="tag amber">到手价</span>'
          : (r.priceSource === 'probe' ? '<span class="tag teal">商品页</span>' : '');
        const szNote = (r.priceSource !== 'sz' && latest != null && real != null
          && Math.abs(real - latest) > 0.15)
          ? '<span class="tag grey">商智¥' + latest.toFixed(2) + '</span>' : '';
        h += '<div class="row" data-price-row="' + esc(r.skuId) + '">' +
          (r.img ? '<img class="thumb" loading="lazy" referrerpolicy="no-referrer" src="' + esc(r.img) + '" alt="">' : '') +
          '<div class="grow"><div class="t">' + esc(r.shortName || r.name) + '</div>' +
          '<div class="s">' + esc(r.skuId) + ' · 均价 ' +
          (num(r.priceAvg) == null ? '—' : '¥' + num(r.priceAvg).toFixed(2)) + '</div>' +
          ((badges.length || srcTag || szNote) ? '<div class="badgeRow">' +
            (srcTag ? srcTag : '') + szNote + badges.map((b) =>
            '<span class="tag ' + b.cls + '">' + esc(b.text) + '</span>').join('') +
            '</div>' : '') +
          '</div>' +
          (sp ? '<div style="flex:none;width:58px">' + sp + '</div>' : '') +
          '<div class="m"><div class="mv ' + (cls === 'flat' ? '' : cls) + '">' +
          (real == null ? '—' : '¥' + real.toFixed(2)) + '</div>' +
          '<div class="ms">' + (ch == null ? '—' : pct(ch)) + '</div></div></div>';
      });
      h += '</div></div>';
      if (d.truncated) h += '<p class="note">仅显示前 ' + (d.rows || []).length +
        ' 行，完整明细在桌面端「SKU前台价」页查看。</p>';
    }
    $('#priceWrap').innerHTML = h;
  }

  /* ------------------------------------------------------------------ 竞品销量 */
  function mcSpec(g) {
    const n = num(g);
    if (!n || n <= 0) return '—';
    if (n >= 500 && n % 250 === 0) return (n / 500) + '斤';
    if (n >= 1000 && n % 100 === 0) return (n / 1000) + 'kg';
    return Math.round(n) + 'g';
  }
  function mcMoney(v, dec) {
    const n = num(v);
    if (n == null || n <= 0 || n >= 999999) return '—';
    return '¥' + n.toFixed(dec == null ? 2 : dec);
  }
  function mcDays(d) {
    const n = num(d);
    if (n == null || n < 0) return '—';
    return n > 999 ? '999+天' : (n.toFixed(n >= 100 ? 0 : 1) + '天');
  }
  function mcDelta(v) {
    const n = num(v);
    if (n == null) return '';
    if (n > 0) return '<span class="mc-delta up">+' + kMoney(n) + '</span>';
    if (n < 0) return '<span class="mc-delta dn">' + kMoney(n) + '</span>';
    return '<span class="mc-delta flat">0</span>';
  }
  function mcJdUrl(sid) {
    return 'https://item.jd.com/' + encodeURIComponent(String(sid || '')) + '.html';
  }
  function mcThumb(src, cls) {
    if (!src) return '<div class="' + cls + '" style="display:grid;place-items:center;font-size:10px;color:var(--muted2)">无图</div>';
    return '<img class="' + cls + '" loading="lazy" referrerpolicy="no-referrer" src="' + esc(src) + '" alt="">';
  }
  function mcMultiMatch(hay, q) {
    const s = String(q || '').trim().toLowerCase();
    if (!s) return true;
    const h = String(hay || '').toLowerCase();
    const orG = s.split(/[；;]+/).map((x) => x.trim()).filter(Boolean);
    if (!orG.length) return true;
    return orG.some((g) => g.split(/[：:\s]+/).map((x) => x.trim()).filter(Boolean).every((t) => h.indexOf(t) >= 0));
  }

  // 自绘 SVG 横向条形图（TOP 8 竞品 + 本店 SKU）
  function competeBarSVG(bars) {
    if (!bars || !bars.length) return '<div class="empty"><div class="s">暂无销量对比数据</div></div>';
    const W = 340, rowH = 26, padT = 8, padB = 8, labelW = 116, rightW = 54;
    const H = padT + padB + bars.length * rowH;
    const maxV = Math.max.apply(null, bars.map((b) => num(b.sales7d) || 0).concat([1]));
    const trackW = W - labelW - rightW;
    let body = '';
    bars.forEach((b, i) => {
      const y = padT + i * rowH;
      const val = num(b.sales7d) || 0;
      const bw = Math.max(val > 0 ? 3 : 0, (val / maxV) * trackW);
      const rawNm = String(b.name || b.skuId || '').replace(/^★\s*/, '');
      const nm = (b.isSelf ? '★ ' : '') + short(rawNm, b.isSelf ? 8 : 9);
      const cls = b.isSelf ? 'mc-svgbar-self' : (b.isOwnOther ? 'mc-svgbar-other' : 'mc-svgbar-comp');
      const attr = !b.isSelf ? ' class="mc-svg-hit" data-mc-item="' + esc(b.skuId) + '"' : '';
      body += '<g' + attr + '>' +
        '<text class="mc-svgtxt" x="' + (labelW - 6) + '" y="' + (y + 16) + '" text-anchor="end"' +
        (b.isSelf ? ' style="fill:var(--primary-a);font-weight:700"' : '') + '>' + esc(nm) + '</text>' +
        '<rect x="' + labelW + '" y="' + (y + 6) + '" width="' + trackW + '" height="13" rx="4" fill="var(--soft)"/>' +
        '<rect class="' + cls + '" x="' + labelW + '" y="' + (y + 6) + '" width="' + bw.toFixed(1) + '" height="13" rx="4"/>' +
        '<text class="mc-svgnum" x="' + (W - 2) + '" y="' + (y + 16) + '" text-anchor="end">' + kMoney(val) + '</text>' +
        '</g>';
    });
    return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
      '" role="img" aria-label="TOP竞品销量对比">' + body + '</svg>' +
      '<div class="legend"><span><i style="background:var(--primary)"></i>我的SKU</span>' +
      '<span><i style="background:var(--strong);opacity:.78"></i>竞品</span>' +
      '<span><i style="background:var(--teal)"></i>本店其他</span></div>';
  }

  // 自绘 SVG 价格 × 销量 四象限散点图
  function competeScatterSVG(scatter, kpiObj, xMode) {
    const pts = (scatter || []).filter((p) => {
      const xv = num(xMode === 'unitPrice' ? p.unitPrice : p.price);
      return xv != null && xv > 0 && xv < 999999;
    });
    if (!pts.length) return '<div class="empty"><div class="s">当前模式下暂无可绘图价格点</div></div>';
    const W = 340, H = 210, padL = 40, padR = 14, padT = 16, padB = 28;
    const iw = W - padL - padR, ih = H - padT - padB;
    const xs = pts.map((p) => num(xMode === 'unitPrice' ? p.unitPrice : p.price));
    const ys = pts.map((p) => num(p.sales7d) || 0);
    const gmvMax = Math.max.apply(null, pts.map((p) => num(p.gmv7d) || 0).concat([100]));
    let xMin = Math.min.apply(null, xs), xMax = Math.max.apply(null, xs);
    let yMax = Math.max.apply(null, ys.concat([10]));
    const xPad = (xMax - xMin) * 0.12 || 1;
    xMin = Math.max(0, xMin - xPad); xMax = xMax + xPad; yMax = yMax * 1.15;
    const sx = (v) => padL + ((v - xMin) / ((xMax - xMin) || 1)) * iw;
    const sy = (v) => padT + ih - (v / (yMax || 1)) * ih;

    let out = '';
    for (let g = 0; g <= 3; g++) {
      const gy = padT + (ih / 3) * g;
      const yv = Math.round(yMax * (1 - g / 3));
      out += '<line class="mc-svggrid" x1="' + padL + '" y1="' + gy.toFixed(1) + '" x2="' + (W - padR) + '" y2="' + gy.toFixed(1) + '"/>' +
        '<text class="mc-svgaxis" x="' + (padL - 5) + '" y="' + (gy + 3).toFixed(1) + '" text-anchor="end">' +
        (yv >= 1000 ? (yv / 1000).toFixed(1) + 'k' : yv) + '</text>';
    }
    for (let t = 0; t <= 3; t++) {
      const xv = xMin + ((xMax - xMin) / 3) * t;
      out += '<text class="mc-svgaxis" x="' + sx(xv).toFixed(1) + '" y="' + (H - 8) +
        '" text-anchor="middle">¥' + xv.toFixed(xv >= 100 ? 0 : 1) + '</text>';
    }
    const medX = num(xMode === 'unitPrice' ? (kpiObj || {}).medianUnitPrice : (kpiObj || {}).medianPrice);
    const medY = num((kpiObj || {}).medianSales);
    if (medX != null && medX >= xMin && medX <= xMax) {
      out += '<line class="mc-svgmark" x1="' + sx(medX).toFixed(1) + '" y1="' + padT +
        '" x2="' + sx(medX).toFixed(1) + '" y2="' + (padT + ih) + '"/>' +
        '<text class="mc-svgaxis" x="' + (sx(medX) + 3).toFixed(1) + '" y="' + (padT + 9) + '">中位¥' + medX.toFixed(1) + '</text>';
    }
    if (medY != null && medY > 0 && medY <= yMax) {
      out += '<line class="mc-svgmark" x1="' + padL + '" y1="' + sy(medY).toFixed(1) +
        '" x2="' + (W - padR) + '" y2="' + sy(medY).toFixed(1) + '"/>';
    }
    // 先画普通竞品，最后画我的 SKU 保证最顶层
    const ordered = pts.filter((p) => !p.isSelf).concat(pts.filter((p) => p.isSelf));
    ordered.forEach((p) => {
      const xv = num(xMode === 'unitPrice' ? p.unitPrice : p.price);
      const yv = num(p.sales7d) || 0;
      const cx = sx(xv).toFixed(1), cy = sy(yv).toFixed(1);
      const r = p.isSelf ? 7.5 : (3.6 + Math.sqrt((num(p.gmv7d) || 0) / gmvMax) * 6.5);
      const fill = p.isSelf ? 'var(--primary)' : (p.isOwnOther ? 'var(--teal)' : (p.opportunity ? '#d4a017' : 'var(--strong)'));
      const op = p.isSelf ? 1 : 0.7;
      const attr = !p.isSelf ? ' class="mc-svg-hit" data-mc-item="' + esc(p.skuId) + '"' : '';
      out += '<g' + attr + '><circle cx="' + cx + '" cy="' + cy + '" r="' + r.toFixed(1) +
        '" fill="' + fill + '" fill-opacity="' + op + '" stroke="' + (p.isSelf ? '#fff' : 'var(--card)') +
        '" stroke-width="' + (p.isSelf ? 2 : 1) + '"><title>' +
        esc((p.isSelf ? '【我的】' : '') + p.name + ' ' + yv + '件 ¥' + xv) + '</title></circle></g>';
    });
    return '<svg class="chart" viewBox="0 0 ' + W + ' ' + H + '" width="100%" height="' + H +
      '" role="img" aria-label="价格销量散点图">' + out + '</svg>' +
      '<div class="legend"><span><i style="background:var(--primary)"></i>我的SKU</span>' +
      '<span><i style="background:#d4a017"></i>机会竞品</span>' +
      '<span><i style="background:var(--strong);opacity:.7"></i>竞品</span>' +
      '<span><i style="background:var(--teal)"></i>本店其他</span></div>';
  }

  function mcProgressHtml() {
    const j = S.mc.job;
    if (!j) return '';
    if (!j.running && !j.error) return '';
    if (j.running) {
      return '<div class="mc-pprog"><div class="sp"></div>' +
        '<div class="pm">' + esc(j.progress || '正在拉取收品池…') + '</div>' +
        '<button class="rtbtn" type="button" data-mc-act="cancel-fetch" style="background:transparent;color:#faf9f5;border-color:rgba(255,255,255,.3)">取消</button></div>';
    }
    return '<div class="mc-pprog err"><div class="pm">' + esc(j.progress || j.error) + '</div></div>';
  }

  function renderCompeteShell() {
    if (S.mc.sku) {
      renderCompeteMatchView();
      return;
    }
    if (S.mc.sub === 'pool') {
      renderCompetePoolView();
      return;
    }
    renderCompeteOwnListView();
  }

  function renderCompeteOwnListView() {
    const mc = S.mc;
    const ov = mc.overview;
    if (!ov) { $('#priceWrap').innerHTML = priceTabBar() + skeleton(4); return; }
    const meta = ov.meta || {};
    const sum = ov.summary || {};
    let h = priceTabBar() + mcProgressHtml();

    // 收品池状态条
    if (!sum.total) {
      h += '<div class="card"><div class="empty"><div class="ic">◔</div>' +
        '<div class="t">还没有收品池快照</div>' +
        '<div class="s">点下方按钮自动拉取「便宜包邮-长期资源位」全部可报名商品近 7 天销量并缓存到本地。</div>' +
        '<button class="btn" type="button" data-mc-act="run-fetch">立即拉取收品池</button></div></div>';
    } else {
      const ft = (meta.fetchedAt || '').replace('T', ' ').slice(11, 16);
      h += '<div class="mc-poolbar"><div class="pb-main">' +
        '<div class="pb-t">' + esc(meta.accountLabel || '收品池') + ' · ' + kMoney(sum.total) + ' SKU</div>' +
        '<div class="pb-s">有销 ' + kMoney(sum.active) + ' · 在池 ' + kMoney(sum.ownInPool) +
        ' · ' + esc(md(meta.day)) + (ft ? ' ' + esc(ft) : '') + '</div></div>' +
        '<div class="pb-acts"><button class="rtbtn" type="button" data-mc-act="pick-pool">换池</button>' +
        '<button class="rtbtn" type="button" data-mc-act="run-fetch"' + (mc.job && mc.job.running ? ' disabled' : '') + '>拉取</button></div></div>';
      h += '<div class="kpis k3" style="margin-bottom:11px">' +
        kpi('池内总销量', money(sum.sales7d), undefined, '近7天') +
        kpi('估算GMV', yuan(sum.estGmv7d), undefined, '近7天') +
        kpi('本店在池', kMoney(sum.ownInPool) + '<small>/' + kMoney(sum.ownTotal) + '</small>', undefined, '机会品 ' + kMoney(sum.opportunity)) +
        '</div>';
    }

    // 搜索与筛选
    h += '<div class="searchbar">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16.5 16.5 21 21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>' +
      '<input type="search" id="mcOwnSearch" placeholder="搜我的 SKU / 商品名 / 类目" value="' + esc(mc.ownQ) + '" autocomplete="off">' +
      (mc.ownQ ? '<button class="ib-x" type="button" data-mc-act="clear-own-q" aria-label="清除">×</button>' : '') +
      '</div>';
    h += '<div class="sortbar">' +
      '<button class="chip' + (mc.ownSort === 'pool7d' ? ' on' : '') + '" type="button" data-mc-ownsort="pool7d">按池7日销</button>' +
      '<button class="chip' + (mc.ownSort === 'qty7d' ? ' on' : '') + '" type="button" data-mc-ownsort="qty7d">按商智7日</button>' +
      '<button class="chip' + (mc.ownSort === 'amt7d' ? ' on' : '') + '" type="button" data-mc-ownsort="amt7d">按成交额</button>' +
      '<button class="chip' + (mc.ownPoolOnly ? ' on' : '') + '" type="button" data-mc-act="toggle-own-pool">仅看池内</button>' +
      '</div>';

    let rows = (ov.ownSkus || []).slice();
    if (mc.ownPoolOnly) rows = rows.filter((x) => x.inPool);
    if (mc.ownQ) {
      rows = rows.filter((x) => mcMultiMatch([x.skuId, x.shortName, x.skuName, x.accountLabel, x.poolCate3].join(' '), mc.ownQ));
    }
    rows.sort((a, b) => {
      if (mc.ownSort === 'amt7d') return (num(b.ownAmt7d) || 0) - (num(a.ownAmt7d) || 0);
      if (mc.ownSort === 'qty7d') return (num(b.ownQty7d) || 0) - (num(a.ownQty7d) || 0);
      return (b.inPool ? (num(b.poolSales7d) || 0) : -1) - (a.inPool ? (num(a.poolSales7d) || 0) : -1);
    });

    if (!rows.length) {
      h += emptyBox('没有匹配的自有商品', '试试清空搜索词或取消「仅看池内」筛选。');
    } else {
      h += '<div class="card"><div class="list">';
      rows.slice(0, 120).forEach((x) => {
        const sales = x.inPool ? x.poolSales7d : x.ownQty7d;
        const slabel = x.inPool ? '池7日' : '商智7日';
        const priceRef = x.poolPrice || x.ownPrice;
        h += '<button class="mc-crow" type="button" data-mc-own="' + esc(x.skuId) + '">' +
          mcThumb(x.img, 'mc-cthumb') +
          '<div class="mc-cmid">' +
          '<div class="mc-ctitle">' + esc(x.shortName || x.skuName) + '</div>' +
          '<div class="mc-cmeta">' +
          '<span class="tag grey">' + esc(x.accountLabel) + '</span>' +
          (x.inPool ? '<span class="tag green">池内</span>' : '<span class="tag grey">池外</span>') +
          (x.pinnedCount ? '<span class="tag amber">★' + x.pinnedCount + '</span>' : '') +
          (x.poolCate3 ? '<span>' + esc(x.poolCate3) + '</span>' : '') +
          '</div></div>' +
          '<div class="mc-cright">' +
          '<div class="mc-csales">' + kMoney(sales) + '<small>件</small></div>' +
          '<div class="mc-cprice">' + mcMoney(priceRef) + '</div>' +
          '<div class="ms" style="font-size:10px;color:var(--muted2)">' + slabel + '</div>' +
          '</div></button>';
      });
      h += '</div></div>';
      if (rows.length > 120) h += '<p class="note">共 ' + rows.length + ' 款，显示前 120 款，可搜索缩小范围。</p>';
    }
    $('#priceWrap').innerHTML = h;
  }

  function renderCompeteMatchView() {
    const mc = S.mc;
    const d = mc.match;
    if (!d) {
      $('#priceWrap').innerHTML =
        '<div class="mc-backbar">' +
        '<button class="mc-backbtn" type="button" data-mc-act="back">' +
        '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>返回</button>' +
        '<div class="mc-backtitle">加载竞品对标…</div></div>' + skeleton(4);
      return;
    }
    const own = d.own || {};
    const k = d.kpi || {};
    const m = d.matching || {};
    const priceRef = own.poolPrice || own.ownPrice;
    const pvPct = num(k.priceVsMedianPct);
    const pvTxt = pvPct == null ? '暂无中位价' : (pvPct > 0 ? '贵 ' + pvPct.toFixed(1) + '%' : (pvPct < 0 ? '低 ' + Math.abs(pvPct).toFixed(1) + '%' : '持平'));
    const pvCls = pvPct == null ? '' : (pvPct <= 0 ? 'good' : 'bad');
    const top = k.topComp;

    let h = '<div class="mc-backbar">' +
      '<button class="mc-backbtn" type="button" data-mc-act="back">' +
      '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>我的商品</button>' +
      '<div class="mc-backtitle">' + esc(own.shortName || own.skuId) + '</div>' +
      '<a class="mc-jdlink" href="' + mcJdUrl(own.skuId) + '" target="_blank" rel="noopener noreferrer">京东 ↗</a>' +
      '</div>' + mcProgressHtml();

    // 深墨英雄卡
    h += '<div class="mc-mhero">' +
      '<div class="mc-mhero-top">' +
      mcThumb(own.img, 'mc-mhero-thumb') +
      '<div class="mc-mhero-info">' +
      '<div class="mc-mhero-nm">' + esc(own.skuName || own.shortName || own.skuId) + '</div>' +
      '<div class="mc-mhero-meta">' +
      '<code>' + esc(own.skuId) + '</code>' +
      '<span>' + esc(own.accountLabel || '') + '</span>' +
      (own.inPool ? '<span class="tag green">在池</span>' : '<span class="tag grey">池外</span>') +
      (own.poolCate3 ? '<span>' + esc(own.poolCate3) + '</span>' : '') +
      '<span>' + esc(mcSpec(own.specG)) + '</span>' +
      '</div></div></div>' +
      '<div class="mc-mkpis">' +
      '<div class="mc-mkpi"><div class="lb">我的7日销 · 排名</div>' +
      '<div class="vl coral">' + kMoney(k.ownSales7d) + '<small>件</small></div>' +
      '<div class="sb">第 <b>' + kMoney(k.ownRank) + '</b> / ' + kMoney(k.totalWithOwn) + ' · ' + esc(own.salesSource || '') + '</div></div>' +
      '<div class="mc-mkpi"><div class="lb">我的价格 vs 中位价</div>' +
      '<div class="vl">' + mcMoney(priceRef) + '</div>' +
      '<div class="sb">' + (own.unitPrice500g ? mcMoney(own.unitPrice500g) + '/斤 · ' : '') + '<span class="' + pvCls + '">' + esc(pvTxt) + '</span></div></div>' +
      '<div class="mc-mkpi"><div class="lb">估算同类份额</div>' +
      '<div class="vl">' + (num(k.ownSharePct) != null ? num(k.ownSharePct).toFixed(1) + '%' : '—') + '</div>' +
      '<div class="sb">竞品 ' + kMoney(k.compCount) + ' 款 · 总销 ' + money(k.compTotalSales) + '</div></div>' +
      '<div class="mc-mkpi"><div class="lb">头部竞品标杆</div>' +
      '<div class="vl">' + (top ? kMoney(top.sales7d) + '<small>件</small>' : '—') + '</div>' +
      '<div class="sb">' + (top ? esc(short(top.shortName, 8)) + ' ' + mcMoney(top.pPrice, 1) : '无匹配竞品') + '</div></div>' +
      '</div></div>';

    // 匹配关键词 + 范围 + 过滤
    const kws = m.activeKeywords || [];
    h += '<div class="mc-kwcard"><div class="mc-kwrow"><span class="mc-kwlbl">词</span>' +
      kws.map((w) => '<span class="mc-kwpill">' + esc(w) +
        '<button type="button" data-mc-rmkw="' + esc(w) + '" aria-label="移除">×</button></span>').join('') +
      '<form class="mc-kwform" id="mcKwForm"><input id="mcKwInput" type="text" placeholder="+ 加词" autocomplete="off">' +
      '<button class="mc-kwact" type="submit">+</button></form>' +
      (m.keywordSource === 'temp' ? '<button class="mc-kwact pri" type="button" data-mc-act="save-kw">记住</button>' : '') +
      (m.keywordSource === 'temp' || m.keywordSource === 'custom' ? '<button class="mc-kwact" type="button" data-mc-act="reset-kw">恢复</button>' : '') +
      '</div>' +
      '<div class="mc-hscroll">' +
      '<button class="chip' + (mc.scope === 'smart' ? ' on' : '') + '" type="button" data-mc-scope="smart">智能匹配</button>' +
      '<button class="chip' + (mc.scope === 'cate3' ? ' on' : '') + '" type="button" data-mc-scope="cate3">同三级类目</button>' +
      '<button class="chip' + (mc.scope === 'pinned' ? ' on' : '') + '" type="button" data-mc-scope="pinned">★已锁定(' + ((m.pinned || []).length) + ')</button>' +
      '<button class="chip' + (mc.flags.onlySales ? ' on' : '') + '" type="button" data-mc-flag="onlySales">有销量</button>' +
      '<button class="chip' + (mc.flags.onlyOpp ? ' on' : '') + '" type="button" data-mc-flag="onlyOpp">机会品</button>' +
      '<button class="chip' + (mc.flags.sameSpec ? ' on' : '') + '" type="button" data-mc-flag="sameSpec">同规格±30%</button>' +
      '<button class="chip' + (mc.flags.includeOwnOther ? ' on' : '') + '" type="button" data-mc-flag="includeOwnOther">含本店其他</button>' +
      '</div>' +
      ((m.excluded && m.excluded.length) ? '<div style="margin-top:6px;font-size:11px;color:var(--muted2)">已排除 ' + m.excluded.length +
        ' 款 · <button type="button" data-mc-act="clear-excl" style="border:0;background:transparent;color:var(--primary-a);font-weight:700;padding:0;cursor:pointer">全部恢复</button></div>' : '') +
      '</div>';

    // 纯 SVG 图表卡片（销量排行 / 价格×销量象限）
    h += '<div class="card"><div class="card-h"><h3>竞品对比图</h3>' +
      (mc.chart === 'scatter'
        ? '<span class="sub" style="display:flex;gap:4px">' +
          '<button class="chip' + (mc.scatterX === 'price' ? ' on' : '') + '" style="height:24px;padding:0 8px;font-size:11px" type="button" data-mc-sx="price">京东价</button>' +
          '<button class="chip' + (mc.scatterX === 'unitPrice' ? ' on' : '') + '" style="height:24px;padding:0 8px;font-size:11px" type="button" data-mc-sx="unitPrice">元/斤</button></span>'
        : '<span class="sub">点条可看详情</span>') +
      '</div><div class="card-b">' +
      '<div class="segbar" style="margin-bottom:8px">' +
      '<button class="seg' + (mc.chart === 'bar' ? ' on' : '') + '" style="height:28px;font-size:12px" type="button" data-mc-chart="bar">销量排行</button>' +
      '<button class="seg' + (mc.chart === 'scatter' ? ' on' : '') + '" style="height:28px;font-size:12px" type="button" data-mc-chart="scatter">价格×销量象限</button>' +
      '</div>' +
      (mc.chart === 'scatter' ? competeScatterSVG(d.scatter, k, mc.scatterX) : competeBarSVG(d.topBar)) +
      '</div></div>';

    // 竞品明细卡片列表（含当前选中我的 SKU，按真实排名高亮插入）
    const compItems = d.items || [];
    const ownSalesVal = num(own.effectiveSales7d != null ? own.effectiveSales7d : k.ownSales7d) || 0;
    const rows = compItems.slice();
    if (own.skuId) {
      rows.push({
        skuId: String(own.skuId), spuId: String(own.skuId),
        skuName: own.skuName || own.shortName || own.skuId,
        shortName: own.shortName || own.skuId,
        img: own.img || '', brand: own.poolBrand || '', cate3: own.poolCate3 || '',
        erp: own.poolErp || '', pPrice: priceRef, minPrice: own.poolMinPrice,
        lowPrice30d: own.poolLow30d, stock: own.poolStock,
        stockDays: (own.poolStock != null && ownSalesVal > 0) ? Math.round(own.poolStock / (ownSalesVal / 7) * 10) / 10 : null,
        specG: own.specG, unitPrice500g: own.unitPrice500g,
        sales7d: ownSalesVal, salesDelta: own.salesDelta != null ? own.salesDelta : null,
        estGmv7d: (priceRef && ownSalesVal > 0) ? Math.round(priceRef * ownSalesVal * 100) / 100 : 0,
        opportunity: !!own.poolOpportunity, appliedStatus: own.poolAppliedStatus || 0,
        appliedReason: own.poolAppliedReason || '', appliedSupplier: own.poolAppliedSupplier || '',
        priceDiff: 0, priceDiffPct: 0, isSelf: true, isOwnOther: false, isPinned: false,
        history: own.history || [],
      });
      rows.sort((a, b) => (b.isPinned ? 1 : 0) - (a.isPinned ? 1 : 0) || (num(b.sales7d) || 0) - (num(a.sales7d) || 0));
    }
    const maxS = Math.max.apply(null, rows.map((r) => num(r.sales7d) || 0).concat([1]));
    h += '<div class="sec-title">竞品明细（含我的SKU · ' + kMoney(compItems.length) + ' 竞品）</div>';
    if (!compItems.length && !own.skuId) {
      h += emptyBox('暂无匹配竞品', '试试切换「同三级类目」、放宽筛选或添加更宽泛的匹配词。');
    } else {
      h += '<div class="card"><div class="list">';
      rows.forEach((r, idx) => {
        const rk = idx + 1;
        const rCls = r.isSelf ? 'self' : (rk === 1 ? 'r1' : (rk === 2 ? 'r2' : (rk === 3 ? 'r3' : '')));
        const w = Math.max(2, Math.round(((num(r.sales7d) || 0) / maxS) * 100));
        const dp = num(r.priceDiffPct);
        const dCls = dp == null ? '' : (dp < 0 ? 'dn' : (dp > 0 ? 'up' : ''));
        h += '<button class="mc-crow' + (r.isSelf ? ' selfrow' : '') + (r.isPinned ? ' pinned' : '') + (r.isOwnOther ? ' ownrow' : '') +
          '" type="button" data-mc-item="' + esc(r.skuId) + '">' +
          '<span class="mc-crank ' + rCls + '">' + rk + '</span>' +
          mcThumb(r.img, 'mc-cthumb') +
          '<div class="mc-cmid">' +
          '<div class="mc-ctitle">' + (r.isSelf ? '★ ' : '') + esc(r.skuName || r.shortName) + '</div>' +
          '<div class="mc-cmeta">' +
          (r.isSelf ? '<span class="tag" style="background:var(--primary);color:#fff">我的SKU</span>' : '') +
          (r.isPinned ? '<span class="tag amber">★锁定</span>' : '') +
          (r.opportunity ? '<span class="tag amber">机会</span>' : '') +
          (r.isOwnOther ? '<span class="tag blue">本店</span>' : '') +
          (r.brand ? '<span class="tag grey">' + esc(r.brand) + '</span>' : '') +
          (r.appliedStatus === 1 ? '<span class="tag red">已提报</span>' : '<span class="tag green">可报名</span>') +
          (r.appliedSupplier ? '<span>' + esc(short(r.appliedSupplier, 6)) + '</span>' : '') +
          '</div>' +
          '<div class="mc-sbar"><i style="width:' + w + '%"></i></div>' +
          '</div>' +
          '<div class="mc-cright">' +
          '<div class="mc-csales">' + kMoney(r.sales7d) + mcDelta(r.salesDelta) + '</div>' +
          '<div class="mc-cprice">' + mcMoney(r.pPrice) + '</div>' +
          '<div class="mc-cdiff ' + dCls + '">' +
          (r.isSelf ? '基准' : (dp != null ? ((dp > 0 ? '+' : '') + dp.toFixed(1) + '%') : (r.unitPrice500g ? mcMoney(r.unitPrice500g, 1) + '/斤' : '—'))) +
          '</div></div></button>';
      });
      h += '</div></div>';
      if ((d.totalItems || 0) > rows.length) {
        h += '<p class="note">共 ' + d.totalItems + ' 款，手机端展示销量最高的 ' + rows.length + ' 款。</p>';
      }
    }
    $('#priceWrap').innerHTML = h;
  }

  function renderCompetePoolView() {
    const mc = S.mc;
    const ov = mc.overview;
    const pl = mc.pool;
    if (!ov) { $('#priceWrap').innerHTML = priceTabBar() + skeleton(4); return; }
    const sum = ov.summary || {};
    const cates = (ov.categories || []).slice(0, 8);
    const maxCat = Math.max.apply(null, cates.map((c) => num(c.sales7d) || 0).concat([1]));

    let h = priceTabBar() + mcProgressHtml();
    h += '<div class="kpis k3" style="margin-bottom:9px">' +
      kpi('池内SKU', kMoney(sum.total)) +
      kpi('有销SKU', kMoney(sum.active)) +
      kpi('7日总销', money(sum.sales7d)) +
      '</div><div class="kpis k3" style="margin-bottom:11px">' +
      kpi('估算GMV', yuan(sum.estGmv7d)) +
      kpi('机会商品', kMoney(sum.opportunity)) +
      kpi('本店在池', kMoney(sum.ownInPool)) +
      '</div>';

    if (cates.length) {
      h += '<details class="card"' + (pl.cate3 ? ' open' : '') + '><summary class="mc-fold-h">' +
        '<span><span class="fc">▶</span>三级类目销量分布</span>' +
        '<span class="sub" style="font-size:11px;color:var(--muted2);font-family:var(--sans);font-weight:500">' +
        (pl.cate3 ? '当前：' + esc(pl.cate3) + '（再点取消）' : '点类目筛选') + '</span></summary>' +
        '<div class="card-b" style="padding-top:0"><div class="mc-catlist">' +
        cates.map((c) => {
          const w = Math.max(3, Math.round(((num(c.sales7d) || 0) / maxCat) * 100));
          return '<button class="mc-catbtn' + (pl.cate3 === c.name ? ' on' : '') + '" type="button" data-mc-cate="' + esc(c.name) + '">' +
            '<span class="mc-catnm">' + esc(c.name) + '</span>' +
            '<span class="mc-cattrack"><i class="mc-catfill" style="width:' + w + '%"></i></span>' +
            '<span class="mc-catval">' + money(c.sales7d) + '</span></button>';
        }).join('') +
        '</div></div></details>';
    }

    h += '<div class="searchbar">' +
      '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16.5 16.5 21 21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>' +
      '<input type="search" id="mcPoolSearch" placeholder="搜 SKU / 商品名 / 品牌 / 采销（；或 ：与）" value="' + esc(pl.q) + '" autocomplete="off">' +
      (pl.q ? '<button class="ib-x" type="button" data-mc-act="clear-pool-q" aria-label="清除">×</button>' : '') +
      '</div>';

    h += '<div class="mc-hscroll" style="margin:0 0 8px">' +
      [['all', '全部'], ['sales', '有销'], ['hot', '≥100件'], ['opp', '机会品'], ['own', '本店'], ['comp', '竞品']].map((x) =>
        '<button class="chip' + (pl.filter === x[0] ? ' on' : '') + '" type="button" data-mc-pflt="' + x[0] + '">' + x[1] + '</button>'
      ).join('') + '</div>';
    h += '<div class="mc-hscroll" style="margin:0 0 11px">' +
      [['sales7d', '销量↓'], ['estGmv7d', 'GMV↓'], ['price_asc', '价↑'], ['price_desc', '价↓'], ['unit_asc', '斤价↑'], ['stock', '库存↓']].map((x) =>
        '<button class="chip' + (pl.sort === x[0] ? ' on' : '') + '" type="button" data-mc-psort="' + x[0] + '">' + x[1] + '</button>'
      ).join('') + '</div>';

    const rows = pl.rows || [];
    if (pl.loading && !rows.length) {
      h += skeleton(4);
    } else if (!rows.length) {
      h += emptyBox('暂无符合条件的商品', '试试切换筛选标签、取消类目或更换关键词。');
    } else {
      const maxS = Math.max.apply(null, rows.slice(0, 20).map((r) => num(r.sales7d) || 0).concat([1]));
      h += '<div class="sec-title">全池榜单（筛选 ' + kMoney(pl.total) + ' 条）</div>';
      h += '<div class="card"><div class="list">';
      rows.forEach((r, idx) => {
        const rk = idx + 1;
        const rCls = rk === 1 ? 'r1' : (rk === 2 ? 'r2' : (rk === 3 ? 'r3' : ''));
        const w = Math.max(2, Math.round(((num(r.sales7d) || 0) / maxS) * 100));
        h += '<button class="mc-crow' + (r.isOwn ? ' ownrow' : '') + '" type="button" data-mc-poolitem="' + esc(r.skuId) + '">' +
          '<span class="mc-crank ' + rCls + '">' + rk + '</span>' +
          mcThumb(r.img, 'mc-cthumb') +
          '<div class="mc-cmid">' +
          '<div class="mc-ctitle">' + esc(r.skuName || r.shortName) + '</div>' +
          '<div class="mc-cmeta">' +
          (r.isOwn ? '<span class="tag blue">本店</span>' : '') +
          (r.brand ? '<span class="tag grey">' + esc(r.brand) + '</span>' : '') +
          (r.opportunity ? '<span class="tag amber">机会</span>' : '') +
          (r.cate3 ? '<span>' + esc(r.cate3) + '</span>' : '') +
          '</div>' +
          '<div class="mc-sbar"><i style="width:' + w + '%"></i></div>' +
          '</div>' +
          '<div class="mc-cright">' +
          '<div class="mc-csales">' + kMoney(r.sales7d) + mcDelta(r.salesDelta) + '</div>' +
          '<div class="mc-cprice">' + mcMoney(r.pPrice) + '</div>' +
          '<div class="ms" style="font-size:10px;color:var(--muted2)">' +
          (r.unitPrice500g ? mcMoney(r.unitPrice500g, 1) + '/斤' : mcSpec(r.specG)) + '</div>' +
          '</div></button>';
      });
      h += '</div>' +
        (pl.hasMore ? '<button class="mc-loadmore" type="button" data-mc-act="load-more"' +
          (pl.loading ? ' disabled' : '') + '>' + (pl.loading ? '加载中…' : '加载更多（剩余 ' + (pl.total - rows.length) + ' 条）') + '</button>' : '') +
        '</div>';
    }
    $('#priceWrap').innerHTML = h;
  }

  function competeItemSheet(r, isMatchCtx) {
    if (!r) return;
    const hist = r.history || [];
    let h = '<div class="kpis k3" style="margin-bottom:11px">' +
      kpi('近7天销量', kMoney(r.sales7d)) +
      kpi('京东价', mcMoney(r.pPrice)) +
      kpi('折合斤价', r.unitPrice500g ? mcMoney(r.unitPrice500g) : '—') + '</div>';

    if (hist.length >= 2) {
      h += '<div class="card"><div class="card-h"><h3>历史快照销量走势</h3><span class="sub">' + hist.length + ' 天</span></div>' +
        '<div class="card-b">' + lineChart(hist.map((x) => x.sales7d), hist.map((x) => x.day), 340, 120) + '</div></div>';
    }

    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">SKU / SPU</span><span class="v">' + esc(r.skuId) + (r.spuId && r.spuId !== r.skuId ? ' / ' + esc(r.spuId) : '') + '</span></div>' +
      '<div class="r"><span class="k">估算7日GMV</span><span class="v">' + yuan(r.estGmv7d) + '</span></div>' +
      '<div class="r"><span class="k">较本店价差</span><span class="v">' +
        (num(r.priceDiffPct) != null ? ((num(r.priceDiffPct) > 0 ? '+' : '') + num(r.priceDiffPct).toFixed(1) + '%（' + mcMoney(Math.abs(r.priceDiff)) + '）') : '—') + '</span></div>' +
      '<div class="r"><span class="k">门槛 / 30日低</span><span class="v">' + mcMoney(r.minPrice) + ' / ' + mcMoney(r.lowPrice30d) + '</span></div>' +
      '<div class="r"><span class="k">库存 / 可售</span><span class="v">' + kMoney(r.stock) + ' · ' + mcDays(r.stockDays) + '</span></div>' +
      '<div class="r"><span class="k">品牌 / 类目</span><span class="v">' + esc((r.brand || '—') + ' · ' + (r.cate3 || '—')) + '</span></div>' +
      '<div class="r"><span class="k">所属采销</span><span class="v">' + esc(r.erp || '—') + '</span></div>' +
      (r.matchedTerms && r.matchedTerms.length ? '<div class="r"><span class="k">命中词</span><span class="v">' + esc(r.matchedTerms.join('、')) + '</span></div>' : '') +
      (r.appliedSupplier ? '<div class="r"><span class="k">已报供应商</span><span class="v">' + esc(r.appliedSupplier) + '</span></div>' : '') +
      '<div class="r" style="align-items:flex-start"><span class="k">提报状态</span><span class="v" style="max-width:72%;font-family:var(--sans);font-weight:500;font-size:12px">' +
        esc(r.appliedReason || (r.appliedStatus === 1 ? '已提报/周期重复' : '当前场次可正常报名')) + '</span></div>' +
      '</div></div></div>';

    if (isMatchCtx && S.mc.sku) {
      h += '<div class="mc-sheet-acts">' +
        '<button class="btn' + (r.isPinned ? ' ghost' : '') + '" type="button" data-mc-custom="' + (r.isPinned ? 'unpin' : 'pin') + '" data-mc-comp="' + esc(r.skuId) + '">' +
        (r.isPinned ? '取消锁定' : '★ 锁定核心竞品') + '</button>' +
        '<button class="btn ghost" type="button" data-mc-custom="exclude" data-mc-comp="' + esc(r.skuId) + '">× 排除误匹配</button>' +
        '</div>';
    }
    h += '<div class="mc-sheet-acts">' +
      '<button class="btn ghost" type="button" data-mc-jump="' + esc(r.skuId) + '">以此品对标同类</button>' +
      '<a class="btn ghost" style="text-decoration:none" href="' + mcJdUrl(r.skuId) + '" target="_blank" rel="noopener noreferrer">京东商品页 ↗</a>' +
      '</div>';
    openSheet(r.shortName || r.skuName || r.skuId, h);
  }

  function openPoolPickerSheet() {
    const ov = S.mc.overview;
    const meta = (ov && ov.meta) || {};
    const accOpts = [{ key: 'all', label: '全部已抓账号（合并）', hasData: true }].concat(meta.accountOptions || []);
    const days = meta.days || [];
    let h = '<div class="card"><div class="card-h"><h3>选择收品池账号</h3></div><div class="list">' +
      accOpts.map((a) => '<button class="row" type="button" data-mc-poolacc="' + esc(a.key) + '">' +
        '<div class="grow"><div class="t">' + esc(a.label) + '</div>' +
        '<div class="s">' + (a.hasData ? '已有快照' : '尚未抓取') + '</div></div>' +
        ((S.mc.poolAccount || meta.account) === a.key ? '<div class="m"><div class="mv" style="color:var(--primary)">✓</div></div>' : '') +
        '</button>').join('') + '</div></div>';
    if (days.length) {
      h += '<div class="card"><div class="card-h"><h3>选择快照日期</h3></div><div class="card-b"><div class="quickrow" style="margin-top:0">' +
        days.map((dy) => '<button class="chip' + ((S.mc.day || meta.day) === dy ? ' on' : '') + '" type="button" data-mc-day="' + esc(dy) + '">' + esc(dy) + '</button>').join('') +
        '</div></div></div>';
    }
    openSheet('切换收品池 / 快照', h);
  }

  async function loadCompeteOverview(keepMatch) {
    const mc = S.mc;
    try {
      const d = await api('/mobile/compete/overview', {
        account: S.account === 'all' ? '' : S.account,
        pool_account: mc.poolAccount,
        day: mc.day,
      });
      mc.overview = d;
      mc.job = d.job || null;
      if (d.meta && d.meta.day && !mc.day) mc.day = d.meta.day;
      renderChips();
      if (mc.job && mc.job.running) startCompetePoll();
      if (keepMatch && mc.sku) {
        await loadCompeteMatch(mc.sku);
      } else if (mc.sub === 'pool') {
        await loadCompetePool(true);
      } else {
        renderCompeteShell();
      }
    } catch (e) {
      $('#priceWrap').innerHTML = priceTabBar() + errBox(e.message || '加载收品池失败', true);
    }
  }

  async function loadCompeteMatch(skuId) {
    const mc = S.mc;
    mc.sku = String(skuId || '');
    if (!mc.sku) { renderCompeteShell(); return; }
    renderCompeteMatchView(); // 先显示返回栏和骨架屏
    try {
      const params = {
        own_sku: mc.sku,
        pool_account: mc.poolAccount,
        day: mc.day,
        scope: mc.scope,
        same_spec: mc.flags.sameSpec ? 1 : 0,
        only_sales: mc.flags.onlySales ? 1 : 0,
        only_opp: mc.flags.onlyOpp ? 1 : 0,
        include_own_other: mc.flags.includeOwnOther ? 1 : 0,
        limit: 80,
      };
      if (mc.tempKw !== null) params.keywords = mc.tempKw.join(',');
      const d = await api('/mobile/compete/match', params);
      mc.match = d;
      renderCompeteMatchView();
      window.scrollTo(0, 0);
    } catch (e) {
      $('#priceWrap').innerHTML =
        '<div class="mc-backbar"><button class="mc-backbtn" type="button" data-mc-act="back">' +
        '<svg viewBox="0 0 24 24"><path d="M15 6l-6 6 6 6" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"/></svg>返回</button>' +
        '<div class="mc-backtitle">' + esc(mc.sku) + '</div></div>' + errBox(e.message || '对标加载失败', true);
    }
  }

  async function loadCompetePool(reset) {
    const mc = S.mc;
    const pl = mc.pool;
    if (reset) { pl.offset = 0; pl.rows = []; }
    pl.loading = true;
    renderCompetePoolView();
    try {
      const d = await api('/mobile/compete/pool', {
        pool_account: mc.poolAccount,
        day: mc.day,
        q: pl.q,
        cate3: pl.cate3,
        filter: pl.filter,
        sort: pl.sort,
        offset: pl.offset,
        limit: 50,
      });
      pl.rows = reset ? (d.rows || []) : pl.rows.concat(d.rows || []);
      pl.total = d.total || 0;
      pl.hasMore = !!d.hasMore;
      pl.offset = pl.rows.length;
    } catch (e) {
      toast('榜单加载失败：' + e.message);
    } finally {
      pl.loading = false;
      if (S.view === 'price' && S.priceTab === 'compete' && !mc.sku && mc.sub === 'pool') {
        const hadFocus = document.activeElement && document.activeElement.id === 'mcPoolSearch';
        const curVal = hadFocus ? document.activeElement.value : '';
        renderCompetePoolView();
        if (hadFocus) {
          const box = document.getElementById('mcPoolSearch');
          if (box) { box.focus(); try { box.setSelectionRange(curVal.length, curVal.length); } catch (err) {} }
        }
      }
    }
  }

  async function mcCustomAction(action, compSku, keywords) {
    try {
      const res = await fetch(API + '/mc-compete/custom', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ own_sku: S.mc.sku, action: action, comp_sku: compSku || '', keywords: keywords }),
      });
      const j = await res.json();
      if (!j.ok) { toast(j.error || '操作失败'); return; }
      const tip = { pin: '已锁定核心竞品 ★', unpin: '已取消锁定', exclude: '已排除该商品',
        unexclude: '已恢复排除', set_keywords: '已记住自定义词', clear_keywords: '已恢复自动词' };
      toast(tip[action] || '已更新');
      // 同步更新自有列表上的 pinnedCount 角标
      if (S.mc.overview && j.custom) {
        const hit = (S.mc.overview.ownSkus || []).filter((x) => x.skuId === S.mc.sku)[0];
        if (hit) hit.pinnedCount = (j.custom.pinned || []).length;
      }
      if (action === 'set_keywords' || action === 'clear_keywords') S.mc.tempKw = null;
      await loadCompeteMatch(S.mc.sku);
    } catch (e) {
      toast('操作失败：' + e.message);
    }
  }

  async function runCompeteFetch() {
    const mc = S.mc;
    const body = (mc.poolAccount && mc.poolAccount !== 'all') ? { accounts: [mc.poolAccount] } : {};
    try {
      const res = await fetch(API + '/mc-compete/run', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify(body),
      });
      const j = await res.json();
      if (!j.ok) { toast(j.error || '启动抓取失败'); return; }
      mc.job = { running: true, progress: '已启动，正在连接京东营销中心…' };
      toast('已开始拉取收品池销量');
      renderChips();
      renderCompeteShell();
      startCompetePoll();
    } catch (e) {
      toast('启动失败：' + e.message);
    }
  }

  function startCompetePoll() {
    const mc = S.mc;
    if (mc.pollTimer) clearInterval(mc.pollTimer);
    mc.pollErrs = 0;
    mc.pollTimer = setInterval(async () => {
      try {
        const st = await api('/mc-compete/status', {});
        mc.pollErrs = 0;
        mc.job = st;
        if (S.view === 'price' && S.priceTab === 'compete') {
          renderChips();
          const pm = $('.mc-pprog .pm');
          if (pm && st.running) pm.textContent = st.progress || '抓取中…';
        }
        if (!st.running) {
          clearInterval(mc.pollTimer);
          mc.pollTimer = null;
          if (!st.error && !st.cancelled) {
            toast('收品池拉取完成');
            mc.day = '';
            loadCompeteOverview(!!mc.sku);
          } else {
            toast(st.progress || st.error || '抓取已结束');
            renderChips();
            if (S.view === 'price' && S.priceTab === 'compete') renderCompeteShell();
          }
        }
      } catch (e) {
        mc.pollErrs++;
        if (mc.pollErrs >= 8) {
          clearInterval(mc.pollTimer);
          mc.pollTimer = null;
        }
      }
    }, 2000);
  }

  function openCompeteFromOutside(skuId) {
    closeSheet();
    S.priceTab = 'compete';
    S.mc.sub = 'own';
    if (skuId) {
      S.mc.sku = String(skuId);
      S.mc.tempKw = null;
      S.mc.match = null;
    } else {
      S.mc.sku = '';
    }
    // setView('price') 会自动调用一次 load('price')，按 S.mc.overview / S.mc.sku 拉取所需接口，避免重复请求
    setView('price');
  }

  /* ------------------------------------------------------------------ 常规推广
   * 全店推广(planType=1) + 单品计划(planType=12)：非团长的常规低佣金渠道。
   * 与桌面端「常规推广」页签同源同口径，但**不并入**团长招商活动口径，
   * 也不参与团长 ROI / 优化规则 —— 页面上要标清楚，别和活动数据混看。
   */
  function renderRegular(d) {
    let h = '';
    const t = d.total || {};
    const isToday = d.isToday === true;
    const at = (isToday ? d.rtFetchedAt : d.updatedAt) || '';
    const upd = at ? at.replace('T', ' ').slice(0, 16) : '';

    h += '<div class="rangebar"><span class="rk">口径</span>' +
      '<span class="rn">全店推广 + 单品计划，**不含**团长招商计划（planType=7）；' +
      '仅作记录与筛选查看，不参与团长 ROI / 优化规则</span></div>';

    h += '<div class="kpis k3">' +
      kpi('点击量', kMoney(t.clicks)) +
      kpi('下单订单量', kMoney(t.orderCnt)) +
      kpi('下单金额', yuan2(t.orderGmv)) +
      '</div><div class="kpis k3" style="margin-top:9px">' +
      kpi('下单转化率', pctPlain(t.cvr, 1)) +
      kpi('预估佣金', yuan2(t.preCommAmount)) +
      kpi('佣金比例', pctPlain(t.preCommRate, 2)) +
      '</div><div class="kpis k3" style="margin-top:9px">' +
      kpi('完成订单量', kMoney(t.fiOrderCnt)) +
      kpi('完成金额', yuan2(t.fiGmv)) +
      kpi('付款佣金', yuan2(t.payCommAmount)) +
      '</div>';
    if (upd) {
      h += '<p class="note">' + (isToday ? '实时数据' : '汇总数据') + '更新于 ' + esc(upd) +
        (isToday ? '；预估佣金/佣金比例需次日结算' : '') + '</p>';
    }

    // ---- 渠道拆分
    h += '<div class="sec-title">渠道拆分</div>';
    (d.channels || []).forEach((c) => {
      const isAll = c.pt === 'all';
      h += '<div class="card"' + (isAll ? ' style="border-color:var(--primary)"' : '') + '>' +
        '<div class="card-h"><h3>' + esc(c.label) + '</h3>' +
        '<span class="sub">' + (isAll ? '不含团长招商计划' : 'planType=' + esc(c.pt)) + '</span></div>' +
        '<div class="card-b"><div class="kpis k3">' +
        kpi('点击量', kMoney(c.clicks)) +
        kpi('下单订单量', kMoney(c.orderCnt)) +
        kpi('下单金额', yuan2(c.orderGmv)) +
        '</div><div class="mini-table" style="margin-top:8px">' +
        '<div class="r"><span class="k">下单转化率</span><span class="v">' +
        pctPlain(c.cvr, 1) + '</span></div>' +
        '<div class="r"><span class="k">预估佣金</span><span class="v">' +
        kMoney2(c.preCommAmount) + '</span></div>' +
        '<div class="r"><span class="k">佣金比例</span><span class="v">' +
        pctPlain(c.preCommRate, 2) + '</span></div>' +
        '<div class="r"><span class="k">完成订单量</span><span class="v">' +
        kMoney(c.fiOrderCnt) + '</span></div>' +
        '<div class="r"><span class="k">完成金额</span><span class="v">' +
        kMoney2(c.fiGmv) + '</span></div>' +
        '</div></div></div>';
    });

    // ---- SKU 明细
    h += '<div class="sec-title">SKU 明细（常规推广）</div>';
    h += '<div class="sortbar">' +
      sortChip('reg:gmv', '按下单金额') +
      sortChip('reg:orders', '按下单量') +
      sortChip('reg:fee', '按预估佣金') +
      sortChip('reg:clicks', '按点击') +
      '</div>';
    const skus = d.skus || [];
    if (!skus.length) {
      h += '<div class="card"><div class="empty"><div class="s">' +
        (isToday ? '今日实时常规推广数据待刷新，点右上角「刷新实时」' : '该区间暂无常规推广出单 SKU') +
        '</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="regskus">';
      sortRows(skus, 'reg:' + (S.sort.reg || 'gmv')).forEach((s) => {
        const feeNA = s.feeNA || s.fee == null;
        h += '<div class="row">' +
          (s.img ? '<img class="thumb" loading="lazy" src="' + esc(s.img) + '" alt="">' : '') +
          '<div class="grow">' +
          '<div class="t">' + esc(s.shortName || short(s.name, 20)) + '</div>' +
          '<div class="s">SKU ' + esc(s.skuId) + ' · ' + esc(s.ptLabel || '') +
          ' · ' + esc(s.accountLabel || '') + '</div>' +
          '<div class="badgeRow">' +
          '<span class="tag grey">下单 ' + kMoney(s.orders) + ' 单' +
          (s.qty != null ? ' · ' + kMoney(s.qty) + ' 件' : '') + '</span>' +
          (feeNA ? '' : '<span class="tag blue">预估佣金 ¥' +
            kMoney2(s.fee) + '</span>') +
          '</div></div>' +
          '<div class="m"><div class="mv">¥' + kMoney(s.gmv) + '</div>' +
          '<div class="ms">下单金额</div></div></div>';
      });
      h += '</div></div>';
      if ((d.skuTotal || 0) > skus.length) {
        h += '<p class="note">共 ' + d.skuTotal + ' 个 SKU，显示前 ' + skus.length +
          ' 个，完整明细在桌面端「团长活动 → 常规推广」页查看。</p>';
      }
    }
    return h;
  }

  /* ------------------------------------------------------------------ 活动 */
  // 活动 SKU 行右侧大字固定显示下单订单量，小字补下单金额与成交件数
  function actRowMain(s) {
    return '<div class="m"><div class="mv"><i class="ml">下单</i>' + kMoney(s.orderCnt) +
      '</div><div class="ms">¥' + kMoney(s.orderGmv) +
      (s.fiOrderCnt != null ? ' · 成交' + kMoney(s.fiOrderCnt) : '') + '</div></div>';
  }

  function renderActivity(d) {
    // 活动页有「团长活动 / 常规推广」两个子页签（对应桌面端的页签）
    let h = '<div class="segbar">' +
      '<button class="seg' + (S.actTab === 'regular' ? '' : ' on') + '" type="button" ' +
      'data-act-tab="leader">团长活动</button>' +
      '<button class="seg' + (S.actTab === 'regular' ? ' on' : '') + '" type="button" ' +
      'data-act-tab="regular">常规推广</button></div>';
    if (S.actTab === 'regular') {
      $('#activityWrap').innerHTML = h + renderRegular(d);
      return;
    }
    const rt = d.realtime || {};
    // 只有**今天**才显示今日实时面板。
    // 之前用「区间首尾相同」判断，切到「昨天」也是单日，于是今天的实时面板
    // 还挂在那儿、显示的还是今天的数 —— 由后端明确告知是不是今天。
    const isRt = d.isToday === true;

    // ── 总览
    // 今日实时要标清「数据是什么时候刷的」，并给一个刷新按钮
    // （与桌面端「刷新今日实时」同一个接口：/api/activity/run?mode=realtime）
    const rtAt = (rt.skuFetchedAt || rt.fetchedAt || '').replace('T', ' ').slice(0, 16);
    const rtSub = esc(md((d.range || {}).start)) + (isRt ? '' : ' ~ ' + esc(md((d.range || {}).end)));
    h += '<div class="card"><div class="card-h"><h3>' +
      (isRt ? '今日实时' : '区间总览') + '</h3>' +
      (isRt && rtAt ? '<span class="sub">' + esc(rtAt) + ' 更新</span>' : '') +
      (isRt ? '<button class="rtbtn" type="button" data-act="rt-refresh">刷新实时</button>' : '') +
      '<span class="sub">' + rtSub + '</span></div><div class="card-b">';
    if (isRt && rt.available) {
      // 全部走 **下单预估口径**（perf），与桌面端今日实时一致。
      // 完成/付款口径（订单明细，T+1 落）另起一行，标清日期，别混着看。
      h += '<div class="kpis k3">' +
        kpi('下单订单量', kMoney(rt.orders)) +
        kpi('预估 GMV', yuan(rt.gmv)) +
        kpi('预估费用', yuan(rt.fee)) +
        '</div><div class="kpis k3" style="margin-top:9px">' +
        kpi('团长', kMoney(rt.leaders)) + kpi('点击', kMoney(rt.clicks)) +
        kpi('活动数', kMoney(rt.paidActivities != null ? rt.paidActivities : rt.activities)) +
        '</div>';
      if (rt.paidGmv != null) {
        h += '<div class="note" style="padding:10px 0 0">完成口径（订单明细 T+1 落）：' +
          '成交 ' + yuan(rt.paidGmv) + ' · 费用 ' + yuan(rt.paidFee) +
          ' · ' + esc(md(rt.ordersDay)) + '</div>';
      }
    } else {
      const skus = d.skus || [];
      const totOrder = skus.reduce((a, s) => a + (num(s.orderCnt) || 0), 0);
      const totGmv = skus.reduce((a, s) => a + (num(s.orderGmv) || 0), 0);
      const totFi = skus.reduce((a, s) => a + (num(s.fiOrderCnt) || 0), 0);
      const totFee = skus.reduce((a, s) => a + (num(s.fee) || 0), 0);
      h += '<div class="kpis k3">' +
        kpi('SKU 数', kMoney(skus.length)) +
        kpi('下单订单量', kMoney(totOrder)) +
        kpi('下单金额', yuan(totGmv)) +
        '</div><div class="kpis k3" style="margin-top:9px">' +
        kpi('完成订单量', kMoney(totFi)) +
        kpi('预估费用', yuan(totFee)) +
        kpi('团长', kMoney(d.leaderTotal)) +
        '</div>';
    }
    h += '</div></div>';

    // ── SKU 列表（主角）
    const skus = d.skus || [];
    h += '<div class="sec-title">SKU 效果</div>';
    h += '<div class="sortbar">' +
      sortChip('act:fiOrderCnt', '按成交件数') +
      sortChip('act:orderCnt', '按下单量') +
      sortChip('act:fiGmv', '按完成金额') +
      sortChip('act:orderGmv', '按下单金额') +
      sortChip('act:clicks', '按点击') +
      '</div>';
    if (!skus.length) {
      h += '<div class="card"><div class="empty"><div class="s">该区间没有 SKU 数据</div></div></div>';
    } else {
      h += '<div class="card"><div class="list" data-list="actskus">';
      sortRows(skus, 'act:' + (S.sort.act || 'orderCnt')).forEach((s) => {
        // 「推广团长 / 活动」与桌面端对齐：只显示**当期真正生效过**的团长，
        // 被切走、已过期的团长不再出现在这里（明细抽屉里仍能查到全部报名）。
        const leaders = s.leaders || [];
        const uniq = s.leaderNames || [];
        const actMeta = s.actMeta || [];
        // 展示报名记录自己的区间（而不是与所选区间取交集 —— 今日实时会全部变成今天）
        const ss = s.signupStart || s.effectiveStart;
        const se = s.signupEnd || s.effectiveEnd;
        const eff = (ss ? md(ss) : '') +
          (se ? '~' + md(se) : '');
        h += '<div class="row" data-act-sku="' + esc(s.skuId) + '" data-act-acct="' + esc(s.account) + '">' +
          (s.img ? '<img class="thumb" loading="lazy" src="' + esc(s.img) + '" alt="">' : '') +
          '<div class="grow">' +
          '<div class="t">' + esc(s.shortName || s.name || s.skuId) + '</div>' +
          '<div class="s">' + esc(s.skuId) + ' · ' +
          (uniq.length
            ? (esc(uniq.slice(0, 2).join('、')) +
               (uniq.length > 2 ? ' 等' + uniq.length + '个团长' : ''))
            : '无生效团长') +
          '</div>' +
          '<div class="badgeRow">' +
          actMeta.slice(0, 2).map((a) => {
            const c = num(a.commission), sf = num(a.serviceFee);
            let rate = '';
            if (c != null) rate = ' · ' + c + '%' + (sf != null ? '+' + sf + '%' : '');
            return '<span class="tag blue">' + esc(short(a.name, 10)) + rate + '</span>';
          }).join('') +
          (eff ? '<span class="tag grey">' + esc(eff) + '</span>' : '') +
          (uniq.length > 1 ? '<span class="tag amber">按天切换</span>' : '') +
          '</div>' +
          '</div>' +
          actRowMain(s) +
          '</div>';
      });
      h += '</div></div>';
      h += '<p class="note">数字口径与桌面端「商品效果」一致：' +
        '<b>下单订单量/下单金额</b>是数据看板的团长招商计划口径；' +
        '<b>完成订单量/完成金额</b>是支付口径（T+1 结算），两者不一样大。' +
        '团长/活动按所选区间<b>逐天裁定</b>：同一天多个团长覆盖时取佣金+服务费最高的，' +
        '只有真正生效过的才列在这里；点一行看这个 SKU 的全部报名明细。</p>';
    }

    // ── 团长榜
    if ((d.leaders || []).length) {
      h += '<div class="sec-title">团长效果</div><div class="card"><div class="list">';
      d.leaders.forEach((l, i) => {
        const roi = num(l.roi) || 0;
        const cls = roi >= 8 ? 'green' : roi >= 4 ? 'amber' : 'red';
        h += '<div class="row" style="cursor:default"><div class="idx' + (i < 3 ? ' top' : '') + '">' +
          (i + 1) + '</div><div class="grow"><div class="t">' + esc(l.name) + '</div>' +
          '<div class="s">GMV ' + kMoney(l.gmv) + ' · 费用 ' + kMoney(l.fee) +
          ' · 订单 ' + kMoney(l.orders) + '</div></div>' +
          '<div class="m"><div class="mv"><i class="ml">ROI</i>' + roi.toFixed(2) + '</div>' +
          '<div class="ms">GMV ' + kMoney(l.gmv) + '</div></div></div>';
      });
      h += '</div></div>';
    }

    // ── 报名记录（可点进 SKU）
    if ((d.signups || []).length) {
      h += '<div class="sec-title">报名记录</div><div class="card"><div class="list">';
      d.signups.forEach((r) => {
        const fee = num(r.commission);
        const sf = num(r.serviceFee);
        h += '<div class="row" data-act-sku="' + esc(r.skuId) + '" data-act-acct="' + esc(r.account) + '">' +
          '<div class="grow">' +
          '<div class="t">' + esc(short(r.activityName, 16)) + '</div>' +
          '<div class="s">' + esc(r.cpUnionName || '—') + ' · SKU ' + esc(r.skuId) + '</div>' +
          '<div class="badgeRow">' +
          (fee != null ? '<span class="tag blue">佣金' + fee + '%</span>' : '') +
          (sf != null ? '<span class="tag teal">服务费' + sf + '%</span>' : '') +
          '<span class="tag grey">' + esc(md(r.startDate)) + '~' + esc(md(r.endDate)) + '</span>' +
          '</div></div>' +
          '<div class="m"><div class="mv" style="font-size:12px;color:var(--muted)">' +
          esc(String(r.optTime || '').slice(5, 16)) + '</div>' +
          '<div class="ms">报名时间</div></div></div>';
      });
      h += '</div></div>';
      if (d.signupTotal > (d.signups || []).length) {
        h += '<p class="note">共 ' + d.signupTotal + ' 条报名，显示前 ' +
          (d.signups || []).length + ' 条。</p>';
      }
    }

    if ((d.ending || []).length) {
      h += '<div class="sec-title">活动排期</div><div class="card"><div class="list">';
      d.ending.forEach((e) => {
        const today = todayStr();
        const soon = e.endTime >= today && e.endTime <= addDays(today, 3);
        h += '<div class="row" style="cursor:default"><div class="grow">' +
          '<div class="t">' + esc(short(e.title, 18)) + '</div>' +
          '<div class="s">' + esc(e.cpUnionName || '—') + ' · 报名商品 ' + kMoney(e.goodsCnt) + '</div>' +
          '</div><div class="m"><div class="mv" style="font-size:13px">' + esc(md(e.endTime)) + '</div>' +
          '<div class="ms">' + (soon ? '<span class="tag red">3 天内到期</span>' : '<span class="tag grey">已排期</span>') +
          '</div></div></div>';
      });
      h += '</div></div>';
    }
    $('#activityWrap').innerHTML = h;
  }

  /* ------------------------------------------------------------------ 抽屉 */
  function openSheet(title, html) {
    $('#sheetTitle').textContent = title;
    $('#sheetBody').innerHTML = html;
    $('#sheet').hidden = false;
    $('#sheetBackdrop').hidden = false;
    document.body.classList.add('sheet-open');
    $('#sheetBody').scrollTop = 0;
  }
  function closeSheet() {
    $('#sheet').hidden = true;
    $('#sheetBackdrop').hidden = true;
    document.body.classList.remove('sheet-open');
  }

  function priceSheet(r) {
    const ch = num(r.changeDodPct);
    const cost = num(r.supplyGross);
    // 抽屉里主价也用真实到手价（和列表一致）
    const price = num(r.realPrice != null ? r.realPrice : r.priceLatest);
    const srcName = { union: '联盟含券到手价', probe: '商品页实测价', sz: '商智成交均价' }[r.priceSource] || '';
    let h = '<div class="kpis k3" style="margin-bottom:12px">' +
      kpi(srcName || '最新价', price == null ? '—' : '¥' + price.toFixed(2)) +
      kpi('均价', num(r.priceAvg) == null ? '—' : '¥' + num(r.priceAvg).toFixed(2)) +
      kpi('涨跌', ch == null ? '—' : pct(ch)) + '</div>';
    h += '<div class="card"><div class="card-h"><h3>价格走势</h3><span class="sub" id="phSub">' +
      esc(r.latestDay || '') + '</span></div><div class="card-b" id="phChart">' +
      lineChart(r.spark, (S.data.price && S.data.price.days) || []) + '</div></div>';
    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">最高价</span><span class="v">¥' +
      (num(r.priceMax) == null ? '—' : num(r.priceMax).toFixed(2)) + '</span></div>' +
      '<div class="r"><span class="k">最低价</span><span class="v">¥' +
      (num(r.priceMin) == null ? '—' : num(r.priceMin).toFixed(2)) + '</span></div>' +
      '<div class="r"><span class="k">波动</span><span class="v">' +
      (num(r.swingPct) == null ? '—' : pctPlain(r.swingPct, 1)) + '</span></div>' +
      (r.probePrice != null ? '<div class="r"><span class="k">商品页实测</span><span class="v">¥' +
        num(r.probePrice).toFixed(2) + '</span></div>' : '') +
      (r.unionPrice != null ? '<div class="r"><span class="k">联盟价</span><span class="v">¥' +
        num(r.unionPrice).toFixed(2) + (r.unionCoupon ? ' · ' + esc(r.unionCoupon) : '') + '</span></div>' : '') +
      (cost != null ? '<div class="r"><span class="k">供货价</span><span class="v">¥' +
        cost.toFixed(2) + '</span></div>' : '') +
      '<div class="r"><span class="k">成交额</span><span class="v">' + kMoney(r.amt) + '</span></div>' +
      '<div class="r"><span class="k">成交件数</span><span class="v">' + kMoney(r.qty) + '</span></div>' +
      '<div class="r"><span class="k">访客</span><span class="v">' + kMoney(r.uv) + '</span></div>' +
      '</div></div></div>';
    if (r.url) {
      h += '<div class="mc-sheet-acts" style="margin-bottom:8px">' +
        '<button class="btn" type="button" data-mc-jump="' + esc(r.skuId) + '">对标同款竞品销量</button>' +
        '<a class="btn ghost" style="text-decoration:none" href="' + esc(r.url) + '" target="_blank" rel="noopener">京东商品页 ↗</a>' +
        '</div>';
    } else {
      h += '<button class="btn" style="width:100%;margin-bottom:8px" type="button" data-mc-jump="' + esc(r.skuId) + '">对标同款竞品销量</button>';
    }
    openSheet(short(r.name, 16) || '商品详情', h);
    // 价格页默认只看「今天」，区间里只有一天、画不出走势。
    // 抽屉里单独拉一段 30 天历史当参照（按需拉，不拖累列表页）。
    loadPriceHistory(r.skuId);
  }

  async function loadPriceHistory(skuId) {
    if (!skuId) return;
    const chart = $('#phChart');
    const sub = $('#phSub');
    if (!chart) return;
    try {
      const d = await api('/mobile/price/history', {
        account: S.account === 'all' ? '' : S.account, skuId: skuId, days: 30,
      });
      if (!d || !d.ok || !d.found || !(d.spark || []).length) return;
      const sp = d.spark.filter((x) => x != null);
      if (sp.length < 2) return;
      chart.innerHTML = lineChart(d.spark, d.days || []);
      if (sub) sub.textContent = '近 ' + (d.days || []).length + ' 天';
    } catch (e) {
      /* 历史拉不到就保留原样，不打断抽屉 */
    }
  }

  function skuSheet(skuId, account) {
    const d = S.data.activity || {};
    const skus = d.skus || [];
    const s = skus.filter((x) => String(x.skuId) === String(skuId)
      && (!account || x.account === account))[0];
    if (!s) { toast('这个 SKU 不在当前区间里'); return; }
    // 抽屉列**全部报名**（「报名过」≠「现在在跑」），生效的标出来。
    // 生效名单里的 startDate/endDate 是「实际生效的那几天」，和报名原始区间
    // 不一样，所以要按 团长+活动+报名时间 认人，不能拿日期段去比。
    const signups = s.signups || s.leaders || [];
    const effKey = {};
    (s.leaders || []).forEach((l) => {
      effKey[l.cpUnionId + '|' + l.activityId + '|' + (l.optTime || '')] = 1;
    });
    const isEff = (l) => !!effKey[l.cpUnionId + '|' + l.activityId + '|' + (l.optTime || '')];
    let h = '<div class="kpis k3" style="margin-bottom:12px">' +
      kpi('下单订单量', kMoney(s.orderCnt)) +
      kpi('下单金额', yuan(s.orderGmv)) +
      kpi('完成订单量', kMoney(s.fiOrderCnt)) + '</div>';
    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">完成金额</span><span class="v">' + yuan(s.fiGmv) + '</span></div>' +
      '<div class="r"><span class="k">点击量</span><span class="v">' + kMoney(s.clicks) + '</span></div>' +
      '<div class="r"><span class="k">预估费用</span><span class="v">' + yuan(s.fee) + '</span></div>' +
      (s.payComm != null ? '<div class="r"><span class="k">付款佣金</span><span class="v">' +
        yuan(s.payComm) + '</span></div>' : '') +
      '<div class="r"><span class="k">ROI</span><span class="v">' +
      (s.roi ? s.roi.toFixed(2) : '—') + '</span></div>' +
      '</div></div></div>';
    h += '<div class="card"><div class="card-h"><h3>报名明细</h3>' +
      '<span class="sub">' + signups.length + ' 条</span></div><div class="card-b tight">' +
      '<div class="mini-table">';
    signups.forEach((l) => {
      const on = isEff(l);
      h += '<div class="r" style="align-items:flex-start">' +
        '<span class="k" style="width:auto;flex:1">' + esc(l.cpUnionName || '—') +
        (l.official ? ' <span class="tag blue">官方</span>' : '') +
        (on ? ' <span class="tag green">生效</span>' : '') + '</span>' +
        '<span class="v" style="max-width:58%">' + esc(short(l.activityName, 12)) + '<br>' +
        '<span style="color:var(--muted2);font-size:11px">' +
        esc(md(l.startDate)) + ' ~ ' + esc(md(l.endDate)) + '</span></span>' +
        '<span class="v" style="width:auto;text-align:right">' +
        (l.commission != null ? '佣金 ' + l.commission + '%<br>' : '') +
        (l.serviceFee != null ? '<span style="color:var(--muted2);font-size:11px">服务费 ' +
          l.serviceFee + '%</span>' : '') + '</span></div>';
    });
    if (!signups.length) {
      h += '<div class="r"><span class="k">报名</span><span class="v">该区间无报名记录</span></div>';
    }
    h += '</div></div></div>';
    const acts = s.acts || [];
    if (acts.length) {
      h += '<div class="card"><div class="card-h"><h3>活动维度订单</h3></div><div class="card-b tight">' +
        '<div class="mini-table">';
      acts.forEach((a) => {
        h += '<div class="r"><span class="k" style="width:auto;flex:1">' +
          esc(short(a.name, 12)) + '</span><span class="v">' +
          kMoney(a.orders) + ' 单 · ¥' + kMoney(a.gmv) + '</span></div>';
      });
      h += '</div></div></div>';
    }
    h += '<div class="card"><div class="card-b tight"><div class="mini-table">' +
      '<div class="r"><span class="k">团长数</span><span class="v">' + (s.leaderCount || 0) + ' 个</span></div>' +
      '<div class="r"><span class="k">数据源</span><span class="v">' +
      ({ db: '数据看板 SKU 级', realtime: '今日实时', ord: '订单明细', signup: '仅报名' }[s.src] || s.src) +
      '</span></div>' +
      '<div class="r"><span class="k">SKU</span><span class="v">' + esc(s.skuId) + '</span></div>' +
      '</div></div></div>';
    openSheet(s.shortName || s.name || s.skuId, h);
  }

  function profitSheet(r) {
    const rows = [
      ['商智成交金额', kMoney(r.szAmt)],
      ['成交件数', kMoney(r.qty)],
      ['前台件单价', num(r.frontPrice) == null ? '—' : '¥' + num(r.frontPrice).toFixed(2)],
      ['到手结算价', num(r.supply) == null ? '—' : '¥' + num(r.supply).toFixed(2)],
      ['到手金额', kMoney(r.arrival)],
      ['毛利/件', num(r.grossPerOrder) == null ? '—' : '¥' + num(r.grossPerOrder).toFixed(2)],
      ['毛利', kMoney(r.gross)],
      ['京准通花费', kMoney(r.jztCost)],
      ['CPS 花费', kMoney(r.cpsCost)],
      ['净利', kMoney(r.net)],
      ['净利率', pctPlain(r.netRate, 1)],
      ['类目', r.category || '—'],
      ['账号', (r.accts || []).join('、') || '—'],
    ];
    let h = '<div class="card"><div class="card-b tight"><div class="mini-table">';
    rows.forEach((x) => {
      const bad = (x[0] === '净利' && num(r.net) < 0);
      h += '<div class="r"><span class="k">' + esc(x[0]) + '</span><span class="v"' +
        (bad ? ' style="color:var(--red)"' : '') + '>' + esc(x[1]) + '</span></div>';
    });
    h += '</div></div></div>';
    h += '<button class="btn" style="width:100%" type="button" data-mc-jump="' + esc(r.skuId) + '">看同款竞品销量</button>';
    openSheet(short(r.itemName, 18) || 'SKU 利润', h);
  }

  /* ------------------------------------------------------------------ 提示 */
  // iOS Safari 不会自动提示「可安装」，给一条一次性的引导
  function installHint() {
    if (localStorage.getItem('m.hideInstall') === '1') return '';
    const ua = navigator.userAgent || '';
    const isIOS = /iPad|iPhone|iPod/.test(ua) ||
      (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
    const standalone = window.navigator.standalone === true ||
      (window.matchMedia && window.matchMedia('(display-mode: standalone)').matches);
    if (!isIOS || standalone) return '';
    return '<div class="installbar" id="installBar"><div class="ib-txt">' +
      '点底部「分享」→<b>添加到主屏幕</b>，就能像 App 一样全屏打开、秒开</div>' +
      '<button class="ib-x" type="button" data-act="hide-install" aria-label="关闭">×</button></div>';
  }

  let toastTimer = null;
  function toast(msg) {
    const t = $('#toast');
    t.textContent = msg;
    t.hidden = false;
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => { t.hidden = true; }, 2600);
  }

  /* ------------------------------------------------------------------ POP 订单 */
  function orderRange() {
    const o = S.orders;
    const today = (S.meta && S.meta.serverTime || '').slice(0, 10) || todayStr();
    if (o.preset === 'custom' && o.range) return o.range;
    if (o.preset === 'natural') return { start: today, end: today, startTime: '00:00:00', endTime: '23:59:59' };
    const n = o.preset === 'yesterday' ? 1 : o.preset === 'week' ? 7 : o.preset === 'month' ? 30 : 0;
    const end = addDays(today, o.preset === 'yesterday' ? -1 : 0);
    return { start: addDays(end, -(n || 1)), end, startTime: '16:00:00', endTime: '16:00:00' };
  }

  function orderShell() {
    const wrap = $('#ordersWrap');
    if ($('#orderSearch', wrap)) return;
    wrap.innerHTML = '<div class="order-intro"><div><div class="order-eyebrow">订单查询</div>' +
      '<h2>POP 店订单</h2></div><button class="btn ghost order-fetch" type="button" data-order-act="fetch">抓取订单</button></div>' +
      '<div class="order-job" id="orderJob" hidden></div><div id="orderWindow" class="order-window"></div>' +
      '<div id="orderSummary"></div><div id="orderStatuses" class="order-statuses"></div>' +
      '<div class="card order-products"><div class="card-b"><div class="order-products-head">' +
      '<h3>货物单量分布</h3><span id="orderProductCount"></span></div>' +
      '<div class="searchbar"><svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="11" cy="11" r="7" fill="none" stroke="currentColor" stroke-width="2"/><path d="M16.5 16.5 21 21" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>' +
      '<input id="orderSearch" type="search" placeholder="搜索商品、规格、SKU 或订单号" aria-label="搜索订单" value="' + esc(S.orders.q) + '"></div>' +
      '<p class="hint">点选货物筛选订单明细，可多选。</p><div id="orderProducts"></div></div></div>' +
      '<div id="orderList"></div>';
    paintOrderJob();
  }

  function orderTone(status) {
    if (/取消|关闭|退款/.test(status || '')) return 'muted';
    if (/待|未付款|处理中|锁定/.test(status || '')) return 'pending';
    if (/完成|签收/.test(status || '')) return 'done';
    return 'active';
  }

  function orderBadge(status) {
    return '<span class="order-badge ' + orderTone(status) + '">' + esc(status || '其他') + '</span>';
  }

  function paintOrderJob() {
    const box = $('#orderJob'), btn = $('[data-order-act="fetch"]');
    if (btn) { btn.disabled = S.orders.fetching; btn.textContent = S.orders.fetching ? '抓取中…' : '抓取订单'; }
    if (box) { box.hidden = !S.orders.jobMessage; box.textContent = S.orders.jobMessage || ''; }
  }

  function productKey(p) { return String(p.skuId || p.name || ''); }

  function orderImage(src) {
    try {
      const u = new URL(String(src || '').startsWith('//') ? 'https:' + src : src);
      if (u.protocol === 'https:' && (u.hostname === '360buyimg.com' || u.hostname.endsWith('.360buyimg.com') ||
          u.hostname === 'jd.com' || u.hostname.endsWith('.jd.com'))) {
        return '<img class="order-product-img" loading="lazy" alt="" src="' + esc(u.href) + '">';
      }
    } catch (_) { /* 无可用图片 */ }
    return '<span class="order-product-img order-product-placeholder" aria-hidden="true">货</span>';
  }

  function paintOrders() {
    const o = S.orders, d = o.data;
    if (!d) return;
    const r = orderRange(), t = d.totals || {};
    $('#orderWindow').textContent = r.start + ' ' + r.startTime + ' 至 ' + r.end + ' ' + r.endTime;
    $('#orderSummary').innerHTML = '<div class="card order-summary">' +
      '<div><span>订单数</span><strong>' + kMoney(t.orders) + '</strong></div>' +
      '<div><span>商品件数</span><strong>' + kMoney(t.items) + '</strong></div>' +
      '<div><span>实付金额</span><strong>' + yuan2(t.amount) + '</strong></div></div>' +
      ((d.missingDays || []).length ? '<div class="order-notice">所选区间有 ' +
        kMoney(d.missingDays.length) + ' 天尚无缓存，可点击抓取订单。</div>' : '');
    const statuses = d.statuses || [];
    const all = statuses.reduce((n, x) => n + (x.orders || 0), 0);
    $('#orderStatuses').innerHTML = [{ status: '', orders: all }].concat(statuses).map((s) =>
      '<button type="button" class="chip' + (o.status === s.status ? ' on' : '') +
      '" data-order-status="' + esc(s.status) + '">' +
      esc((s.status || '全部状态') + ' ' + kMoney(s.orders)) + '</button>').join('');
    const products = d.products || [];
    const sums = products.reduce((a, p) => ({ orders: a.orders + (p.orders || 0),
      items: a.items + (p.items || 0), amount: a.amount + (p.amount || 0) }), { orders: 0, items: 0, amount: 0 });
    $('#orderProductCount').textContent = products.length + ' 种 · ' + kMoney(sums.orders) + ' 单';
    const max = Math.max(1, ...products.map((p) => p.orders || 0));
    $('#orderProducts').innerHTML = (o.skus.length ? '<button type="button" class="chip order-clear" data-order-act="clear-sku">已选 ' +
      o.skus.length + ' 种 · 清除</button>' : '') + (products.length ? products.map((p, i) => {
        const selected = o.skus.includes(productKey(p));
        const tags = Object.entries(p.statusCounts || {}).map(([st, n]) =>
          '<span class="order-badge ' + orderTone(st) + '">' + esc(st) + ' ' + kMoney(n) + '</span>').join('');
        return '<button type="button" class="order-product' + (selected ? ' selected' : '') +
          '" data-order-product="' + i + '" aria-pressed="' + selected + '">' +
          '<div class="order-product-top">' + orderImage(p.img) + '<div class="order-product-title"><b>' +
          esc(p.shortSpec || p.name || p.skuId) + '</b><small>' + esc(p.name) + '</small></div>' +
          '<div class="order-product-num"><b>' + kMoney(p.orders) + '</b> 单</div></div>' +
          '<div class="order-product-meta">' + kMoney(p.items) + ' 件 · ' + yuan2(p.amount) + '</div>' +
          '<div class="order-product-bar"><i style="width:' + Math.round((p.orders || 0) * 100 / max) + '%"></i></div>' +
          '<div class="order-product-tags">' + tags + (selected ? '<span class="order-selected">已选 ✓</span>' : '') +
          '</div></button>';
      }).join('') : '<p class="hint">暂无货物数据，请检查日期、店铺或抓取缓存。</p>');
    const rows = d.rows || [];
    let h = '<button class="btn ghost order-more" type="button" data-order-act="details">' +
      (o.details ? '收起订单明细' : '查看订单明细 · ' + kMoney(d.total) + ' 单') + '</button>';
    if (o.details) {
      h += rows.map((row, i) => {
        const items = row.items || [];
        return '<button type="button" class="card order-card" data-order-row="' + i + '">' +
          '<div class="order-card-top"><span>' + esc(row.orderTime) + '</span>' + orderBadge(row.status) + '</div>' +
          '<div class="order-name">' + esc(items.length ? items[0].name || items[0].skuId : '商品') + '</div>' +
          '<div class="order-card-bottom"><span>' + kMoney(row.skuTotalNum) + ' 件</span><b>' + yuan2(row.amount) + '</b></div>' +
          '<div class="order-id">单号 ' + esc(row.orderId) + '</div></button>';
      }).join('');
      if (!rows.length) h += emptyBox('暂无订单', '请调整筛选条件。');
      if (d.hasMore) h += '<button class="btn ghost order-more" type="button" data-order-act="more">加载更多</button>';
    }
    $('#orderList').innerHTML = h;
  }

  async function loadOrders(append) {
    orderShell();
    const o = S.orders, r = orderRange(), serial = ++o.serial;
    const offset = append && o.data ? (o.data.rows || []).length : 0;
    if (!append) {
      $('#orderList').innerHTML = skeleton(3);
      $('#orderSummary').innerHTML = '';
      $('#orderStatuses').innerHTML = '';
      $('#orderProducts').innerHTML = skeleton(2);
      $('#orderProductCount').textContent = '';
    } else {
      const b = $('[data-order-act="more"]');
      if (b) { b.disabled = true; b.textContent = '加载中…'; }
    }
    try {
      const d = await api('/mobile/pop/orders', { start: r.start, end: r.end, start_time: r.startTime,
        end_time: r.endTime, account: o.account, keyword: o.q, status: o.status, sku: o.skus.join(','),
        details: o.details, offset, limit: 30 });
      if (serial !== o.serial) return;
      if (append && o.data) d.rows = (o.data.rows || []).concat(d.rows || []);
      o.data = d; o.accounts = d.accounts || []; o.account = d.account || '';
      if (S.view === 'orders') renderAccountLabel();
      paintOrders();
    } catch (e) {
      if (serial !== o.serial) return;
      if (append) { toast(e.message); paintOrders(); }
      else { o.data = null; $('#orderList').innerHTML = errBox(e.message || '订单读取失败', true); }
    }
  }

  function orderDetail(index) {
    const r = S.orders.data && (S.orders.data.rows || [])[index];
    if (!r) return;
    const items = (r.items || []).map((it) => '<div class="order-detail-item"><b>' +
      esc(it.name || it.skuId) + '</b><span>× ' + kMoney(it.num) + '</span></div>').join('');
    openSheet('订单详情', '<div class="card"><div class="card-b">' +
      '<div class="order-card-top"><span>' + esc(r.orderTime) + '</span>' + orderBadge(r.status) + '</div>' +
      '<div class="order-detail-item"><span>订单号</span><b class="order-detail-id">' + esc(r.orderId) + '</b></div>' +
      '<div class="order-detail-item"><span>店铺</span><b>' +
      esc((S.orders.accounts.find((a) => a.key === S.orders.account) || {}).label || '') + '</b></div>' +
      '<div class="order-detail-item"><span>实付金额</span><b>' + yuan2(r.amount) + '</b></div></div></div>' +
      '<div class="sec-title">商品明细</div><div class="card"><div class="card-b">' +
      (items || '暂无商品明细') + '</div></div>' +
      '<button class="btn ghost order-more" type="button" data-order-act="copy">复制订单号</button>');
    S.orders.copyId = r.orderId;
  }

  function orderDateSheet() {
    const r = orderRange();
    openSheet('选择订单日期', '<div class="card"><div class="card-b">' +
      '<div class="daterow"><label for="orderStart">开始</label><input type="date" id="orderStart" value="' + esc(r.start) + '" max="' + todayStr() + '"></div>' +
      '<div class="daterow"><label for="orderStartTime">时刻</label><input type="time" step="1" id="orderStartTime" value="' + esc(r.startTime) + '"></div>' +
      '<div class="daterow"><label for="orderEnd">结束</label><input type="date" id="orderEnd" value="' + esc(r.end) + '" max="' + todayStr() + '"></div>' +
      '<div class="daterow"><label for="orderEndTime">时刻</label><input type="time" step="1" id="orderEndTime" value="' + esc(r.endTime) + '"></div>' +
      '<p class="hint">按下单时间查询，默认截单时刻为 16:00，最长 200 天。</p></div></div>' +
      '<button class="btn order-more" type="button" data-order-act="date-apply">查看这个区间</button>');
  }

  function orderAccountSheet() {
    const o = S.orders;
    const rows = o.accounts;
    openSheet('选择 POP 店', '<div class="card"><div class="list">' + rows.map((a) =>
      '<button class="row" type="button" data-order-account="' + esc(a.key) + '">' +
      '<div class="grow"><div class="t">' + esc(a.label) + '</div></div>' +
      (o.account === a.key ? '<span class="order-selected">✓</span>' : '') + '</button>').join('') + '</div></div>');
  }

  async function fetchOrders(key) {
    const o = S.orders, r = orderRange();
    if (o.fetching) return;
    if (!o.accounts.length) { toast('请先配置 POP 店账号'); return; }
    if ((parseDay(r.end) - parseDay(r.start)) / 86400000 + 1 > 92) {
      toast('一次最多抓取 92 天'); return;
    }
    if (!key && o.account === 'all' && o.accounts.length > 1) {
      openSheet('选择要抓取的店铺', '<div class="card"><div class="list">' + o.accounts.map((a) =>
        '<button class="row" type="button" data-order-fetch-account="' + esc(a.key) + '">' +
        '<div class="grow"><div class="t">' + esc(a.label) + '</div></div></button>').join('') + '</div></div>');
      return;
    }
    key = key || (o.account === 'all' ? o.accounts[0].key : o.account);
    closeSheet();
    o.fetching = true;
    o.jobMessage = '正在启动订单抓取…';
    paintOrderJob();
    try {
      const u = new URL(API + '/pop/orders/run', location.origin);
      Object.entries({ start: r.start, end: r.end, account: key }).forEach(([k, v]) => u.searchParams.set(k, v));
      const res = await fetch(u.toString(), { method: 'POST' });
      const j = await res.json();
      if (!res.ok || !j.ok) throw new Error(j.error || '启动失败');
      o.jobMessage = '正在抓取订单…';
      paintOrderJob();
      pollOrders();
    } catch (e) {
      o.fetching = false; o.jobMessage = '抓取失败：' + e.message; paintOrderJob();
    }
  }

  function pollOrders() {
    const o = S.orders;
    clearTimeout(o.jobTimer);
    o.jobTimer = setTimeout(async () => {
      try {
        const s = await api('/mobile/pop/status');
        if (s.running) {
          o.jobMessage = s.message || '正在抓取订单…';
          paintOrderJob(); pollOrders(); return;
        }
        o.fetching = false;
        o.jobMessage = s.error ? '抓取失败：' + s.error : '订单抓取完成';
        paintOrderJob();
        o.data = null;
        if (S.view === 'orders') loadOrders(false);
      } catch (e) {
        o.fetching = false;
        o.jobMessage = '查询抓取状态失败，请稍后刷新';
        paintOrderJob();
      }
    }, 2500);
  }

  async function checkOrderJob() {
    const o = S.orders;
    if (o.fetching) return;
    try {
      const s = await api('/mobile/pop/status');
      if (s.running && !o.fetching) {
        o.fetching = true;
        o.jobMessage = s.message || '正在抓取订单…';
        paintOrderJob();
        pollOrders();
      }
    } catch (_) { /* 状态查询失败不影响查看缓存。 */ }
  }

  /* ------------------------------------------------------------------ 自定义区间 */
  function openRangeSheet() {
    const r = S.custom || curRange() || {};
    const newest = (S.meta && S.meta.newest) || todayStr();
    const h = '<div class="card"><div class="card-b">' +
      '<div class="daterow"><label>开始</label>' +
      '<input type="date" id="dtStart" value="' + esc(r.start || newest) + '" max="' + esc(newest) + '"></div>' +
      '<div class="daterow"><label>结束</label>' +
      '<input type="date" id="dtEnd" value="' + esc(r.end || newest) + '" max="' + esc(newest) + '"></div>' +
      '<p class="hint">利润按区间存缓存，选一段已经算过的区间能直接看数；' +
      '没算过的区间会提示要不要重新算。</p>' +
      '<div class="quickrow">' +
      '<button class="chip" type="button" data-preset="d7">近7天</button>' +
      '<button class="chip" type="button" data-preset="d30">近30天</button>' +
      '<button class="chip" type="button" data-preset="mtd">本月</button>' +
      '<button class="chip" type="button" data-preset="lm">上月</button>' +
      '<button class="chip" type="button" data-preset="lm2">上上月</button>' +
      '</div></div></div>' +
      '<div style="display:flex;gap:9px;margin-top:4px">' +
      '<button class="btn ghost" style="flex:1" type="button" data-act="range-cancel">取消</button>' +
      '<button class="btn" style="flex:1" type="button" data-act="range-apply">查看这个区间</button>' +
      '</div>';
    openSheet('自定义区间', h);
  }

  function applyCustomRange() {
    const s = $('#dtStart') && $('#dtStart').value;
    const e = $('#dtEnd') && $('#dtEnd').value;
    if (!s || !e) { toast('请选择开始和结束日期'); return; }
    if (s > e) { toast('开始日期不能晚于结束日期'); return; }
    S.custom = { start: s, end: e, label: md(s) + '~' + md(e) };
    S.viewRanges[S.view] = 'custom';
    closeSheet();
    renderChips();
    S.data = {};
    load(S.view, true);
  }

  /* ------------------------------------------------------------------ 加载 */
  async function load(view, force) {
    const v = VIEWS[view];
    const wrap = $('#' + view + 'Wrap');
    if (!wrap) return;
    if (view === 'orders') {
      if (force || !S.orders.data) await loadOrders(false);
      return;
    }
    if (view === 'price' && S.priceTab === 'compete') {
      if (force || !S.mc.overview) await loadCompeteOverview(!!S.mc.sku);
      else if (S.mc.sku && !S.mc.match) await loadCompeteMatch(S.mc.sku);
      else if (S.mc.sub === 'pool' && !S.mc.pool.rows.length) await loadCompetePool(true);
      else renderCompeteShell();
      return;
    }
    if (!force && S.data[view]) return;
    wrap.innerHTML = skeleton(4);
    // 利润页可能被用户点名了某个已有缓存的区间，那种情况下用它而不是顶栏区间
    const r = (view === 'profit' && S.forceRange) ? S.forceRange : curRange();
    try {
      const params = { account: S.account, start: r.start, end: r.end,
                       limit: view === 'profit' ? 300 : 80 };
      if (view === 'profit') params.scope = S.profitScope;
      // 活动页有「团长活动 / 常规推广」两个子页签，各自一个接口
      const path = (view === 'activity' && S.actTab === 'regular')
        ? '/mobile/regular' : v.api;
      let d = await api(path, params);
      // 价格页默认「今天」看的是商智实时快照；每天 08:00 前还没抓，昨天 T+1 也可能
      // 要等早上补抓。单日查到空表时自动回退到最近有数据的一天，别让页面空着。
      if (view === 'price' && r.start === r.end && !(d.rows || []).length
          && (r.start === todayStr() || r.start === addDays(todayStr(), -1))) {
        const cands = [];
        if (d.latestDataDay && d.latestDataDay < r.start) {
          cands.push({ start: d.latestDataDay, end: d.latestDataDay });
        }
        ['d3', 'd7', 'd30'].forEach((k) => {
          const x = S.ranges[k];
          if (x && x.start < r.start) cands.push(x);
        });
        for (const c of cands) {
          try {
            const fb = await api(path, { account: S.account,
              start: c.start, end: c.end, limit: params.limit });
            if (fb && fb.ok && (fb.rows || []).length) {
              const latest = (fb.rows || []).reduce(
                (m, x) => (x.latestDay && x.latestDay > m ? x.latestDay : m), '');
              fb.fallback = { requested: r.start, shown: latest || fb.end };
              d = fb;
              break;
            }
          } catch (e2) { /* 试下一个候选 */ }
        }
      }
      S.data[view] = d;
      S.data[view + 'Range'] = d.fallback
        ? { start: d.fallback.shown, end: d.fallback.shown }
        : { start: r.start, end: r.end };
      if (view === 'home') renderHome(d);
      else if (view === 'ads') renderAds(d);
      else if (view === 'profit') renderProfit(d);
      else if (view === 'price') renderPrice(d);
      else if (view === 'activity') renderActivity(d);
    } catch (e) {
      wrap.innerHTML = (view === 'price' ? priceTabBar() : '') + errBox(e.message || '未知错误', true);
    }
  }

  function refreshAll() {
    if (S.view === 'orders') return loadOrders(false);
    S.data = {};
    return Promise.all(
      ['home', 'ads', 'profit', 'price', 'activity'].map((v) => load(v, true)));
  }

  /* ------------------------------------------------------------------ 视图切换 */
  function setView(view) {
    S.view = view;
    $('#pageTitle').textContent = (view === 'price' && S.priceTab === 'compete') ? '竞品销量' : VIEWS[view].title;
    $$('.tab').forEach((b) => b.classList.toggle('on', b.dataset.view === view));
    $$('.view').forEach((s) => { s.hidden = s.id !== 'view-' + view; });
    renderAccountLabel();
    renderChips();
    window.scrollTo(0, 0);
    load(view);
    if (view === 'orders') checkOrderJob();
  }

  /* ------------------------------------------------------------------ 事件 */
  function bind() {
    // 底部标签
    $$('.tab').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));

    // 区间 chips / 竞品顶栏 chips
    $('#rangeChips').addEventListener('click', (e) => {
      const ob = e.target.closest('[data-order-range]');
      if (ob) {
        if (ob.dataset.orderRange === 'custom') { orderDateSheet(); return; }
        S.orders.preset = ob.dataset.orderRange;
        S.orders.status = '';
        S.orders.skus = [];
        renderChips();
        loadOrders(false);
        return;
      }
      const mcSub = e.target.closest('[data-mc-sub]');
      if (mcSub) {
        S.mc.sub = mcSub.dataset.mcSub;
        S.mc.sku = '';
        renderChips();
        if (S.mc.sub === 'pool') loadCompetePool(true);
        else renderCompeteShell();
        return;
      }
      const mcAct = e.target.closest('[data-mc-act]');
      if (mcAct) {
        if (mcAct.dataset.mcAct === 'pick-pool') openPoolPickerSheet();
        else if (mcAct.dataset.mcAct === 'run-fetch') runCompeteFetch();
        return;
      }
      const b = e.target.closest('[data-range]');
      if (!b) return;
      const key = b.dataset.range;
      if (key === 'custom') { openRangeSheet(); return; }
      S.viewRanges[S.view] = key;
      renderChips();
      // 利润页按「区间」走缓存，命中不了就提示去算；其余页重新拉
      S.data = {};
      load(S.view, true);
    });

    // 账号选择
    $('#acctBtn').addEventListener('click', () => {
      if (S.view === 'orders') { orderAccountSheet(); return; }
      const meta = (S.meta && S.meta.accounts) || [];
      const rows = [{ key: 'all', label: '全部账号', days: 0, latest: '' }]
        .concat(meta.map((a) => ({ key: a.key, label: a.label,
          days: a.days || 0, latest: a.latest || '' })));
      const h = '<div class="card"><div class="list">' + rows.map((a) => {
        // 副标题：这个店有没有数据、数据到哪天 —— 光列店名没有参考价值
        const sub = a.key === 'all'
          ? '所有账号合并'
          : (a.days ? a.days + ' 天 · 数据截至 ' + md(a.latest) : '暂无数据');
        return '<button class="row" type="button" data-acct="' + esc(a.key) + '">' +
          '<div class="grow"><div class="t">' + esc(a.label) + '</div>' +
          '<div class="s">' + esc(sub) + '</div></div>' +
          (a.key === S.account ? '<div class="m"><div class="mv" style="color:var(--primary)">✓</div></div>' : '') +
          '</button>';
      }).join('') + '</div></div>';
      openSheet('切换账号', h);
    });

    // 刷新：先比一次版本，服务端换了新壳就整页重载；否则只刷新数据
    $('#refreshBtn').addEventListener('click', () => {
      const b = $('#refreshBtn');
      b.classList.add('spin');
      checkVersion().then((reloading) => { if (!reloading) refreshAll(); });
      setTimeout(() => b.classList.remove('spin'), 900);
      toast('正在刷新…');
    });

    // 抽屉关闭
    $('#sheetClose').addEventListener('click', closeSheet);
    $('#sheetBackdrop').addEventListener('click', closeSheet);

    // 抽屉内 / 页面内的点击分发
    document.addEventListener('click', (e) => {
      const oa = e.target.closest('[data-order-account]');
      if (oa) {
        S.orders.account = oa.dataset.orderAccount;
        S.orders.status = '';
        S.orders.skus = [];
        closeSheet(); renderAccountLabel(); loadOrders(false); return;
      }
      const os = e.target.closest('[data-order-status]');
      if (os) { S.orders.status = os.dataset.orderStatus; loadOrders(false); return; }
      const op = e.target.closest('[data-order-product]');
      if (op) {
        const p = (S.orders.data.products || [])[Number(op.dataset.orderProduct)];
        if (!p) return;
        const key = productKey(p), list = S.orders.skus;
        S.orders.skus = list.includes(key) ? list.filter((x) => x !== key) : list.concat(key);
        loadOrders(false); return;
      }
      const orow = e.target.closest('[data-order-row]');
      if (orow) { orderDetail(Number(orow.dataset.orderRow)); return; }
      const ofa = e.target.closest('[data-order-fetch-account]');
      if (ofa) { fetchOrders(ofa.dataset.orderFetchAccount); return; }
      const oact = e.target.closest('[data-order-act]');
      if (oact) {
        const act = oact.dataset.orderAct;
        if (act === 'fetch') fetchOrders();
        else if (act === 'more') loadOrders(true);
        else if (act === 'details') { S.orders.details = !S.orders.details; loadOrders(false); }
        else if (act === 'clear-sku') { S.orders.skus = []; loadOrders(false); }
        else if (act === 'date-apply') {
          const start = $('#orderStart').value, end = $('#orderEnd').value;
          const startTime = $('#orderStartTime').value, endTime = $('#orderEndTime').value;
          if (!start || !end || start > end || end > todayStr() ||
              !startTime || !endTime || (start === end && startTime > endTime) ||
              Math.round((parseDay(end) - parseDay(start)) / 86400000) + 1 > 200) {
            toast('请选择有效日期，最长 200 天'); return;
          }
          S.orders.range = { start, end, startTime, endTime }; S.orders.preset = 'custom';
          S.orders.status = ''; S.orders.skus = [];
          closeSheet(); renderChips(); loadOrders(false);
        } else if (act === 'copy') {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(S.orders.copyId || '').then(() => toast('订单号已复制'))
              .catch(() => toast('复制失败，请长按订单号复制'));
          } else toast('请长按订单号复制');
        }
        return;
      }
      const acct = e.target.closest('[data-acct]');
      if (acct) {
        S.account = acct.dataset.acct;
        localStorage.setItem('m.acct', S.account);
        renderAccountLabel();
        closeSheet();
        S.data = {};
        load(S.view, true);
        return;
      }
      const pr = e.target.closest('[data-profit-range]');
      if (pr) {
        const p = pr.dataset.profitRange.split('_');
        S.custom = { start: p[0], end: p[1], label: md(p[0]) + '~' + md(p[1]) };
        S.viewRanges.profit = 'custom';
        renderChips();
        S.data.profit = null;
        load('profit', true);
        return;
      }
      const psc = e.target.closest('[data-profit-scope]');
      if (psc) {
        const sc = psc.dataset.profitScope === 'spend' ? 'spend' : 'all';
        if (sc !== S.profitScope) {
          S.profitScope = sc;
          S.data.profit = null;
          load('profit', true);
        }
        return;
      }
      const prow = e.target.closest('[data-profit-row]');
      if (prow) {
        const d = S.data.profit;
        const r = ((d && d.rows) || []).filter((x) => String(x.skuId) === prow.dataset.profitRow)[0];
        if (r) profitSheet(r);
        return;
      }
      const srow = e.target.closest('[data-price-row]');
      if (srow) {
        const d = S.data.price;
        const r = ((d && d.rows) || []).filter((x) => String(x.skuId) === srow.dataset.priceRow)[0];
        if (r) priceSheet(r);
        return;
      }
      const ak = e.target.closest('[data-act-sku]');
      if (ak) {
        skuSheet(ak.dataset.actSku, ak.dataset.actAcct);
        return;
      }
      if (e.target.closest('[data-act="clear-search"]')) {
        S.q.price = '';
        if (S.data.price) renderPrice(S.data.price);
        return;
      }
      if (e.target.closest('[data-act="clear-profit-search"]')) {
        S.q.profit = '';
        if (S.data.profit) renderProfit(S.data.profit);
        return;
      }
      const sort = e.target.closest('[data-sort]');
      if (sort) {
        const p = sort.dataset.sort.split(':');
        S.sort[p[0]] = p[1];
        const v = S.view;
        if (v === 'ads') renderAds(S.data.ads);
        else if (v === 'profit') renderProfit(S.data.profit);
        else if (v === 'price') renderPrice(S.data.price);
        else if (v === 'activity') renderActivity(S.data.activity);
        return;
      }
      // 价格页子页签：SKU 前台价 / 竞品销量
      const ptab = e.target.closest('[data-price-tab]');
      if (ptab) {
        const next = ptab.dataset.priceTab === 'compete' ? 'compete' : 'price';
        if (next !== S.priceTab) {
          S.priceTab = next;
          S.mc.sku = '';
          $('#pageTitle').textContent = next === 'compete' ? '竞品销量' : VIEWS.price.title;
          renderChips();
          load('price', next === 'compete' && !S.mc.overview);
        }
        return;
      }
      // 跨页直达竞品销量 / 对标某个 SKU
      const mcJump = e.target.closest('[data-mc-jump]');
      if (mcJump) {
        openCompeteFromOutside(mcJump.dataset.mcJump || '');
        return;
      }
      // 竞品页交互
      const mcOwn = e.target.closest('[data-mc-own]');
      if (mcOwn) {
        S.mc.tempKw = null; S.mc.match = null;
        loadCompeteMatch(mcOwn.dataset.mcOwn);
        return;
      }
      const mcItem = e.target.closest('[data-mc-item]');
      if (mcItem) {
        const sid = mcItem.dataset.mcItem || mcItem.getAttribute('data-mc-item');
        const list = (S.mc.match && S.mc.match.items) || [];
        let hit = list.filter((x) => String(x.skuId) === String(sid))[0];
        if (hit) { competeItemSheet(hit, true); return; }
        const own = S.mc.match && S.mc.match.own;
        if (own && String(own.skuId) === String(sid)) {
          competeItemSheet({
            skuId: own.skuId, spuId: own.skuId, skuName: own.skuName, shortName: own.shortName,
            brand: own.poolBrand, cate3: own.poolCate3, erp: own.poolErp,
            pPrice: own.poolPrice || own.ownPrice, minPrice: own.poolMinPrice, lowPrice30d: own.poolLow30d,
            stock: own.poolStock, unitPrice500g: own.unitPrice500g,
            sales7d: own.effectiveSales7d || own.ownQty7d || 0,
            estGmv7d: (own.poolPrice || own.ownPrice || 0) * (own.effectiveSales7d || own.ownQty7d || 0),
            appliedStatus: own.poolAppliedStatus || 0, appliedReason: own.poolAppliedReason || '',
            appliedSupplier: own.poolAppliedSupplier || '', history: own.history || [], isSelf: true,
          }, false);
        }
        return;
      }
      const mcPoolIt = e.target.closest('[data-mc-poolitem]');
      if (mcPoolIt) {
        const sid = mcPoolIt.dataset.mcPoolitem;
        const hit = (S.mc.pool.rows || []).filter((x) => String(x.skuId) === String(sid))[0];
        if (hit) competeItemSheet(hit, false);
        return;
      }
      const mcOwnSort = e.target.closest('[data-mc-ownsort]');
      if (mcOwnSort) { S.mc.ownSort = mcOwnSort.dataset.mcOwnsort; renderCompeteOwnListView(); return; }
      const mcScope = e.target.closest('[data-mc-scope]');
      if (mcScope) { S.mc.scope = mcScope.dataset.mcScope; loadCompeteMatch(S.mc.sku); return; }
      const mcFlag = e.target.closest('[data-mc-flag]');
      if (mcFlag) {
        const fk = mcFlag.dataset.mcFlag;
        S.mc.flags[fk] = !S.mc.flags[fk];
        loadCompeteMatch(S.mc.sku);
        return;
      }
      const mcChart = e.target.closest('[data-mc-chart]');
      if (mcChart) { S.mc.chart = mcChart.dataset.mcChart; renderCompeteMatchView(); return; }
      const mcSx = e.target.closest('[data-mc-sx]');
      if (mcSx) { S.mc.scatterX = mcSx.dataset.mcSx; renderCompeteMatchView(); return; }
      const mcRmKw = e.target.closest('[data-mc-rmkw]');
      if (mcRmKw) {
        const cur = ((S.mc.match && S.mc.match.matching && S.mc.match.matching.activeKeywords) || []).slice();
        S.mc.tempKw = cur.filter((w) => w !== mcRmKw.dataset.mcRmkw);
        loadCompeteMatch(S.mc.sku);
        return;
      }
      const mcCustom = e.target.closest('[data-mc-custom]');
      if (mcCustom) {
        closeSheet();
        mcCustomAction(mcCustom.dataset.mcCustom, mcCustom.dataset.mcComp || '');
        return;
      }
      const mcCate = e.target.closest('[data-mc-cate]');
      if (mcCate) {
        const cn = mcCate.dataset.mcCate;
        S.mc.pool.cate3 = S.mc.pool.cate3 === cn ? '' : cn;
        loadCompetePool(true);
        return;
      }
      const mcPflt = e.target.closest('[data-mc-pflt]');
      if (mcPflt) { S.mc.pool.filter = mcPflt.dataset.mcPflt; loadCompetePool(true); return; }
      const mcPsort = e.target.closest('[data-mc-psort]');
      if (mcPsort) { S.mc.pool.sort = mcPsort.dataset.mcPsort; loadCompetePool(true); return; }
      const mcPacc = e.target.closest('[data-mc-poolacc]');
      if (mcPacc) {
        S.mc.poolAccount = mcPacc.dataset.mcPoolacc;
        S.mc.day = '';
        closeSheet();
        loadCompeteOverview(!!S.mc.sku);
        return;
      }
      const mcDay = e.target.closest('[data-mc-day]');
      if (mcDay) {
        S.mc.day = mcDay.dataset.mcDay;
        closeSheet();
        loadCompeteOverview(!!S.mc.sku);
        return;
      }
      const mcAct = e.target.closest('[data-mc-act]');
      if (mcAct && !mcAct.closest('#rangeChips')) {
        const a = mcAct.dataset.mcAct;
        if (a === 'back') { S.mc.sku = ''; S.mc.tempKw = null; renderCompeteShell(); window.scrollTo(0, 0); }
        else if (a === 'pick-pool') openPoolPickerSheet();
        else if (a === 'run-fetch') runCompeteFetch();
        else if (a === 'cancel-fetch') fetch(API + '/mc-compete/cancel', { method: 'POST' }).then(() => toast('已请求取消'));
        else if (a === 'toggle-own-pool') { S.mc.ownPoolOnly = !S.mc.ownPoolOnly; renderCompeteOwnListView(); }
        else if (a === 'clear-own-q') { S.mc.ownQ = ''; renderCompeteOwnListView(); }
        else if (a === 'clear-pool-q') { S.mc.pool.q = ''; loadCompetePool(true); }
        else if (a === 'load-more') loadCompetePool(false);
        else if (a === 'save-kw') {
          const cur = ((S.mc.match && S.mc.match.matching && S.mc.match.matching.activeKeywords) || []).slice();
          mcCustomAction('set_keywords', '', cur);
        } else if (a === 'reset-kw') {
          mcCustomAction('clear_keywords', '');
        } else if (a === 'clear-excl') {
          const ex = ((S.mc.match && S.mc.match.matching && S.mc.match.matching.excluded) || []).slice();
          Promise.all(ex.map((sid) => fetch(API + '/mc-compete/custom', {
            method: 'POST', headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ own_sku: S.mc.sku, action: 'unexclude', comp_sku: sid }),
          }))).then(() => { toast('已恢复全部排除商品'); loadCompeteMatch(S.mc.sku); });
        }
        return;
      }
      // 活动页的子页签：团长活动 / 常规推广
      const atab = e.target.closest('[data-act-tab]');
      if (atab) {
        const key = atab.dataset.actTab;
        if (key !== S.actTab) {
          S.actTab = key;
          S.data.activity = null;
          load('activity', true);
        }
        return;
      }
      const preset = e.target.closest('[data-preset]');
      if (preset) {
        const r = S.ranges[preset.dataset.preset];
        if (!r) return;
        $('#dtStart').value = r.start;
        $('#dtEnd').value = r.end;
        return;
      }
      if (e.target.closest('[data-act="range-cancel"]')) { closeSheet(); return; }
      if (e.target.closest('[data-act="range-apply"]')) { applyCustomRange(); return; }
      const tab = e.target.closest('[data-tab]');
      if (tab && tab.dataset.tab) { setView(tab.dataset.tab); return; }
      if (e.target.closest('[data-act="retry"]')) { load(S.view, true); return; }
      if (e.target.closest('[data-act="run-profit"]')) { runProfit(); return; }
      if (e.target.closest('[data-act="rt-refresh"]')) { refreshRealtime(); return; }
      if (e.target.closest('[data-act="hide-install"]')) {
        localStorage.setItem('m.hideInstall', '1');
        const bar = $('#installBar');
        if (bar) bar.remove();
        return;
      }
    });

    // ── 下拉刷新
    // 之前只要往下划 78px 就触发，浏览时随手一划就刷新，很难用。
    // 现在：手指实际位移经阻尼后要达到 100px 才算触发（手指得划约 200px），
    // 并且全程有指示器反馈（箭头随进度转、过阈值变「松手刷新」、松手转圈）。
    const PTR = {
      max: 140,        // 阻尼后的最大位移
      trigger: 100,    // 触发刷新的位移
      show: 52,       // 指示器完全滑出需要的位移
      damp: 0.5,      // 阻尼系数：手指位移 × 0.5
      y: 0,           // 当前实际位移
      armed: false,    // 是否已在页面顶部开始下拉
      loading: false,
    };
    const ptrEl = $('#ptr');
    const ptrText = $('#ptrText');

    function ptrPaint() {
      const y = PTR.y;
      ptrEl.style.setProperty('--ptr-y', y + 'px');
      ptrEl.style.setProperty('--ptr-rot', Math.min(1, y / PTR.trigger) * 180 + 'deg');
      ptrEl.style.setProperty('--ptr-op', Math.min(1, y / 26).toFixed(3));
      ptrEl.style.setProperty('--ptr-scale', (0.7 + 0.3 * Math.min(1, y / PTR.trigger)).toFixed(3));
      // 正文下推量要挂在 body 上：main 是 body 的子元素，变量得从它上面继承
      document.body.style.setProperty('--ptr-push', y + 'px');
      const ready = y >= PTR.trigger;
      ptrEl.classList.toggle('ready', ready && !PTR.loading);
      ptrText.textContent = PTR.loading ? '正在刷新…'
        : (ready ? '松手刷新' : '下拉刷新');
    }
    function ptrHide() {
      PTR.y = 0;
      ptrEl.classList.remove('on', 'ready', 'loading');
      ptrEl.style.setProperty('--ptr-op', '0');
      ptrEl.style.setProperty('--ptr-y', '0px');
      ptrEl.style.setProperty('--ptr-rot', '0deg');
      document.body.style.setProperty('--ptr-push', '0px');
      document.body.classList.remove('ptr-pushing', 'ptr-dragging');
      PTR.loading = false;
      ptrText.textContent = '下拉刷新';
    }
    function ptrStartLoading() {
      PTR.loading = true;
      PTR.y = PTR.show;
      ptrEl.classList.add('loading');
      ptrEl.classList.remove('ready');
      ptrEl.style.setProperty('--ptr-y', PTR.show + 'px');
      ptrEl.style.setProperty('--ptr-op', '1');
      ptrEl.style.setProperty('--ptr-scale', '1');
      // 正文停在推下 52px 的位置，别弹回去（正在刷新）
      document.body.classList.remove('ptr-dragging');
      document.body.classList.add('ptr-pushing');
      document.body.style.setProperty('--ptr-push', PTR.show + 'px');
      ptrText.textContent = '正在刷新…';
    }

    const main = $('#main');
    let ptrStartY = 0;
    main.addEventListener('touchstart', (e) => {
      if (PTR.loading) return;
      if (document.body.classList.contains('sheet-open')) return;
      if (window.scrollY > 0) return;
      if (!e.touches || !e.touches.length) return;
      PTR.armed = true;
      ptrStartY = e.touches[0].clientY;
    }, { passive: true });

    main.addEventListener('touchmove', (e) => {
      if (!PTR.armed || PTR.loading) return;
      if (!e.touches || !e.touches.length) return;
      const raw = e.touches[0].clientY - ptrStartY;
      if (raw <= 0) {           // 往回划 → 取消
        if (PTR.y > 0) {
          PTR.y = 0;
          ptrEl.classList.remove('on');
          ptrPaint();
        }
        return;
      }
      if (window.scrollY > 0) { PTR.armed = false; return; }
      // 阻尼：越往下拉越沉，不会一划到底
      PTR.y = Math.min(PTR.max, raw * PTR.damp);
      ptrEl.classList.add('on');
      document.body.classList.add('ptr-dragging', 'ptr-pushing');
      ptrPaint();
      // 已经在下拉了，别让浏览器跟着滚
      if (e.cancelable) e.preventDefault();
    }, { passive: false });

    const ptrEnd = (e) => {
      if (!PTR.armed) return;
      PTR.armed = false;
      if (PTR.loading) return;
      document.body.classList.remove('ptr-dragging');
      if (PTR.y >= PTR.trigger) {
        ptrStartLoading();
        $('#refreshBtn').classList.add('spin');
        checkVersion().then((reloading) => (reloading ? null : refreshAll())).then(() => {
          $('#refreshBtn').classList.remove('spin');
          ptrHide();
        });
      } else {
        // 没到阈值：正文弹回去，指示器收起
        ptrEl.classList.remove('on');
        document.body.style.setProperty('--ptr-push', '0px');
        document.body.classList.remove('ptr-pushing');
        ptrHide();
      }
    };
    main.addEventListener('touchend', ptrEnd, { passive: true });
    main.addEventListener('touchcancel', ptrEnd, { passive: true });

    // 返回键 / ESC 关闭抽屉
    document.addEventListener('keydown', (e) => {
      if (e.key === 'Escape') closeSheet();
    });

    // 竞品关键词行内表单提交
    document.addEventListener('submit', (e) => {
      if (e.target && e.target.id === 'mcKwForm') {
        e.preventDefault();
        const inp = $('#mcKwInput');
        const val = inp ? inp.value.trim() : '';
        if (!val) return;
        const cur = ((S.mc.match && S.mc.match.matching && S.mc.match.matching.activeKeywords) || []).slice();
        if (cur.indexOf(val) < 0) cur.push(val);
        S.mc.tempKw = cur;
        S.mc.scope = 'smart';
        loadCompeteMatch(S.mc.sku);
      }
    });

    // 价格页 / 利润页 / 竞品页搜索：输入即过滤
    let searchTimer = null;
    let orderSearchTimer = null;
    document.addEventListener('input', (e) => {
      const id = e.target && e.target.id;
      if (id === 'orderSearch') {
        S.orders.q = e.target.value.trim();
        S.orders.serial++;
        clearTimeout(orderSearchTimer);
        orderSearchTimer = setTimeout(() => {
          S.orders.status = '';
          S.orders.skus = [];
          loadOrders(false);
        }, 300);
        return;
      }
      if (id !== 'priceSearch' && id !== 'profitSearch' && id !== 'mcOwnSearch' && id !== 'mcPoolSearch') return;
      const v = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        if (id === 'priceSearch') {
          S.q.price = v.trim();
          if (S.data.price) renderPrice(S.data.price);
        } else if (id === 'profitSearch') {
          S.q.profit = v.trim();
          if (S.data.profit) renderProfit(S.data.profit);
        } else if (id === 'mcOwnSearch') {
          S.mc.ownQ = v.trim();
          renderCompeteOwnListView();
        } else if (id === 'mcPoolSearch') {
          S.mc.pool.q = v.trim();
          loadCompetePool(true);
        }
        const box = document.getElementById(id);
        if (box) { box.focus(); box.setSelectionRange(v.length, v.length); }
      }, id === 'mcPoolSearch' ? 320 : 220);
    });
  }

  /* ------------------------------------------------------------------ 利润计算 */
  async function runProfit() {
    const r = curRange();
    const btn = $('[data-act="run-profit"]');
    if (btn) { btn.disabled = true; btn.textContent = '已启动，后台计算中…'; }
    toast('正在启动利润计算（会跑浏览器抓数）…');
    try {
      // 参数必须放 **query**：/api/profit/run 的 start/end 是普通查询参数，
      // 放 body 里 FastAPI 收不到，会直接报「日期格式不对（要 YYYY-MM-DD）」。
      const u = new URL(API + '/profit/run', location.origin);
      u.searchParams.set('account', S.account === 'all' ? 'all' : S.account);
      u.searchParams.set('accounts', S.account === 'all' ? '' : S.account);
      u.searchParams.set('start', r.start);
      u.searchParams.set('end', r.end);
      const res = await fetch(u.toString(), { method: 'POST' });
      const j = await res.json();
      if (!j.ok) { toast(j.error || '启动失败'); if (btn) btn.disabled = false; return; }
      pollProfit(j.jobId, r);
    } catch (e) {
      toast('启动失败：' + e.message);
      if (btn) btn.disabled = false;
    }
  }

  /* ------------------------------------------------------------------ 刷新今日实时
   * 与桌面端「刷新今日实时」同一个接口：POST /api/activity/run?mode=realtime
   * （桌面端在 activity_ui.js 的 actRun('realtime')）。只调 3 个轻量接口，
   * 约 5~20 秒完成。跑完把活动页重新拉一遍。
   */
  async function refreshRealtime() {
    const btn = $('[data-act="rt-refresh"]');
    if (btn) { btn.disabled = true; btn.textContent = '刷新中…'; }
    toast('正在刷新今日实时（约 5~20 秒）…');
    try {
      const u = new URL(API + '/activity/run', location.origin);
      u.searchParams.set('mode', 'realtime');
      if (S.account && S.account !== 'all') u.searchParams.set('account', S.account);
      const res = await fetch(u.toString(), { method: 'POST' });
      const j = await res.json();
      if (!j.ok) {
        toast(j.error || '启动失败');
        if (btn) { btn.disabled = false; btn.textContent = '刷新实时'; }
        return;
      }
      pollRealtime(btn);
    } catch (e) {
      toast('启动失败：' + e.message);
      if (btn) { btn.disabled = false; btn.textContent = '刷新实时'; }
    }
  }

  async function pollRealtime(btn) {
    const t0 = Date.now();
    const tick = async () => {
      try {
        const s = await api('/activity/status', {});
        if (s.active) {
          if (Date.now() - t0 < 180000) { setTimeout(tick, 2200); return; }
          toast('还在后台跑，稍后刷新看看');
        } else {
          toast('今日实时已刷新');
        }
      } catch (e) {
        toast('查询状态失败：' + e.message);
      }
      if (btn) { btn.disabled = false; btn.textContent = '刷新实时'; }
      S.data.activity = null;
      load('activity', true);
    };
    setTimeout(tick, 2200);
  }

  async function pollProfit(jobId, r) {
    const t0 = Date.now();
    const tick = async () => {
      try {
        const s = await api('/profit/status', { job: jobId, rows: 1 });
        if (s.active) {
          if (Date.now() - t0 < 60000) { setTimeout(tick, 2500); return; }
          toast('仍在后台计算，稍后回来刷新');
          return;
        }
        S.data.profit = null;
        await load('profit', true);
        toast('利润计算完成');
      } catch (e) {
        toast('查询状态失败：' + e.message);
      }
    };
    setTimeout(tick, 2500);
  }

  /* ------------------------------------------------------------------ 启动 */
  // ── 版本自检：服务端版本和本地不一致，就说明手机上是旧壳，强制重载。
  // 之前「改了前端、刷新、甚至重启容器，手机上还是老样子」就是这么来的：
  // 本地缓存（HTTP 启发式缓存 / Service Worker）把旧文件留着，不回头问服务器。
  // 注意 Capacitor 的 WebView 是常驻的，页面不会自己重新加载 ——
  // 所以除了启动时，回到前台、下拉刷新、点刷新按钮都要再查一次。
  let _verChecking = false;
  async function checkVersion() {
    if (_verChecking) return false;
    _verChecking = true;
    try {
      const vr = await fetch(API + '/mobile/version', { cache: 'no-store' });
      const v = await vr.json();
      if (v && v.build && v.build !== BUILD) {
        // 同一个版本只重载一次：万一网络不通、拿不到新文件，
        // 不能一直 reload 变成死循环
        const key = 'm.reloadedFor';
        if (sessionStorage.getItem(key) !== v.build) {
          sessionStorage.setItem(key, v.build);
          if (navigator.serviceWorker && navigator.serviceWorker.getRegistration) {
            try {
              const reg = await navigator.serviceWorker.getRegistration();
              if (reg) reg.update();
            } catch (e) { /* 忽略 */ }
          }
          location.reload();
          return true;
        }
      } else if (v && v.build === BUILD) {
        // 已经是最新版本，清掉防死循环标记，下次发布还能自动换新
        sessionStorage.removeItem('m.reloadedFor');
      }
    } catch (e) {
      // 问不到版本号就用本地这份继续跑（离线/网络问题）
    } finally {
      _verChecking = false;
    }
    return false;
  }

  async function boot() {
    bind();
    if (await checkVersion()) return;
    // 从后台切回前台（Capacitor WebView 常驻）也查一次版本
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) checkVersion();
    });
    // 下拉刷新指示器要贴在顶栏下沿，顶栏高度随区间 chips 变化，量一次更新
    const hdr = $('#top');
    const syncHdr = () => {
      document.documentElement.style.setProperty('--hdr-h', (hdr.offsetHeight || 78) + 'px');
    };
    syncHdr();
    if (window.ResizeObserver) new ResizeObserver(syncHdr).observe(hdr);
    window.addEventListener('resize', syncHdr);
    // 商品图走京东 CDN，公司网络/代理下可能拉不到；失败就藏掉，
    // 留一个占位块，列表不会因为裂图变形
    document.addEventListener('error', (e) => {
      const el = e.target;
      if (el && el.tagName === 'IMG') el.style.visibility = 'hidden';
    }, true);
    try {
      S.meta = await api('/mobile/meta');
      localStorage.setItem('m.acct', S.account);
    } catch (e) {
      toast('无法连接服务：' + e.message);
    }
    buildRanges();
    renderAccountLabel();
    setView('home');

    if ('serviceWorker' in navigator) {
      navigator.serviceWorker.register('sw.js', { scope: './' }).catch(() => {});
    }
  }

  boot();
})();
