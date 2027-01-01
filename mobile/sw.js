/* ============================================================================
 * 京东广告运营 · 移动版 —— Service Worker
 * 策略：
 *   - 应用外壳（html/css/js/图标）预缓存，弱网下秒开；
 *   - 接口请求 network-first，断网时回落到上次缓存（宁可看旧数据，也不要白屏）；
 *   - 静态资源 cache-first + 后台更新。
 * 改版记得把 VERSION 加 1，否则老壳会一直发下去。
 * ========================================================================== */
const VERSION = 'm16';
const SHELL_CACHE = 'jdroi-shell-' + VERSION;
const DATA_CACHE = 'jdroi-data-' + VERSION;

const SHELL = [
  './',
  './index.html',
  './app.css',
  './app.js',
  './manifest.webmanifest',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './icons/icon-maskable-512.png',
  './icons/apple-touch-icon.png',
];

// 外壳（html/css/js）：改了要立刻生效，不能等缓存过期
const FRESH_FILES = ['index.html', 'app.css', 'app.js', 'manifest.webmanifest'];

self.addEventListener('install', (e) => {
  e.waitUntil((async () => {
    const c = await caches.open(SHELL_CACHE);
    // 关键：必须绕过浏览器 HTTP 缓存（cache: 'reload'）去拿线上文件。
    // 之前用 c.add(u) 走默认缓存模式，手机里旧的 app.js 还在「启发式缓存」
    // 有效期内，就会原样被重新收进新版本的 SW 缓存，版本号怎么升都没用。
    await Promise.allSettled(SHELL.map(async (u) => {
      try {
        const res = await fetch(u, { cache: 'reload' });
        if (res && res.ok) await c.put(new Request(u), res);
      } catch (_) { /* 单个资源 404 不该让整个安装失败 */ }
    }));
    await self.skipWaiting();
  })());
});

self.addEventListener('activate', (e) => {
  e.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(
      keys.filter((k) => k !== SHELL_CACHE && k !== DATA_CACHE)
          .map((k) => caches.delete(k))
    );
    await self.clients.claim();
    // 已打开的旧页面强制重载一次，让新壳立刻生效（只在 SW 升级时发生一次）
    try {
      const cs = await self.clients.matchAll({ type: 'window', includeUncontrolled: true });
      cs.forEach((c) => { c.navigate(c.url).catch(() => {}); });
    } catch (_) { /* 忽略 */ }
  })());
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Service Worker 自身不缓存，避免更新卡住
  if (url.pathname.endsWith('/sw.js')) return;

  // 订单与抓取状态包含经营信息，离线缓存不保存这些响应。
  if (url.pathname.includes('/api/mobile/pop/') ||
      url.pathname.includes('/api/pop/orders')) return;

  // 接口：network-first，断网回落缓存
  if (url.pathname.indexOf('/api/') >= 0) {
    e.respondWith(
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(DATA_CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req).then((hit) => hit || new Response(
          JSON.stringify({ ok: false, error: '当前离线，显示的是上次缓存的数据' }),
          { status: 503, headers: { 'content-type': 'application/json' } }
        )))
    );
    return;
  }

  // 外壳：network-first（改了马上生效），断网回落到缓存
  // 图标等静态资源：cache-first + 后台更新
  const pathname = new URL(req.url).pathname;
  // 目录形式（/phone/）就是 index.html
  const fname = pathname.endsWith('/') ? 'index.html' : pathname.split('/').pop();
  const isFresh = FRESH_FILES.indexOf(fname) >= 0;
  if (isFresh) {
    e.respondWith(
      // no-cache：每次都向服务器校验（有 etag，没改只回 304），
      // 绕过旧 HTTP 缓存条目，保证「刷新即最新」
      fetch(req, { cache: 'no-cache' })
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(SHELL_CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req).then((hit) => hit || Response.error()))
    );
    return;
  }

  e.respondWith(
    caches.match(req).then((hit) => {
      const net = fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(SHELL_CACHE).then((c) => c.put(req, copy));
        }
        return res;
      }).catch(() => hit);
      return hit || net;
    })
  );
});
