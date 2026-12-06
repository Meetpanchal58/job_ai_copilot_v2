/**
 * Drop-in Refresh Jobs button for web/artifact/template.html.
 * Triggers .github/workflows/refresh-jobs.yml via GitHub workflow_dispatch,
 * polls the workflow run status, and reloads the page once complete.
 *
 * Usage: include <script src="refresh_widget.js"></script> before </body>
 * in web/artifact/template.html (or inline it during build_artifact.py).
 */
(function () {
  const OWNER = "Meetpanchal58";
  const REPO = "job_ai_copilot_v2";
  const WORKFLOW_FILE = "refresh-jobs.yml";
  const BRANCH = "main";
  const TOKEN_KEY = "jobradar.gh_token.v1";

  function createUI() {
    const bar = document.createElement("div");
    bar.id = "jobradar-refresh-bar";
    bar.style.cssText =
      "position:fixed;bottom:18px;right:18px;z-index:9999;display:flex;align-items:center;gap:8px;" +
      "background:#111827;color:#f9fafb;padding:8px 12px;border-radius:999px;" +
      "box-shadow:0 8px 24px rgba(0,0,0,0.22);font-family:system-ui,-apple-system,sans-serif;font-size:13px;";

    const btn = document.createElement("button");
    btn.id = "jobradar-refresh-btn";
    btn.textContent = "↻ Refresh Jobs";
    btn.style.cssText =
      "background:#2563eb;color:#fff;border:none;padding:6px 12px;border-radius:999px;" +
      "cursor:pointer;font-weight:600;font-size:13px;";

    const status = document.createElement("span");
    status.id = "jobradar-refresh-status";
    status.style.cssText = "color:#d1d5db;font-size:12px;display:none;";

    const resetBtn = document.createElement("button");
    resetBtn.textContent = "Token";
    resetBtn.title = "Set or clear GitHub PAT (Actions: write)";
    resetBtn.style.cssText =
      "background:transparent;color:#9ca3af;border:1px solid #374151;padding:4px 8px;" +
      "border-radius:999px;cursor:pointer;font-size:11px;";

    resetBtn.onclick = () => {
      const current = localStorage.getItem(TOKEN_KEY) || "";
      const next = prompt(
        "Enter a GitHub Fine-Grained PAT with Actions (Read & Write) on " +
          OWNER + "/" + REPO + " (leave blank to clear):",
        current
      );
      if (next === null) return;
      if (next.trim()) {
        localStorage.setItem(TOKEN_KEY, next.trim());
        setStatus("Token saved", false);
      } else {
        localStorage.removeItem(TOKEN_KEY);
        setStatus("Token cleared", false);
      }
    };

    function setStatus(msg, busy) {
      status.textContent = msg;
      status.style.display = msg ? "inline" : "none";
      btn.disabled = !!busy;
      btn.style.opacity = busy ? "0.65" : "1";
    }

    async function ghFetch(path, token, opts = {}) {
      const res = await fetch(`https://api.github.com/repos/${OWNER}/${REPO}${path}`, {
        ...opts,
        headers: {
          Accept: "application/vnd.github+json",
          Authorization: `Bearer ${token}`,
          "X-GitHub-Api-Version": "2022-11-28",
          ...(opts.headers || {}),
        },
      });
      if (!res.ok) {
        const text = await res.text();
        throw new Error(`GitHub API ${res.status}: ${text.slice(0, 140)}`);
      }
      return res.status === 204 ? null : res.json();
    }

    btn.onclick = async () => {
      let token = localStorage.getItem(TOKEN_KEY);
      if (!token) {
        token = prompt(
          "To trigger the collector workflow from GitHub Pages, paste a GitHub Fine-Grained PAT " +
            "(Actions: Read & Write on " + OWNER + "/" + REPO + "). It is stored only in your browser:"
        );
        if (!token || !token.trim()) return;
        token = token.trim();
        localStorage.setItem(TOKEN_KEY, token);
      }

      try {
        setStatus("Triggering workflow...", true);
        const dispatchTime = new Date().toISOString();
        await ghFetch(`/actions/workflows/${WORKFLOW_FILE}/dispatches`, token, {
          method: "POST",
          body: JSON.stringify({ ref: BRANCH }),
        });

        setStatus("Waiting for runner...", true);
        let runId = null;
        for (let i = 0; i < 40; i++) {
          await new Promise((r) => setTimeout(r, 5000));
          const runs = await ghFetch(
            `/actions/workflows/${WORKFLOW_FILE}/runs?branch=${BRANCH}&per_page=5`,
            token
          );
          const match = (runs.workflow_runs || []).find(
            (r) => r.event === "workflow_dispatch" && r.created_at >= dispatchTime.slice(0, 19)
          );
          if (!match) continue;
          runId = match.id;
          if (match.status === "completed") {
            if (match.conclusion === "success") {
              setStatus("Updated! Reloading...", true);
              setTimeout(() => location.reload(), 2000);
              return;
            }
            throw new Error(`Workflow ${match.conclusion}`);
          }
          setStatus(`Running (${match.status})...`, true);
        }
        setStatus(runId ? "Still running in GitHub Actions..." : "Triggered; check Actions tab.", false);
      } catch (err) {
        setStatus(err.message || "Refresh failed", false);
      }
    };

    bar.appendChild(btn);
    bar.appendChild(status);
    bar.appendChild(resetBtn);
    document.body.appendChild(bar);
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", createUI);
  } else {
    createUI();
  }
})();
