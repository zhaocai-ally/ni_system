/* v2.23.0 · PWA Service Worker
   ⚠ 刻意不缓存 HTML 与 /api/*：页面内联了全部 CSS/JS，服务端已用 ETag +
     前端版本自刷新保证拿到最新代码。SW 若缓存 HTML 反而会让「免强刷」失效。
   只缓存图标 / manifest（cache-first + 版本化 cache 名），activate 清旧缓存。 */
var CACHE = 'ni-risk-shell-v1';
var SHELL = ['/static/icon.svg', '/static/icon-192.png',
             '/static/icon-512.png', '/static/manifest.webmanifest'];

self.addEventListener('install', function(e){
  e.waitUntil(caches.open(CACHE).then(function(c){ return c.addAll(SHELL); })
    .then(function(){ return self.skipWaiting(); }).catch(function(){}));
});
self.addEventListener('activate', function(e){
  e.waitUntil(caches.keys().then(function(keys){
    return Promise.all(keys.filter(function(k){ return k !== CACHE; })
      .map(function(k){ return caches.delete(k); }));
  }).then(function(){ return self.clients.claim(); }));
});
self.addEventListener('fetch', function(e){
  var req = e.request;
  if(req.method !== 'GET') return;
  var u = new URL(req.url);
  if(u.origin !== self.location.origin) return;
  if(u.pathname.indexOf('/api/') === 0) return;        // 行情/账本一律走网络
  if(u.pathname === '/' || u.pathname === '/index.html'
     || u.pathname === '/ui') return;                   // 页面本身走网络（ETag）
  if(u.pathname.indexOf('/static/') !== 0) return;
  e.respondWith(
    caches.match(req).then(function(hit){
      return hit || fetch(req).then(function(res){
        if(res && res.ok){
          var cp = res.clone();
          caches.open(CACHE).then(function(c){ c.put(req, cp); });
        }
        return res;
      }).catch(function(){ return hit; });
    })
  );
});
