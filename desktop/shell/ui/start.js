// The start page: "Starting the catalog…" while the engine starts; a plain message, "Restart engine" and the
// engine's own output behind "Details" when it could not start or stopped. The app asks through two commands that
// only this page may use (engine_status, restart_engine).
(function () {
  var invoke = window.__TAURI_INTERNALS__ && window.__TAURI_INTERNALS__.invoke;
  var starting = document.getElementById("starting");
  var failed = document.getElementById("failed");
  var button = document.getElementById("restart");

  function show(s) {
    var isFailed = s.phase === "failed";
    starting.hidden = isFailed;
    failed.hidden = !isFailed;
    if (isFailed) {
      document.getElementById("message").textContent = s.message;
      document.getElementById("detail").textContent = s.detail;
      button.disabled = false;
    }
  }

  function poll() {
    if (!invoke) return;
    invoke("engine_status").then(function (s) {
      show(s);
      setTimeout(poll, s.phase === "failed" ? 1000 : 250);
    }, function () {
      setTimeout(poll, 1000);
    });
  }

  button.addEventListener("click", function () {
    button.disabled = true;
    show({ phase: "starting" });
    invoke("restart_engine");
  });
  poll();
})();
