/* ============================================================================
 * 京东广告运营 · 移动版 —— Service Worker
 * 策略：
 *   - 应用外壳（html/css/js/图标）预缓存，弱网下秒开；
 *   - 接口请求 network-first，断网时回落到上次缓存（宁可看旧数据，也不要白屏）；
 *   - 静态资源 cache-first + 后台更新。
 * 改版记得把 VERSION 加 1，否则老壳会一直发下去。
 * ========================================================================== */
const VERSION = 'm4';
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
  e.waitUntil(
    caches.open(SHELL_CACHE)
      // 单个资源 404 不该让整个安装失败
      .then((c) => Promise.allSettled(SHELL.map((u) => c.add(u))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(
        keys.filter((k) => k !== SHELL_CACHE && k !== DATA_CACHE)
            .map((k) => caches.delete(k))
      ))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', (e) => {
  const req = e.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Service Worker 自身不缓存，避免更新卡住
  if (url.pathname.endsWith('/sw.js')) return;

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
      fetch(req)
        .then((res) => {
          if (res && res.ok) {
            const copy = res.clone();
            caches.open(SHELL_CACHE).then((c) => c.put(req, copy));
          }
          return res;
        })
        .catch(() => caches.match(req))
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
