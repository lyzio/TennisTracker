// Notifications on this device: ask permission, subscribe, tell the server.
(() => {
  const box = document.getElementById("push");
  if (!box) return;
  const state = document.getElementById("push-state");
  const on = document.getElementById("push-on");
  const off = document.getElementById("push-off");
  const csrf = box.dataset.csrf;
  const supported = "serviceWorker" in navigator && "PushManager" in window && "Notification" in window;
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent);
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone;

  if (!supported) {
    state.textContent = ios && !installed
      ? "On iPhone, first tap Share, then Add to Home Screen. Open the app from the home screen and come back here."
      : "This browser cannot show notifications.";
    return;
  }

  const bytes = (s) => {
    const pad = "=".repeat((4 - (s.length % 4)) % 4);
    const raw = atob((s + pad).replace(/-/g, "+").replace(/_/g, "/"));
    return Uint8Array.from(raw, (c) => c.charCodeAt(0));
  };
  const post = (path, data) => {
    const body = new FormData();
    body.append("csrf", csrf);
    for (const k in data) body.append(k, data[k]);
    return fetch(path, { method: "POST", body, credentials: "same-origin" });
  };

  const show = (subscribed) => {
    on.hidden = subscribed;
    off.hidden = !subscribed;
    state.textContent = subscribed ? "On for this device." :
      Notification.permission === "denied" ? "Blocked. Allow notifications for this site in the browser settings." : "Off for this device.";
  };
  const current = async () => (await navigator.serviceWorker.ready).pushManager.getSubscription();
  current().then((s) => show(!!s));

  on.addEventListener("click", async () => {
    on.disabled = true;
    try {
      if (await Notification.requestPermission() !== "granted") return show(false);
      const key = (await (await fetch("/push/key", { credentials: "same-origin" })).json()).key;
      const reg = await navigator.serviceWorker.ready;
      const sub = (await reg.pushManager.getSubscription()) ||
        await reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: bytes(key) });
      const j = sub.toJSON();
      const r = await post("/push/subscribe", { endpoint: j.endpoint, p256dh: j.keys.p256dh, auth: j.keys.auth });
      if (!r.ok) { await sub.unsubscribe(); state.textContent = (await r.json()).error || "Could not turn on."; return; }
      show(true);
    } catch (e) {
      state.textContent = "Could not turn on notifications here.";
    } finally { on.disabled = false; }
  });

  off.addEventListener("click", async () => {
    const sub = await current();
    if (sub) { await post("/push/unsubscribe", { endpoint: sub.endpoint }); await sub.unsubscribe(); }
    show(false);
  });
})();
