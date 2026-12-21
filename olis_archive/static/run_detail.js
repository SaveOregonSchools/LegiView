"use strict";

const refreshForm = document.getElementById("run-refresh-form");
const refreshSeconds = Number(refreshForm.dataset.refreshSeconds);
if (Number.isInteger(refreshSeconds) && refreshSeconds > 0 && refreshSeconds <= 900) {
  const refreshTimer = window.setTimeout(() => window.location.reload(), refreshSeconds * 1000);
  // Leave enough time to edit even a one-second interval or use the account menu.
  function pauseRefresh(message) {
    window.clearTimeout(refreshTimer);
    document.getElementById("refresh-status").textContent = message;
  }
  refreshForm.addEventListener("focusin", () => pauseRefresh(
    "Auto-refresh is paused while editing. Save to apply the refresh rate."
  ));
  document.querySelector(".user-menu")?.addEventListener("toggle", event => {
    if (event.currentTarget.open) {
      pauseRefresh("Auto-refresh is paused. Use Refresh to resume updates.");
    }
  });
}
