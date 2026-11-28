// Loaded in <head> before the page renders, so a chosen theme never flashes.
// "kfm-theme" = "light" | "dark"; missing = follow the operating system.
(function () {
  try {
    var t = localStorage.getItem("kfm-theme");
    if (t === "light" || t === "dark") document.documentElement.dataset.theme = t;
  } catch (e) { /* storage blocked: follow the system */ }
})();
