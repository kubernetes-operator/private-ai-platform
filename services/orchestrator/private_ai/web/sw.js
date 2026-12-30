// 앱 화면 파일만 캐시한다. API·로그인(/api, /v1, /auth) 응답과 대화 내용은 절대 캐시하지 않는다.
const CACHE = "private-ai-shell-v1";
const SHELL = ["/", "/static/app.js", "/static/app.css", "/static/icon.svg", "/static/icon-192.png", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  const path = url.pathname;
  const shell = path === "/" || SHELL.includes(path);
  if (!shell || url.search) return;  // 로그인 콜백(?code=) 등은 네트워크로
  // 네트워크 우선(최신 화면), 실패 시 캐시(오프라인일 때 화면만 표시)
  e.respondWith(fetch(e.request).then((r) => {
    const copy = r.clone();
    if (r.ok) caches.open(CACHE).then((c) => c.put(e.request, copy));
    return r;
  }).catch(() => caches.match(e.request)));
});
