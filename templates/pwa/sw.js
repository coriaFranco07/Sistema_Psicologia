// Solo guarda la pantalla de "sin conexion". Nunca se cachean paginas con datos de usuarios.
const CACHE = "menteclara-v1";
const SIN_CONEXION = "{% url 'sin_conexion' %}";

self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE).then(function (cache) { return cache.add(SIN_CONEXION); }));
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("fetch", function (event) {
  if (event.request.mode !== "navigate") {
    return;
  }
  event.respondWith(fetch(event.request).catch(function () { return caches.match(SIN_CONEXION); }));
});
