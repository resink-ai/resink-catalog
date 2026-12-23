// The shell opens this page first and comes back to it with ?error=... when the engine cannot start or stops.
(function () {
  var err = new URLSearchParams(location.search).get("error");
  if (!err) return;
  var parts = err.split("\n\n");
  var status = document.getElementById("status");
  status.textContent = parts[0];
  status.setAttribute("role", "alert");
  document.body.classList.add("failed");
  if (parts.length > 1) {
    var d = document.getElementById("detail");
    d.textContent = parts.slice(1).join("\n\n");
    d.hidden = false;
  }
})();
