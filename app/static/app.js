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
