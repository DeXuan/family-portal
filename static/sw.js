/* ==========================================================================
   家庭服务门户 — Service Worker (PWA)
   策略：
     * 壳资源（HTML/CSS/JS/图标/清单）→ cache-first + 后台更新（秒开）
     * /api/*  → 永不缓存（健康数据必须实时；离线时由前端降级提示）
     * 页面导航 → network-first，失败回退缓存壳（离线仍可看到卡片列表框架）
   ========================================================================== */
'use strict';

var CACHE_NAME = 'portal-shell-1.2.0';
var SHELL = [
  './',
  './index.html',
  './css/style.css',
  './js/app.js',
  './manifest.webmanifest',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './icons/apple-touch-icon.png'
];

self.addEventListener('install', function (event) {
  event.waitUntil(
    caches.open(CACHE_NAME).then(function (cache) {
      // 逐个添加：任一资源失败不阻塞安装（例如旧版本尚未提供新文件）
      return Promise.all(SHELL.map(function (url) {
        return cache.add(new Request(url, { cache: 'reload' })).catch(function () {});
      }));
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (event) {
  event.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.map(function (k) {
        if (k !== CACHE_NAME) return caches.delete(k);
        return null;
      }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (event) {
  var req = event.request;
  if (req.method !== 'GET') return;

  var url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // API 永不缓存 —— 健康状态必须实时
  if (url.pathname.indexOf('/api/') === 0) return;

  // 页面导航：network-first，离线回退壳
  if (req.mode === 'navigate') {
    event.respondWith(
      fetch(req).then(function (resp) {
        var copy = resp.clone();
        caches.open(CACHE_NAME).then(function (c) { c.put('./index.html', copy); });
        return resp;
      }).catch(function () {
        return caches.match('./index.html').then(function (hit) {
          return hit || caches.match('./');
        });
      })
    );
    return;
  }

  // 静态资源：cache-first + 后台刷新
  event.respondWith(
    caches.match(req).then(function (hit) {
      var network = fetch(req).then(function (resp) {
        if (resp && resp.status === 200) {
          var copy = resp.clone();
          caches.open(CACHE_NAME).then(function (c) { c.put(req, copy); });
        }
        return resp;
      }).catch(function () { return hit; });
      return hit || network;
    })
  );
});