if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js");

(() => {
  const box = document.getElementById("install");
  const button = document.getElementById("install-button");
  const installed = matchMedia("(display-mode: standalone)").matches || navigator.standalone;
  if (!box || installed) return;

  // Chrome, Edge and Android offer their own install dialog.
  let prompt = null;
  addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    prompt = e;
    box.hidden = button.hidden = false;
  });
  button.addEventListener("click", async () => {
    await prompt.prompt();
    box.hidden = true;
  });

  // iPhone and iPad have no dialog, so show how to do it.
  const ios = /iPhone|iPad|iPod/.test(navigator.userAgent) ||
    (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
  if (ios) box.hidden = document.getElementById("install-ios").hidden = false;
})();

// Place field: use the saved spelling, and ask "Did you mean ...?" when the typed place looks like a typo of one.
(() => {
  const key = (s) => s.toLowerCase().replace(/[^\p{L}\p{N}]/gu, "");
  const alike = (a, b) => {  // 0..1, from the edit distance
    if (!a.length && !b.length) return 1;
    let prev = Array.from({ length: b.length + 1 }, (_, j) => j);
    for (let i = 1; i <= a.length; i++) {
      const row = [i];
      for (let j = 1; j <= b.length; j++)
        row[j] = Math.min(prev[j] + 1, row[j - 1] + 1, prev[j - 1] + (a[i - 1] === b[j - 1] ? 0 : 1));
      prev = row;
    }
    return 1 - prev[b.length] / Math.max(a.length, b.length);
  };
  document.querySelectorAll("input[data-place]").forEach((input) => {
    const saved = [...document.querySelectorAll("#saved-places option")].map((o) => o.value);
    const hint = document.createElement("p");
    hint.className = "muted";
    hint.hidden = true;
    input.closest("label").after(hint);
    const check = () => {
      hint.hidden = true;
      const k = key(input.value);
      if (!k) return;
      const exact = saved.find((n) => key(n) === k);
      if (exact) { input.value = exact; return; }
      const near = saved.find((n) => alike(k, key(n)) >= 0.85);
      if (!near) return;
      hint.textContent = "";
      hint.append(`Did you mean “${near}”? `);
      const yes = document.createElement("button"), no = document.createElement("button");
      yes.type = no.type = "button";
      yes.textContent = `Use “${near}”`;
      no.textContent = "Keep what I typed";
      yes.onclick = () => { input.value = near; hint.hidden = true; };
      no.onclick = () => { hint.hidden = true; };
      hint.append(yes, " ", no);
      hint.hidden = false;
    };
    input.addEventListener("change", check);
  });
})();

// Match pictures: shrink them in the browser first (about 1600 px, JPEG), so a phone photo of 5 MB becomes a few hundred kB.
document.querySelectorAll("form[data-photo]").forEach((form) => {
  form.addEventListener("submit", async (e) => {
    const file = form.querySelector("input[type=file]").files[0];
    if (!file || !window.createImageBitmap || !window.fetch) return;      // no support: the plain form still works
    e.preventDefault();
    const button = form.querySelector("button");
    button.disabled = true;
    try {
      const bitmap = await createImageBitmap(file);
      const scale = Math.min(1, 1600 / Math.max(bitmap.width, bitmap.height));
      const canvas = document.createElement("canvas");
      canvas.width = Math.round(bitmap.width * scale);
      canvas.height = Math.round(bitmap.height * scale);
      canvas.getContext("2d").drawImage(bitmap, 0, 0, canvas.width, canvas.height);
      const blob = await new Promise((ok) => canvas.toBlob(ok, "image/jpeg", 0.82));
      const data = new FormData();
      data.append("csrf", form.querySelector("[name=csrf]").value);
      data.append("photo", blob, "photo.jpg");
      const r = await fetch(form.action, { method: "POST", body: data });
      location.href = r.url || location.href;
      location.reload();
    } catch (err) {
      button.disabled = false;
      form.submit();                                                       // let the server say what is wrong
    }
  });
});

// "Share the result as a picture": the phone's share sheet when it can share files, otherwise a normal download.
document.querySelectorAll("a[data-share]").forEach((link) => {
  link.addEventListener("click", async (e) => {
    if (!navigator.canShare || !window.fetch) return;
    try {
      const blob = await (await fetch(link.href)).blob();
      const file = new File([blob], link.dataset.share, { type: "image/png" });
      if (!navigator.canShare({ files: [file] })) return;
      e.preventDefault();
      await navigator.share({ files: [file] });
    } catch (err) { /* cancelled or not possible: the link works as a download */ }
  });
});

// Read-only fields with a link in them: select everything when tapped, so it is easy to copy.
document.querySelectorAll("input[data-select]").forEach((i) => i.addEventListener("focus", () => i.select()));
