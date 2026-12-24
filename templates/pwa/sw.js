{% load static %}// Solo guarda la pantalla de "sin conexion". Nunca se cachean paginas con datos de usuarios.
const CACHE = "menteclara-v1";
const SIN_CONEXION = "{% url 'sin_conexion' %}";

self.addEventListener("install", function (event) {
  event.waitUntil(caches.open(CACHE).then(function (cache) { return cache.add(SIN_CONEXION); }));
  self.skipWaiting();
});

self.addEventListener("activate", function (event) {
  event.waitUntil(self.clients.claim());
});

self.addEventListener("push", function (event) {
  const aviso = event.data ? event.data.json() : {};
  const opciones = {
    body: aviso.cuerpo || "",
    icon: "{% static 'images/pwa/icon-192.png' %}",
    data: { url: aviso.url || "{% url 'app_inicio' %}" },
  };
  if (aviso.etiqueta) {
    opciones.tag = aviso.etiqueta;
    opciones.renotify = true;
  }
  event.waitUntil(self.registration.showNotification(aviso.titulo || "MenteClara", opciones));
});

self.addEventListener("notificationclick", function (event) {
  event.notification.close();
  const destino = new URL(event.notification.data.url, self.location.origin);
  if (destino.origin !== self.location.origin) {
    return;
  }
  event.waitUntil(
    self.clients.matchAll({ type: "window", includeUncontrolled: true }).then(function (ventanas) {
      const abierta = ventanas.find(function (v) { return "navigate" in v && "focus" in v; });
      if (!abierta) {
        return self.clients.openWindow(destino.href);
      }
      return abierta.focus().then(function () { return abierta.navigate(destino.href); })
        .catch(function () { return self.clients.openWindow(destino.href); });
    })
  );
});

self.addEventListener("fetch", function (event) {
  if (event.request.mode !== "navigate") {
    return;
  }
  event.respondWith(fetch(event.request).catch(function () { return caches.match(SIN_CONEXION); }));
});
