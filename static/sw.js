/* AI 단톡방 서비스 워커
 * - Chrome Android 등에서 PWA(앱 설치) 조건을 충족하기 위한 최소 서비스 워커.
 * - 채팅 페이지·API 응답은 절대 캐시하지 않고 네트워크로 그대로 통과시킨다.
 * - 아이콘·매니페스트 같은 정적 자산만 캐시해 앱 아이콘 표시를 빠르게 한다.
 */
const CACHE_NAME = "ai-group-chat-static-v1";
const PRECACHE_URLS = [
  "/manifest.json",
  "/static/icon.svg",
  "/static/icon-192.png",
  "/static/icon-512.png",
];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches
      .open(CACHE_NAME)
      .then((cache) => cache.addAll(PRECACHE_URLS))
      .catch(() => undefined)
      .then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
      )
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (event) => {
  const req = event.request;
  if (req.method !== "GET") return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  const isStaticAsset =
    url.pathname === "/manifest.json" ||
    url.pathname.startsWith("/static/");

  if (!isStaticAsset) {
    // 화면(/), API(/api/...), /healthz 등은 캐시 없이 네트워크 패스스루.
    event.respondWith(fetch(req));
    return;
  }

  // 정적 자산은 캐시 우선, 없으면 네트워크에서 받아 캐시에 저장.
  event.respondWith(
    caches.match(req).then((cached) => {
      if (cached) return cached;
      return fetch(req).then((res) => {
        if (res && res.ok) {
          const copy = res.clone();
          caches.open(CACHE_NAME).then((cache) => cache.put(req, copy));
        }
        return res;
      });
    })
  );
});
