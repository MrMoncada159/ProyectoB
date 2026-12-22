/**
 * Thin browser DOM bootstrap wiring user interactions to api_client and pure renderers.
 * Contains zero quantitative calculations and zero direct external network calls.
 */

import { createApiClient } from "./api_client.mjs";
import { isValidIsoUtc, validateImageFile } from "./guards.mjs";
import {
  renderAnalysisPanel,
  renderErrorBanner,
  renderImmutableSnapshot,
  renderLeagueBoardAndGate,
  renderLeagueSelector,
  renderManualGeminiResult,
  renderMetricsAndCalibration,
  renderSignalsHistory,
  renderSystemStatusBar,
} from "./renderers.mjs";
import { createInitialState, reduceState } from "./state.mjs";

function byId(doc, id) {
  return doc.getElementById(id);
}

function setHtml(doc, id, html) {
  const node = byId(doc, id);
  if (node) {
    node.innerHTML = html;
  }
}

export function initApp(doc = globalThis.document, win = globalThis.window, apiClient = null) {
  const client = apiClient ?? createApiClient(win.fetch.bind(win));
  let state = createInitialState();

  function render() {
    setHtml(doc, "global-error", renderErrorBanner(state.globalError));
    setHtml(
      doc,
      "system-status-bar",
      renderSystemStatusBar(state.systemStatus, state.leagueWarnings)
    );
    setHtml(
      doc,
      "league-selector",
      renderLeagueSelector(state.leagues, state.activeLeagueId)
    );
    setHtml(doc, "league-board", renderLeagueBoardAndGate(state.leagueStatus));
    setHtml(doc, "analysis-results", renderAnalysisPanel(state.lastAnalysis));
    setHtml(doc, "gemini-result", renderManualGeminiResult(state.lastManualAudit));
    setHtml(doc, "signals-history", renderSignalsHistory(state.signalsResponse));
    setHtml(doc, "snapshot-viewer", renderImmutableSnapshot(state.selectedSignal));
    setHtml(doc, "metrics-panel", renderMetricsAndCalibration(state.metrics));

    const asOfInput = byId(doc, "input-as-of-utc");
    if (asOfInput && !asOfInput.value && state.asOfUtc) {
      asOfInput.value = state.asOfUtc;
    }
    const reviewAtInput = byId(doc, "review-at-utc");
    if (reviewAtInput && !reviewAtInput.value && state.asOfUtc) {
      reviewAtInput.value = state.asOfUtc;
    }
  }

  function dispatch(action) {
    state = reduceState(state, action);
    render();
  }

  function readAsOfUtc() {
    const input = byId(doc, "input-as-of-utc");
    const raw = input ? input.value.trim() : "";
    return raw || state.asOfUtc;
  }

  function currentHistoryFilters() {
    const statusEl = byId(doc, "filter-status");
    const verdictEl = byId(doc, "filter-verdict");
    const gameEl = byId(doc, "filter-game-id");
    return {
      as_of_utc: readAsOfUtc(),
      status: statusEl ? statusEl.value : "",
      verdict: verdictEl ? verdictEl.value : "",
      game_id: gameEl ? gameEl.value.trim() : "",
      limit: 200,
      offset: 0,
    };
  }

  async function refreshSystem() {
    const [status, leagues] = await Promise.all([
      client.getSystemStatus(),
      client.listLeagues(),
    ]);
    dispatch({ type: "SET_SYSTEM_STATUS", payload: status });
    dispatch({ type: "SET_LEAGUES", payload: leagues });
  }

  async function refreshLeagueSlices() {
    const asOf = readAsOfUtc();
    if (!asOf) {
      return;
    }
    const lid = state.activeLeagueId;
    const [leagueStatus, signals, metrics] = await Promise.all([
      client.getLeagueStatus(lid, asOf),
      client.listSignals(lid, currentHistoryFilters()),
      client.getMetrics(lid, asOf),
    ]);
    dispatch({ type: "SET_LEAGUE_STATUS", payload: leagueStatus });
    dispatch({ type: "SET_SIGNALS", payload: signals });
    dispatch({ type: "SET_METRICS", payload: metrics });
  }

  async function runSafe(task) {
    dispatch({ type: "CLEAR_ERROR" });
    dispatch({ type: "SET_BUSY", payload: true });
    try {
      await task();
    } catch (err) {
      const errorPayload =
        err && typeof err === "object"
          ? {
              errorCode: err.errorCode ?? "client_error",
              message: err.message ?? String(err),
            }
          : { errorCode: "client_error", message: String(err) };
      dispatch({ type: "SET_ERROR", payload: errorPayload });
    } finally {
      dispatch({ type: "SET_BUSY", payload: false });
    }
  }

  async function bootstrap() {
    await runSafe(async () => {
      await refreshSystem();
      await refreshLeagueSlices();
    });
  }

  byId(doc, "btn-refresh-system")?.addEventListener("click", () => {
    void runSafe(refreshSystem);
  });

  byId(doc, "btn-apply-asof")?.addEventListener("click", () => {
    void runSafe(async () => {
      const next = readAsOfUtc();
      if (!isValidIsoUtc(next)) {
        throw { errorCode: "invalid_as_of_utc", message: "Usa formato ISO-8601 UTC terminado en Z." };
      }
      dispatch({ type: "SET_AS_OF_UTC", payload: next });
      await refreshLeagueSlices();
    });
  });

  byId(doc, "league-selector")?.addEventListener("click", (event) => {
    const target = event.target.closest("[data-league-id]");
    if (!target) {
      return;
    }
    const nextLeague = target.getAttribute("data-league-id");
    if (!nextLeague || nextLeague === state.activeLeagueId) {
      return;
    }
    dispatch({ type: "SELECT_LEAGUE", payload: nextLeague });
    void runSafe(refreshLeagueSlices);
  });

  byId(doc, "btn-analyze-slate")?.addEventListener("click", () => {
    void runSafe(async () => {
      const asOf = readAsOfUtc();
      const payload = {
        as_of_utc: asOf,
        include_alternates: Boolean(byId(doc, "analyze-alternates")?.checked),
        manual_override: Boolean(byId(doc, "analyze-override")?.checked),
      };
      const result = await client.analyzeSlate(state.activeLeagueId, payload);
      dispatch({ type: "SET_ANALYSIS", payload: result });
      await refreshSystem();
      await refreshLeagueSlices();
    });
  });

  byId(doc, "analyze-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const gameId = byId(doc, "analyze-game-id")?.value.trim() ?? "";
      if (!gameId) {
        throw { errorCode: "validation_error", message: "Ingresa game_id para analisis individual." };
      }
      const newsRaw = byId(doc, "analyze-news")?.value.trim() ?? "";
      const payload = {
        game_id: gameId,
        as_of_utc: readAsOfUtc(),
        include_alternates: Boolean(byId(doc, "analyze-alternates")?.checked),
        news_text: newsRaw || null,
        manual_override: Boolean(byId(doc, "analyze-override")?.checked),
      };
      const result = await client.analyzeGame(state.activeLeagueId, payload);
      dispatch({ type: "SET_ANALYSIS", payload: result });
      await refreshSystem();
      await refreshLeagueSlices();
    });
  });

  byId(doc, "gemini-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const fileInput = byId(doc, "gemini-image");
      const file = fileInput && fileInput.files && fileInput.files.length > 0 ? fileInput.files[0] : null;
      const check = validateImageFile(file);
      if (!check.ok) {
        throw { errorCode: "invalid_image", message: check.reason };
      }
      const formData = new FormData();
      formData.set("game_id", byId(doc, "gemini-game-id")?.value.trim() ?? "");
      formData.set("home_team", byId(doc, "gemini-home")?.value.trim() ?? "");
      formData.set("away_team", byId(doc, "gemini-away")?.value.trim() ?? "");
      formData.set("tipoff_utc", byId(doc, "gemini-tipoff")?.value.trim() ?? "");
      formData.set("as_of_utc", readAsOfUtc());
      formData.set("news_text", byId(doc, "gemini-news")?.value.trim() ?? "");
      formData.set("math_passed", String(Boolean(byId(doc, "gemini-math-passed")?.checked)));
      formData.set("manual_override", String(Boolean(byId(doc, "gemini-override")?.checked)));
      const sigIdRaw = byId(doc, "gemini-signal-id")?.value.trim() ?? "";
      if (sigIdRaw) {
        formData.set("signal_id", sigIdRaw);
      }
      if (file) {
        formData.set("image", file);
      }
      const result = await client.runManualGeminiAudit(state.activeLeagueId, formData);
      dispatch({ type: "SET_MANUAL_AUDIT", payload: result });
      await refreshSystem();
    });
  });

  byId(doc, "history-filter-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const signals = await client.listSignals(state.activeLeagueId, currentHistoryFilters());
      dispatch({ type: "SET_SIGNALS", payload: signals });
    });
  });

  byId(doc, "btn-refresh-history")?.addEventListener("click", () => {
    void runSafe(async () => {
      const signals = await client.listSignals(state.activeLeagueId, currentHistoryFilters());
      dispatch({ type: "SET_SIGNALS", payload: signals });
    });
  });

  byId(doc, "btn-refresh-metrics")?.addEventListener("click", () => {
    void runSafe(async () => {
      const metrics = await client.getMetrics(state.activeLeagueId, readAsOfUtc());
      dispatch({ type: "SET_METRICS", payload: metrics });
      const status = await client.getLeagueStatus(state.activeLeagueId, readAsOfUtc());
      dispatch({ type: "SET_LEAGUE_STATUS", payload: status });
    });
  });

  byId(doc, "settle-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const sigId = Number(byId(doc, "settle-signal-id")?.value);
      const homeScore = Number(byId(doc, "settle-home-score")?.value);
      const awayScore = Number(byId(doc, "settle-away-score")?.value);
      const settledAt = byId(doc, "settle-at-utc")?.value.trim() ?? "";
      const settled = await client.settleSignal(state.activeLeagueId, sigId, {
        home_score: homeScore,
        away_score: awayScore,
        settled_at_utc: settledAt,
      });
      dispatch({ type: "SET_SELECTED_SIGNAL", payload: settled });
      await refreshSystem();
      await refreshLeagueSlices();
    });
  });

  byId(doc, "calibration-review-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const payload = {
        calibration_reviewed: Boolean(byId(doc, "review-approved")?.checked),
        reviewer_note: byId(doc, "review-note")?.value.trim() ?? "",
        reviewed_at_utc: byId(doc, "review-at-utc")?.value.trim() || readAsOfUtc(),
      };
      await client.recordCalibrationReview(state.activeLeagueId, payload);
      await refreshSystem();
      await refreshLeagueSlices();
    });
  });

  doc.addEventListener("click", (event) => {
    const btn = event.target.closest("[data-action]");
    if (!btn) {
      return;
    }
    const action = btn.getAttribute("data-action");
    if (action === "inspect-signal") {
      const sigId = btn.getAttribute("data-signal-id");
      if (sigId) {
        void runSafe(async () => {
          const sig = await client.getSignal(state.activeLeagueId, Number(sigId));
          dispatch({ type: "SET_SELECTED_SIGNAL", payload: sig });
        });
      }
    } else if (action === "prefill-gemini") {
      const gameIdInput = byId(doc, "gemini-game-id");
      const tipInput = byId(doc, "gemini-tipoff");
      const sigInput = byId(doc, "gemini-signal-id");
      const mathInput = byId(doc, "gemini-math-passed");
      if (gameIdInput) {
        gameIdInput.value = btn.getAttribute("data-game-id") ?? "";
      }
      if (tipInput) {
        tipInput.value = btn.getAttribute("data-tipoff") ?? "";
      }
      if (sigInput) {
        sigInput.value = btn.getAttribute("data-signal-id") ?? "";
      }
      if (mathInput) {
        mathInput.checked = btn.getAttribute("data-math-passed") === "true";
      }
    } else if (action === "prefill-settle") {
      const sigInput = byId(doc, "settle-signal-id");
      if (sigInput) {
        sigInput.value = btn.getAttribute("data-signal-id") ?? "";
      }
    }
  });

  render();
  void bootstrap();
  return { getState: () => state, bootstrap };
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  document.addEventListener("DOMContentLoaded", () => {
    initApp(document, window);
  });
}
