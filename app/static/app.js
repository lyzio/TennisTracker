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
