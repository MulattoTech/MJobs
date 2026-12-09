/* Read the isolated Orchestrator status without opening or controlling the app. */
(() => {
  "use strict";
  const byId = id => document.getElementById(id);
  const panel = byId("orchestratorProfilePanel");
  const status = byId("orchestratorProfileStatus");
  const counts = byId("orchestratorProfileCounts");
  const check = byId("orchestratorProfileCheck");
  const labels = {
    working: "Working", reviewing: "Reviewing", awaiting_review: "Awaiting review",
    needs_attention: "Needs attention", idle: "Idle", finished: "Exited or finished", other: "Other or status pending",
  };
  let pending = false;

  function render(data) {
    panel.hidden = data.state === "not_linked";
    if (panel.hidden) return;
    const state = {
      closed: "Profile closed", unconfigured: "Unconfigured · 0 MJobs sessions",
      observing: data.complete ? "Live session status" : "Live session status · partial view",
      unavailable: "Orchestrator status unavailable",
    };
    status.textContent = state[data.state] || state.unavailable;
    status.classList.toggle("warn", data.state === "unavailable" || data.complete === false);
    const markup = data.state === "observing" && data.counts
      ? '<div class="ledger-summary">' + Object.entries(labels).map(([key, label]) => {
          const count = data.counts[key];
          const value = Number.isInteger(count) && count >= 0 ? count.toLocaleString() : "—";
          return `<div><small>${label}</small><strong>${value}</strong></div>`;
        }).join("") + '</div><p class="progress-disclaimer">Session status is reported by Orchestrator. Verified requirement acceptance is below.</p>'
      : "";
    window.MJobsMissionView.render(counts, markup);
    const stamp = data.observed_at ? new Date(data.observed_at).toLocaleTimeString() : "";
    check.textContent = [data.version, stamp && "Checked " + stamp].filter(Boolean).join(" · ");
  }

  async function refresh() {
    if (pending || document.hidden) return;
    pending = true;
    try {
      const response = await fetch("/api/orchestrator-profile", {cache: "no-store", signal: AbortSignal.timeout(10000)});
      if (!response.ok) throw Error("profile read failed");
      render(await response.json());
    } catch (_) {
      if (!panel.hidden) render({state: "unavailable"});
    } finally {
      pending = false;
    }
  }

  void refresh();
  setInterval(refresh, 10000);
  document.addEventListener("visibilitychange", refresh);
})();
