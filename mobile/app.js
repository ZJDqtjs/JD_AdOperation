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
    profitScope: 'all',  // 利润页行集口径：all=全部商品（默认） / spend=仅投放 SKU
    custom: null,         // 利润页自定义区间 {start, end}
    ranges: {},
    meta: null,
    data: {},
    busy: false,
    sort: { ads: 'cost', profit: 'net', price: 'amt', act: 'fiOrderCnt', reg: 'gmv' },
    q: { price: '', profit: '' },   // 价格页 / 利润页搜索词
  };

  // 构建标记：每次改动前端都顺手 +1，页面上能看到当前是哪个版本。
  // 遇到「我刷新了但没变化」时，先看这里 —— 如果还是旧号，说明手机
  // 拿的是本地缓存，不是服务端没更新。
  // 注意：index.html 里 app.js / app.css 的 ?v= 也要同步改成这个号
  // （旧缓存条目是按完整 URL 存的，换 URL 才能强制绕过它）。
  const BUILD = 'b20261227-1';

  const VIEWS = {
    home: { title: '概览', api: '/mobile/overview' },
    ads: { title: '广告效果', api: '/mobile/ads' },
    profit: { title: '月度利润', api: '/mobile/profit' },
    price: { title: 'SKU 前台价', api: '/mobile/price' },
    activity: { title: '团长活动', api: '/mobile/activity' },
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

  function renderPrice(d) {
    let h = '';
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
          (r.img ? '<img class="thumb" loading="lazy" src="' + esc(r.img) + '" alt="">' : '') +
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
  // 活动 SKU 行右侧主数跟着当前排序口径走：之前固定显示下单量，
  // 选「按成交件数」排时列出来的是下单量 3/9/45/60/14，看不出是按成交件数降序。
  const ACT_MAIN = {
    fiOrderCnt: { label: '成交', val: (s) => kMoney(s.fiOrderCnt) },
    orderCnt: { label: '下单', val: (s) => kMoney(s.orderCnt) },
    fiGmv: { label: '完成额', val: (s) => yuan(s.fiGmv) },
    orderGmv: { label: '下单额', val: (s) => yuan(s.orderGmv) },
    clicks: { label: '点击', val: (s) => kMoney(s.clicks) },
  };
  function actRowMain(s, key) {
    const head = ACT_MAIN[key] || ACT_MAIN.fiOrderCnt;
    let sub = '';
    if (key === 'fiOrderCnt') {
      sub = '下单 ' + kMoney(s.orderCnt) + ' · ' + yuan(s.orderGmv);
    } else if (key === 'orderCnt') {
      sub = '成交 ' + kMoney(s.fiOrderCnt) + ' · ' + yuan(s.orderGmv);
    } else if (key === 'fiGmv' || key === 'orderGmv') {
      sub = '下单 ' + kMoney(s.orderCnt) + ' · 成交 ' + kMoney(s.fiOrderCnt);
    } else {
      sub = '下单 ' + kMoney(s.orderCnt) + ' · ' + yuan(s.orderGmv) +
        ' · 成交 ' + kMoney(s.fiOrderCnt);
    }
    return '<div class="m"><div class="mv"><i class="ml">' + head.label + '</i>' +
      head.val(s) + '</div><div class="ms">' + sub + '</div></div>';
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
      const actKey = S.sort.act || 'fiOrderCnt';
      sortRows(skus, 'act:' + actKey).forEach((s) => {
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
          actRowMain(s, actKey) +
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
      h += '<a class="btn ghost" style="display:flex;text-decoration:none;margin:0 auto 8px" ' +
        'href="' + esc(r.url) + '" target="_blank" rel="noopener">在京东打开商品页</a>';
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
      wrap.innerHTML = errBox(e.message || '未知错误', true);
    }
  }

  function refreshAll() {
    S.data = {};
    return Promise.all(
      ['home', 'ads', 'profit', 'price', 'activity'].map((v) => load(v, true)));
  }

  /* ------------------------------------------------------------------ 视图切换 */
  function setView(view) {
    S.view = view;
    $('#pageTitle').textContent = VIEWS[view].title;
    $$('.tab').forEach((b) => b.classList.toggle('on', b.dataset.view === view));
    $$('.view').forEach((s) => { s.hidden = s.id !== 'view-' + view; });
    renderChips();
    window.scrollTo(0, 0);
    load(view);
  }

  /* ------------------------------------------------------------------ 事件 */
  function bind() {
    // 底部标签
    $$('.tab').forEach((b) => b.addEventListener('click', () => setView(b.dataset.view)));

    // 区间 chips
    $('#rangeChips').addEventListener('click', (e) => {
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

    // 价格页 / 利润页搜索：输入即过滤（前端过滤，不再打接口）
    let searchTimer = null;
    document.addEventListener('input', (e) => {
      const id = e.target && e.target.id;
      if (id !== 'priceSearch' && id !== 'profitSearch') return;
      const v = e.target.value;
      clearTimeout(searchTimer);
      searchTimer = setTimeout(() => {
        if (id === 'priceSearch') {
          S.q.price = v.trim();
          if (S.data.price) renderPrice(S.data.price);
        } else {
          S.q.profit = v.trim();
          if (S.data.profit) renderProfit(S.data.profit);
        }
        const box = document.getElementById(id);
        if (box) { box.focus(); box.setSelectionRange(v.length, v.length); }
      }, 220);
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
