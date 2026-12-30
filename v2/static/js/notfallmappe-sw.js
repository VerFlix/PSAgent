// Service Worker für die Offline-Kopie der Notfallmappe (Parität 22, Konzept Abschnitt 7).
//
// Er kümmert sich nur um eine Adresse: die neueste Notfallmappe. Ist der Server erreichbar,
// kommt sie vom Server; sonst aus dem Gerätespeicher. Aktualisiert wird auf Nachricht der Seite
// („refresh“), mit ETag, damit eine unveränderte Mappe nicht erneut übertragen wird.
//
// Gelöscht wird die Kopie auf Nachricht der Seite („clear“) und wenn der Server den Zugriff
// verbietet (403: Recht entzogen, #173). Zwei Fälle zählen nicht dazu:
// - Umleitung zur Anmeldung: Abgemeldet ist nicht verboten, die Kopie wird bei Ausfall gebraucht.
// - 403 auf einem Vereinsgerät: Die Kopie gehört dort zum Gerät, nicht zur angemeldeten Person.
"use strict";

const CACHE = "psagent-notfallmappe-v1";
const PDF = new URL("mappe/neueste.pdf", self.registration.scope).pathname;

self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil(self.clients.claim()));

async function clear() {
  await caches.delete(CACHE);
}

function accessWithdrawn(response) {
  return response.status === 403 && !response.headers.has("X-PSAgent-Vereinsgeraet");
}

async function refresh() {
  const cache = await caches.open(CACHE);
  const cached = await cache.match(PDF);
  const headers = {};
  if (cached && cached.headers.get("ETag")) {
    headers["If-None-Match"] = cached.headers.get("ETag");
  }
  let response;
  try {
    response = await fetch(PDF, {
      credentials: "same-origin",
      headers,
      redirect: "manual",
      cache: "no-store",
    });
  } catch (error) {
    return "offline";
  }
  if (response.status === 304) {
    return "unchanged";
  }
  const type = response.headers.get("Content-Type") || "";
  if (response.status === 200 && type.startsWith("application/pdf")) {
    await cache.put(PDF, response);
    return "updated";
  }
  if (accessWithdrawn(response)) {
    await clear();
    return "forbidden";
  }
  return "failed";
}

async function status() {
  const cached = await (await caches.open(CACHE)).match(PDF);
  return cached ? cached.headers.get("X-Notfallmappe-Stand") || "" : "";
}

const COMMANDS = {
  refresh: refresh,
  status: async () => "status",
  clear: () => clear().then(() => "removed"),
};

self.addEventListener("message", (event) => {
  if (!Object.hasOwn(COMMANDS, event.data)) {
    return;
  }
  event.waitUntil(
    COMMANDS[event.data]().then(async (result) => {
      if (event.source) {
        event.source.postMessage({ notfallmappe: result, stand: await status() });
      }
    })
  );
});

async function answer(request) {
  let response;
  try {
    response = await fetch(request);
  } catch (error) {
    const cached = await (await caches.open(CACHE)).match(PDF);
    return cached || Response.error();
  }
  if (accessWithdrawn(response)) {
    await clear();
  }
  return response;
}

self.addEventListener("fetch", (event) => {
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin || url.pathname !== PDF || event.request.method !== "GET") {
    return;
  }
  event.respondWith(answer(event.request));
});
