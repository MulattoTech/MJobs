(() => {
  "use strict";
  const $ = id => document.getElementById(id);
  let pending = false;
  const shown = value => value == null || value === "" ? "Unknown" : String(value);
  function pairs(id, entries) {
    const fragment = document.createDocumentFragment();
    for (const [label, value] of entries) {
      const dt = document.createElement("dt");
      const dd = document.createElement("dd");
      dt.textContent = label;
      dd.textContent = shown(value);
      fragment.append(dt, dd);
    }
    $(id).replaceChildren(fragment);
  }
  function render(state) {
    const git = state.git || {};
    const live = state.monitor || {};
    const codex = live.codex || {};
    pairs("checkout", [
      ["Branch", git.branch], ["HEAD", git.head], ["Recorded origin/main", git.origin_main],
      ["Uncommitted paths", git.dirty_count], ["Worktrees", git.worktree_count],
      ["Ahead / behind recorded origin", shown(git.ahead) + " / " + shown(git.behind)],
    ]);
    pairs("activity", [
      ["Observation", codex.recent_activity ? "Recent token event; process state unverified" : "No recent token event; process state unverified"],
      ["Model / effort", shown(codex.model) + " / " + shown(codex.effort)],
      ["Last token event", codex.last_token_at],
      ["Recorded total tokens", codex.total_tokens],
      ["Recorded cached input tokens", codex.cached_input_tokens],
      ["Historical child session files", codex.child_session_records],
      ["Last recorded account usage", codex.recorded_used_percent == null ? "Unknown" :
        codex.recorded_used_percent + "% used" + (codex.window_minutes ? " in a " + codex.window_minutes + "-minute window" : " (window unknown)")],
    ]);
    $("activity-note").textContent = "Session files are historical records, not active-agent counts. Account usage may be stale. No agents are controlled by this view.";
    const counters = live.categories || {};
    $("categories").textContent = ["PRODUCT", "TEST", "BOOKKEEPING", "OPERATIONS"].map(key => (counters[key] || 0) + " " + key.toLowerCase()).join(" · ");
    const fragment = document.createDocumentFragment();
    for (const commit of (Array.isArray(live.recent_commits) ? live.recent_commits : []).slice(0, 30)) {
      const row = document.createElement("div");
      row.className = "commit";
      for (const field of ["sha", "subject", "category"]) {
        const cell = document.createElement(field === "sha" ? "code" : "span");
        cell.textContent = shown(commit[field]);
        row.append(cell);
      }
      fragment.append(row);
    }
    $("commits").replaceChildren(fragment);
    $("coordination").textContent = JSON.stringify(state.coordination || {}, null, 2);
    $("checked").textContent = "Last checked: " + shown(state.time);
  }
  async function refresh() {
    if (pending) return;
    pending = true;
    $("refresh").disabled = true;
    try {
      const response = await fetch("/api/state", {cache:"no-store"});
      if (!response.ok) throw new Error("HTTP " + response.status);
      const data = await response.json();
      if (data.monitor_only !== true) throw new Error("Observer response required");
      render(data);
      $("status").textContent = "Read-only observations";
    } catch (error) {
      $("status").textContent = "Refresh unavailable; previous observations retained. " + error.message;
    } finally {
      pending = false;
      $("refresh").disabled = false;
    }
  }
  $("refresh").addEventListener("click", refresh);
  refresh();
  setInterval(() => { if (!document.hidden) refresh(); }, 8000);
})();
