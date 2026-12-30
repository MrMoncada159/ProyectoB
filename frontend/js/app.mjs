/**
 * Thin browser DOM bootstrap wiring user interactions to api_client, localStorage
 * preferences, accessible tabs, and pure renderers.
 * Contains zero quantitative calculations and zero direct external network calls.
 */

import { createApiClient } from "./api_client.mjs";
import {
  formatFriendlyApiError,
  renderGlobalStatusBanner,
  renderGlossaryAccordion,
  renderHighProbQuotaNotice,
  renderLoadingProgressBanner,
  renderScheduleFeedback,
  renderSimpleSignalCards,
} from "./explainers.mjs";
import { formatLeagueLabel, formatUtcTimestamp } from "./formatters.mjs";
import {
  evaluateSafeReadiness,
  isValidIsoUtc,
  validateImageFile,
} from "./guards.mjs";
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
import {
  clearUiPreferences,
  createInitialState,
  loadUiPreferences,
  reduceState,
  saveUiPreferences,
} from "./state.mjs";

function byId(doc, id) {
  return doc.getElementById(id);
}

function setHtml(doc, id, html) {
  const node = byId(doc, id);
  if (node) {
    node.innerHTML = html;
  }
}

function getStorageSafe(win) {
  try {
    return win && win.localStorage ? win.localStorage : null;
  } catch {
    return null;
  }
}

function syncGameSelect(doc, scheduledGames, selectedGameId, scheduleDateFilter = "") {
  const select = byId(doc, "simple-game-select");
  if (!select) {
    return;
  }
  while (select.firstChild) {
    select.removeChild(select.firstChild);
  }
  if (!Array.isArray(scheduledGames) || scheduledGames.length === 0) {
    const emptyOpt = doc.createElement("option");
    emptyOpt.value = "";
    emptyOpt.textContent = scheduleDateFilter
      ? `Sin partidos programados para ${scheduleDateFilter} (UTC)`
      : "Sin partidos programados disponibles";
    select.appendChild(emptyOpt);
    select.disabled = true;
    return;
  }
  select.disabled = false;
  for (const game of scheduledGames) {
    const opt = doc.createElement("option");
    opt.value = String(game.game_id ?? "");
    const home = game.home_team_name || game.home_team_id || "Local";
    const away = game.away_team_name || game.away_team_id || "Visitante";
    const when = formatUtcTimestamp(game.tipoff_utc);
    opt.textContent = `${home} vs ${away} · ${when}`;
    select.appendChild(opt);
  }
  if (selectedGameId) {
    select.value = selectedGameId;
  }
}

function syncViewTabs(doc, viewMode) {
  const isAdvanced = viewMode === "advanced";
  const tabSimple = byId(doc, "tab-simple");
  const tabAdvanced = byId(doc, "tab-advanced");
  const panelSimple = byId(doc, "panel-simple");
  const panelAdvanced = byId(doc, "panel-advanced");

  if (tabSimple) {
    tabSimple.classList.toggle("is-active", !isAdvanced);
    tabSimple.setAttribute("aria-selected", isAdvanced ? "false" : "true");
    tabSimple.setAttribute("tabindex", isAdvanced ? "-1" : "0");
  }
  if (tabAdvanced) {
    tabAdvanced.classList.toggle("is-active", isAdvanced);
    tabAdvanced.setAttribute("aria-selected", isAdvanced ? "true" : "false");
    tabAdvanced.setAttribute("tabindex", isAdvanced ? "0" : "-1");
  }
  if (panelSimple) {
    panelSimple.hidden = isAdvanced;
  }
  if (panelAdvanced) {
    panelAdvanced.hidden = !isAdvanced;
  }
}

const ANALYSIS_LOADING_ACTIONS = new Set([
  "analyze_slate",
  "analyze_game",
  "analyze_high_prob_slate",
  "analyze_high_prob_game",
  "analyze_adv_slate",
  "analyze_adv_game",
]);

function syncButtonLoading(doc, id, { isLoading, idleLabel, loadingLabel, disabled = false }) {
  const btn = byId(doc, id);
  if (!btn) {
    return;
  }
  while (btn.firstChild) {
    btn.removeChild(btn.firstChild);
  }
  btn.classList.toggle("is-loading", Boolean(isLoading));
  if (isLoading) {
    btn.disabled = true;
    btn.setAttribute("aria-busy", "true");
    const spinner = doc.createElement("span");
    spinner.className = "btn-spinner";
    spinner.setAttribute("aria-hidden", "true");
    btn.appendChild(spinner);
    btn.appendChild(doc.createTextNode(loadingLabel));
  } else {
    btn.disabled = Boolean(disabled);
    btn.removeAttribute("aria-busy");
    btn.appendChild(doc.createTextNode(idleLabel));
  }
}

export function initApp(doc = globalThis.document, win = globalThis.window, apiClient = null) {
  const client = apiClient ?? createApiClient(win.fetch.bind(win));
  const storage = getStorageSafe(win);
  let activeTask = false;
  let budgetLoading = false;
  let state = reduceState(createInitialState(), {
    type: "HYDRATE_UI_PREFS",
    payload: loadUiPreferences(storage),
  });

  function persistPrefs() {
    saveUiPreferences(storage, {
      viewMode: state.viewMode,
      practiceBankrollInput: state.practiceBankroll !== null ? state.practiceBankrollInput : "",
      practiceCurrency: state.practiceCurrency,
    });
  }

  function renderReadinessNote() {
    const note = byId(doc, "simple-readiness-note");
    if (!note) {
      return;
    }
    const label = formatLeagueLabel(state.activeLeagueId);
    if (!state.leagueStatus || !state.leagueStatus.go_live_gate) {
      note.textContent = `Consultando estado de ${label}...`;
      return;
    }
    const safeGate = evaluateSafeReadiness(state.leagueStatus.go_live_gate);
    if (safeGate.status === "LISTA_PARA_OPERAR") {
      note.textContent = `${label}: LISTA_PARA_OPERAR — Cumple las 4 condiciones del Go-Live Gate.`;
    } else {
      note.textContent = `${label}: EN_PRUEBAS (Paper Trading / simulacion). No apostar dinero real.`;
    }
  }

  function render() {
    syncViewTabs(doc, state.viewMode);
    setHtml(doc, "global-error", renderErrorBanner(state.globalError));
    setHtml(
      doc,
      "global-status-banner",
      renderGlobalStatusBanner(state.systemStatus, state.leagueStatus, state.leagueWarnings)
    );
    setHtml(
      doc,
      "system-status-bar",
      renderSystemStatusBar(state.systemStatus, state.leagueWarnings)
    );
    const leagueTabsHtml = renderLeagueSelector(state.leagues, state.activeLeagueId);
    setHtml(doc, "simple-league-selector", leagueTabsHtml);
    setHtml(doc, "league-selector", leagueTabsHtml);
    renderReadinessNote();

    const bankrollInput = byId(doc, "practice-bankroll");
    if (bankrollInput && bankrollInput.value !== state.practiceBankrollInput) {
      bankrollInput.value = state.practiceBankrollInput;
    }
    const currencySelect = byId(doc, "practice-currency");
    if (currencySelect && currencySelect.value !== state.practiceCurrency) {
      currencySelect.value = state.practiceCurrency;
    }
    const bankrollErr = byId(doc, "practice-bankroll-error");
    if (bankrollErr) {
      bankrollErr.textContent = state.practiceBankrollError ?? "";
    }

    const dateInput = byId(doc, "simple-schedule-date");
    if (dateInput && dateInput.value !== state.scheduleDateFilter) {
      dateInput.value = state.scheduleDateFilter;
    }
    const action = state.loadingAction;
    const isBusy = Boolean(state.busy);
    const isAnalysisBusy = ANALYSIS_LOADING_ACTIONS.has(action);
    const isHighProb = state.analysisMode === "high_prob_alternates";

    const loadingBarHtml = renderLoadingProgressBanner(action, state.loadingMessage);
    setHtml(doc, "simple-loading-bar", loadingBarHtml);
    setHtml(doc, "advanced-loading-bar", loadingBarHtml);

    syncButtonLoading(doc, "btn-refresh-system", {
      isLoading: action === "refresh_system",
      idleLabel: "Actualizar estado",
      loadingLabel: "Actualizando estado...",
      disabled: isBusy && action !== "refresh_system",
    });
    syncButtonLoading(doc, "btn-refresh-schedule", {
      isLoading: Boolean(state.scheduleRefreshing) || action === "refresh_schedule",
      idleLabel: "Actualizar calendario",
      loadingLabel: "Actualizando calendario...",
      disabled: isBusy && action !== "refresh_schedule",
    });
    setHtml(
      doc,
      "simple-schedule-feedback",
      renderScheduleFeedback(state.scheduleFeedback)
    );

    syncGameSelect(doc, state.scheduledGames, state.selectedGameId, state.scheduleDateFilter);

    const btnStd = byId(doc, "btn-mode-standard");
    const btnHp = byId(doc, "btn-mode-high-prob");
    const hpControls = byId(doc, "high-prob-controls");
    const hpNotice = byId(doc, "high-prob-quota-notice");
    const hpRegions = byId(doc, "high-prob-regions");
    const hpMaxEv = byId(doc, "high-prob-max-events");
    if (btnStd) {
      btnStd.classList.toggle("is-active", !isHighProb);
      btnStd.setAttribute("aria-pressed", isHighProb ? "false" : "true");
      btnStd.disabled = isAnalysisBusy;
    }
    if (btnHp) {
      btnHp.classList.toggle("is-active", isHighProb);
      btnHp.setAttribute("aria-pressed", isHighProb ? "true" : "false");
    }
    const isHpAnalyzing =
      action === "analyze_high_prob_slate" || action === "analyze_high_prob_game";
    syncButtonLoading(doc, "btn-mode-high-prob", {
      isLoading: budgetLoading || isHpAnalyzing,
      idleLabel: "Alta Probabilidad (>= 67%)",
      loadingLabel: budgetLoading ? "Consultando cuota..." : "Analizando alta prob...",
      disabled: isAnalysisBusy && !isHpAnalyzing,
    });
    syncButtonLoading(doc, "btn-simple-analyze-slate", {
      isLoading: action === "analyze_slate" || action === "analyze_high_prob_slate",
      idleLabel: "Analizar jornada completa",
      loadingLabel:
        action === "analyze_high_prob_slate"
          ? "Buscando alternativas..."
          : "Analizando jornada...",
      disabled: isBusy && action !== "analyze_slate" && action !== "analyze_high_prob_slate",
    });
    syncButtonLoading(doc, "btn-simple-analyze-game", {
      isLoading: action === "analyze_game" || action === "analyze_high_prob_game",
      idleLabel: "Analizar partido seleccionado",
      loadingLabel:
        action === "analyze_high_prob_game"
          ? "Buscando alternativas..."
          : "Analizando partido...",
      disabled: isBusy && action !== "analyze_game" && action !== "analyze_high_prob_game",
    });
    syncButtonLoading(doc, "btn-analyze-slate", {
      isLoading: action === "analyze_adv_slate",
      idleLabel: "Analizar jornada completa",
      loadingLabel: "Analizando jornada...",
      disabled: isBusy && action !== "analyze_adv_slate",
    });
    syncButtonLoading(doc, "btn-analyze-game", {
      isLoading: action === "analyze_adv_game",
      idleLabel: "Analizar partido",
      loadingLabel: "Analizando partido...",
      disabled: isBusy && action !== "analyze_adv_game",
    });
    syncButtonLoading(doc, "btn-run-gemini", {
      isLoading: action === "run_gemini",
      idleLabel: "Ejecutar auditoria Gemini",
      loadingLabel: "Auditando con Gemini...",
      disabled: isBusy && action !== "run_gemini",
    });
    syncButtonLoading(doc, "btn-settle", {
      isLoading: action === "settle_signal",
      idleLabel: "Liquidar senal",
      loadingLabel: "Liquidando senal...",
      disabled: isBusy && action !== "settle_signal",
    });
    syncButtonLoading(doc, "btn-submit-review", {
      isLoading: action === "submit_review",
      idleLabel: "Registrar revision",
      loadingLabel: "Registrando revision...",
      disabled: isBusy && action !== "submit_review",
    });
    if (hpControls) {
      hpControls.hidden = !isHighProb;
    }
    if (hpNotice) {
      hpNotice.hidden = !isHighProb;
      if (isHighProb) {
        hpNotice.innerHTML = renderHighProbQuotaNotice(
          state.highProbBudget,
          state.highProbMaxEvents
        );
      }
    }
    if (hpRegions && hpRegions.value !== state.highProbRegions) {
      hpRegions.value = state.highProbRegions;
    }
    if (hpMaxEv && Number(hpMaxEv.value) !== state.highProbMaxEvents) {
      hpMaxEv.value = String(state.highProbMaxEvents);
    }

    const safeGate = state.leagueStatus?.go_live_gate
      ? evaluateSafeReadiness(state.leagueStatus.go_live_gate)
      : { status: "EN_PRUEBAS", inconsistent: false };

    setHtml(
      doc,
      "simple-analysis-results",
      renderSimpleSignalCards(state.lastAnalysis, {
        gamesById: state.gamesById,
        bankroll: state.practiceBankroll,
        currency: state.practiceCurrency,
        readinessStatus: safeGate.status,
        injuriesByTeamId: state.injuriesByTeamId,
        injuriesMeta: state.injuriesReport,
        lineMovementsBySignalId: state.lineMovementsBySignalId,
        isLoading: isAnalysisBusy,
        showProgressBar: false,
        loadingMessage: state.loadingMessage,
        skeletonCount: isHighProb ? 2 : 3,
      })
    );
    setHtml(doc, "league-board", renderLeagueBoardAndGate(state.leagueStatus));
    setHtml(
      doc,
      "analysis-results",
      renderAnalysisPanel(state.lastAnalysis, { gamesById: state.gamesById })
    );
    setHtml(doc, "gemini-result", renderManualGeminiResult(state.lastManualAudit));
    setHtml(
      doc,
      "signals-history",
      renderSignalsHistory(state.signalsResponse, {
        lineMovementsBySignalId: state.lineMovementsBySignalId,
      })
    );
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

  function switchView(nextMode, focusTab = false) {
    dispatch({ type: "SET_VIEW_MODE", payload: nextMode });
    persistPrefs();
    if (focusTab) {
      const targetId = nextMode === "advanced" ? "tab-advanced" : "tab-simple";
      byId(doc, targetId)?.focus?.();
    }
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

  async function ensureAsOfUtc() {
    const existing = readAsOfUtc();
    if (existing) {
      return existing;
    }
    const status = await client.getSystemStatus();
    dispatch({ type: "SET_SYSTEM_STATUS", payload: status });
    return readAsOfUtc();
  }

  async function refreshSystem() {
    const statusTask = client.getSystemStatus().then((status) => {
      dispatch({ type: "SET_SYSTEM_STATUS", payload: status });
      return status;
    });
    const leaguesTask = client.listLeagues().then((leagues) => {
      dispatch({ type: "SET_LEAGUES", payload: leagues });
      return leagues;
    });
    await Promise.all([statusTask, leaguesTask]);
  }

  async function refreshLeagueSlices() {
    const asOf = await ensureAsOfUtc();
    if (!asOf) {
      return;
    }
    const lid = state.activeLeagueId;
    const historyFilters = { ...currentHistoryFilters(), as_of_utc: asOf };
    const gameFilter = state.scheduleDateFilter
      ? { date: state.scheduleDateFilter }
      : undefined;
    const [leagueStatus, signals, metrics, scheduledResp, injuriesResp, movementsResp] = await Promise.all([
      client.getLeagueStatus(lid, asOf),
      client.listSignals(lid, historyFilters),
      client.getMetrics(lid, asOf),
      client.listScheduledGames(lid, asOf, gameFilter),
      client.getLeagueInjuries(lid, asOf).catch(() => ({
        league_id: lid,
        source: "unavailable",
        degraded: true,
        is_stale: false,
        teams: {},
        warnings: ["No se pudo cargar el reporte de lesiones ESPN"],
      })),
      client.getLeagueLineMovements(lid, asOf).catch(() => ({
        league_id: lid,
        movements: [],
        warnings: [],
      })),
    ]);
    if (state.activeLeagueId !== lid) {
      return;
    }
    dispatch({ type: "SET_LEAGUE_STATUS", payload: leagueStatus });
    dispatch({ type: "SET_SIGNALS", payload: signals });
    dispatch({ type: "SET_METRICS", payload: metrics });
    dispatch({
      type: "SET_SCHEDULED_GAMES",
      payload: scheduledResp && Array.isArray(scheduledResp.games) ? scheduledResp.games : [],
    });
    dispatch({ type: "SET_INJURIES", payload: injuriesResp });
    dispatch({ type: "SET_LINE_MOVEMENTS", payload: movementsResp });
    if (state.analysisMode === "high_prob_alternates") {
      void refreshHighProbBudget();
    }
  }

  async function runSafe(task, loadingMeta = null) {
    if (activeTask) {
      return;
    }
    activeTask = true;
    dispatch({ type: "CLEAR_ERROR" });
    if (loadingMeta && typeof loadingMeta.action === "string") {
      dispatch({ type: "SET_LOADING", payload: loadingMeta });
    } else {
      dispatch({ type: "SET_BUSY", payload: true });
    }
    try {
      await task();
    } catch (err) {
      const errorPayload = formatFriendlyApiError(err);
      dispatch({ type: "SET_ERROR", payload: errorPayload });
    } finally {
      activeTask = false;
      dispatch({ type: "SET_LOADING", payload: null });
    }
  }

  async function bootstrap() {
    await runSafe(
      async () => {
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: "load_league",
        message: "Cargando estado operativo, partidos y metricas...",
      }
    );
  }

  function bindLeagueClick(containerId) {
    byId(doc, containerId)?.addEventListener("click", (event) => {
      const target = event.target.closest("[data-league-id]");
      if (!target) {
        return;
      }
      const nextLeague = target.getAttribute("data-league-id");
      if (!nextLeague || nextLeague === state.activeLeagueId) {
        return;
      }
      dispatch({ type: "SELECT_LEAGUE", payload: nextLeague });
      void runSafe(refreshLeagueSlices, {
        action: "load_league",
        message: "Cargando partidos, lesiones y metricas de la liga...",
      });
    });
  }

  bindLeagueClick("simple-league-selector");
  bindLeagueClick("league-selector");

  byId(doc, "tab-simple")?.addEventListener("click", () => switchView("simple"));
  byId(doc, "tab-advanced")?.addEventListener("click", () => switchView("advanced"));

  for (const tabId of ["tab-simple", "tab-advanced"]) {
    byId(doc, tabId)?.addEventListener("keydown", (event) => {
      if (event.key === "ArrowRight" || event.key === "ArrowLeft") {
        event.preventDefault();
        const next = state.viewMode === "simple" ? "advanced" : "simple";
        switchView(next, true);
      } else if (event.key === "Home") {
        event.preventDefault();
        switchView("simple", true);
      } else if (event.key === "End") {
        event.preventDefault();
        switchView("advanced", true);
      }
    });
  }

  byId(doc, "practice-bankroll")?.addEventListener("input", (event) => {
    dispatch({ type: "SET_PRACTICE_BANKROLL", payload: event.target.value });
    persistPrefs();
  });

  byId(doc, "practice-currency")?.addEventListener("change", (event) => {
    dispatch({ type: "SET_PRACTICE_CURRENCY", payload: event.target.value });
    persistPrefs();
  });

  byId(doc, "btn-clear-bankroll")?.addEventListener("click", () => {
    dispatch({ type: "CLEAR_PRACTICE_BANKROLL" });
    clearUiPreferences(storage);
    saveUiPreferences(storage, {
      viewMode: state.viewMode,
      practiceBankrollInput: "",
      practiceCurrency: state.practiceCurrency,
    });
  });

  async function refreshHighProbBudget() {
    if (state.analysisMode !== "high_prob_alternates") {
      return;
    }
    const asOf = await ensureAsOfUtc();
    if (!asOf) {
      return;
    }
    const lid = state.activeLeagueId;
    budgetLoading = true;
    render();
    try {
      const budget = await client
        .getHighProbBudget(lid, {
          as_of_utc: asOf,
          game_id: state.selectedGameId || undefined,
          regions: state.highProbRegions,
        })
        .catch(() => null);
      if (state.activeLeagueId === lid && state.analysisMode === "high_prob_alternates") {
        dispatch({ type: "SET_HIGH_PROB_BUDGET", payload: budget });
      }
    } finally {
      budgetLoading = false;
      render();
    }
  }

  byId(doc, "simple-game-select")?.addEventListener("change", (event) => {
    dispatch({ type: "SET_SELECTED_GAME", payload: event.target.value });
    if (state.analysisMode === "high_prob_alternates") {
      void refreshHighProbBudget();
    }
  });

  for (const modeBtnId of ["btn-mode-standard", "btn-mode-high-prob"]) {
    byId(doc, modeBtnId)?.addEventListener("click", (event) => {
      const nextMode = event.currentTarget?.getAttribute("data-analysis-mode") ?? "standard";
      dispatch({ type: "SET_ANALYSIS_MODE", payload: nextMode });
      if (nextMode === "high_prob_alternates") {
        void refreshHighProbBudget();
      }
    });
  }

  byId(doc, "high-prob-regions")?.addEventListener("change", (event) => {
    dispatch({ type: "SET_HIGH_PROB_REGIONS", payload: event.target.value });
    void refreshHighProbBudget();
  });

  byId(doc, "high-prob-max-events")?.addEventListener("change", (event) => {
    dispatch({ type: "SET_HIGH_PROB_MAX_EVENTS", payload: event.target.value });
  });

  function buildRefreshFeedback(resp) {
    const count = resp && Array.isArray(resp.games) ? resp.games.length : 0;
    const source = resp && typeof resp.source === "string" ? resp.source : "";
    const warnings = resp && Array.isArray(resp.warnings) ? resp.warnings : [];
    const sourceLabel =
      source === "espn_live"
        ? "ESPN en vivo"
        : source === "espn_cache"
          ? "cache SQLite (0 llamadas)"
          : source === "mock_fixture"
            ? "fixtures locales (MOCK_MODE)"
            : source === "unsupported_league"
              ? "datos guardados (sin sincronizacion automatica para esta liga)"
              : "modo degradado (datos locales)";
    const tone =
      source === "degraded" || source === "unsupported_league" || warnings.length > 0
        ? "warn"
        : "ok";
    return {
      tone,
      text: `Calendario actualizado (${sourceLabel}): ${count} partido(s) en rango desde ${resp?.start_date ?? "hoy"} (UTC).`,
      warnings,
    };
  }

  async function reloadScheduledGames(dateFilter) {
    const asOf = await ensureAsOfUtc();
    if (!asOf) {
      return;
    }
    const lid = state.activeLeagueId;
    const resp = await client.listScheduledGames(
      lid,
      asOf,
      dateFilter ? { date: dateFilter } : undefined
    );
    if (state.activeLeagueId !== lid) {
      return;
    }
    dispatch({
      type: "SET_SCHEDULED_GAMES",
      payload: resp && Array.isArray(resp.games) ? resp.games : [],
    });
  }

  byId(doc, "simple-schedule-date")?.addEventListener("change", (event) => {
    const nextDate = typeof event.target.value === "string" ? event.target.value.trim() : "";
    dispatch({ type: "SET_SCHEDULE_DATE", payload: nextDate });
    dispatch({ type: "SET_SCHEDULE_FEEDBACK", payload: null });
    void runSafe(() => reloadScheduledGames(nextDate), {
      action: "load_league",
      message: "Filtrando partidos programados para la fecha seleccionada...",
    });
  });

  byId(doc, "btn-clear-schedule-date")?.addEventListener("click", () => {
    dispatch({ type: "SET_SCHEDULE_DATE", payload: "" });
    dispatch({ type: "SET_SCHEDULE_FEEDBACK", payload: null });
    void runSafe(() => reloadScheduledGames(""), {
      action: "load_league",
      message: "Cargando todos los proximos partidos programados...",
    });
  });

  byId(doc, "btn-refresh-schedule")?.addEventListener("click", () => {
    void runSafe(
      async () => {
        const lid = state.activeLeagueId;
        const activeDate = state.scheduleDateFilter;
        dispatch({ type: "SET_SCHEDULE_REFRESHING", payload: true });
        try {
          const resp = await client.refreshScheduledGames(lid, {
            days: 5,
            start_date: activeDate || null,
          });
          if (state.activeLeagueId !== lid) {
            return;
          }
          dispatch({
            type: "SET_SCHEDULE_FEEDBACK",
            payload: buildRefreshFeedback(resp),
          });
          if (activeDate) {
            await reloadScheduledGames(activeDate);
          } else {
            dispatch({
              type: "SET_SCHEDULED_GAMES",
              payload: resp && Array.isArray(resp.games) ? resp.games : [],
            });
          }
          await refreshSystem();
        } finally {
          dispatch({ type: "SET_SCHEDULE_REFRESHING", payload: false });
        }
      },
      {
        action: "refresh_schedule",
        message: "Actualizando calendario de partidos futuros...",
      }
    );
  });

  byId(doc, "btn-simple-analyze-slate")?.addEventListener("click", () => {
    const isHp = state.analysisMode === "high_prob_alternates";
    void runSafe(
      async () => {
        const asOf = await ensureAsOfUtc();
        const result = isHp
          ? await client.analyzeHighProb(state.activeLeagueId, {
              as_of_utc: asOf,
              max_events: state.highProbMaxEvents,
              regions: state.highProbRegions,
              manual_override: false,
            })
          : await client.analyzeSlate(state.activeLeagueId, {
              as_of_utc: asOf,
              include_alternates: Boolean(byId(doc, "simple-alternates")?.checked),
              manual_override: false,
            });
        dispatch({ type: "SET_ANALYSIS", payload: result });
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: isHp ? "analyze_high_prob_slate" : "analyze_slate",
        message: isHp
          ? "Buscando lineas alternativas (>= 67%) y filtrando margen (vig)..."
          : "Consultando cuotas y calculando probabilidades de la jornada...",
      }
    );
  });

  byId(doc, "btn-simple-analyze-game")?.addEventListener("click", () => {
    const isHp = state.analysisMode === "high_prob_alternates";
    void runSafe(
      async () => {
        const gameId = state.selectedGameId || byId(doc, "simple-game-select")?.value || "";
        if (!gameId) {
          throw {
            errorCode: "validation_error",
            message: "No hay partido programado seleccionado para analizar.",
          };
        }
        const asOf = await ensureAsOfUtc();
        const newsRaw = byId(doc, "simple-news")?.value.trim() ?? "";
        const result = isHp
          ? await client.analyzeHighProb(state.activeLeagueId, {
              as_of_utc: asOf,
              game_id: gameId,
              max_events: 1,
              regions: state.highProbRegions,
              news_text: newsRaw || null,
              manual_override: false,
            })
          : await client.analyzeGame(state.activeLeagueId, {
              game_id: gameId,
              as_of_utc: asOf,
              include_alternates: Boolean(byId(doc, "simple-alternates")?.checked),
              news_text: newsRaw || null,
              manual_override: false,
            });
        dispatch({ type: "SET_ANALYSIS", payload: result });
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: isHp ? "analyze_high_prob_game" : "analyze_game",
        message: isHp
          ? "Consultando lineas alternativas (>= 67%) para el partido..."
          : "Consultando cuotas y calculando probabilidades del partido...",
      }
    );
  });

  byId(doc, "btn-refresh-system")?.addEventListener("click", () => {
    void runSafe(refreshSystem, {
      action: "refresh_system",
      message: "Actualizando estado operativo y cuotas diarias...",
    });
  });

  byId(doc, "btn-apply-asof")?.addEventListener("click", () => {
    void runSafe(
      async () => {
        const next = readAsOfUtc();
        if (!isValidIsoUtc(next)) {
          throw { errorCode: "invalid_as_of_utc", message: "Usa formato ISO-8601 UTC terminado en Z." };
        }
        dispatch({ type: "SET_AS_OF_UTC", payload: next });
        await refreshLeagueSlices();
      },
      {
        action: "load_league",
        message: "Recalculando tablero para el corte causal indicado...",
      }
    );
  });

  byId(doc, "btn-analyze-slate")?.addEventListener("click", () => {
    void runSafe(
      async () => {
        const asOf = await ensureAsOfUtc();
        const payload = {
          as_of_utc: asOf,
          include_alternates: Boolean(byId(doc, "analyze-alternates")?.checked),
          manual_override: Boolean(byId(doc, "analyze-override")?.checked),
        };
        const result = await client.analyzeSlate(state.activeLeagueId, payload);
        dispatch({ type: "SET_ANALYSIS", payload: result });
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: "analyze_adv_slate",
        message: "Consultando cuotas y calculando probabilidades de la jornada...",
      }
    );
  });

  byId(doc, "analyze-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(
      async () => {
        const gameId = byId(doc, "analyze-game-id")?.value.trim() ?? "";
        if (!gameId) {
          throw { errorCode: "validation_error", message: "Ingresa game_id para analisis individual." };
        }
        const asOf = await ensureAsOfUtc();
        const newsRaw = byId(doc, "analyze-news")?.value.trim() ?? "";
        const payload = {
          game_id: gameId,
          as_of_utc: asOf,
          include_alternates: Boolean(byId(doc, "analyze-alternates")?.checked),
          news_text: newsRaw || null,
          manual_override: Boolean(byId(doc, "analyze-override")?.checked),
        };
        const result = await client.analyzeGame(state.activeLeagueId, payload);
        dispatch({ type: "SET_ANALYSIS", payload: result });
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: "analyze_adv_game",
        message: "Consultando cuotas y calculando probabilidades del partido...",
      }
    );
  });

  byId(doc, "gemini-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(
      async () => {
        const fileInput = byId(doc, "gemini-image");
        const file = fileInput && fileInput.files && fileInput.files.length > 0 ? fileInput.files[0] : null;
        const check = validateImageFile(file);
        if (!check.ok) {
          throw { errorCode: "invalid_image", message: check.reason };
        }
        const asOf = await ensureAsOfUtc();
        const formData = new FormData();
        formData.set("game_id", byId(doc, "gemini-game-id")?.value.trim() ?? "");
        formData.set("home_team", byId(doc, "gemini-home")?.value.trim() ?? "");
        formData.set("away_team", byId(doc, "gemini-away")?.value.trim() ?? "");
        formData.set("tipoff_utc", byId(doc, "gemini-tipoff")?.value.trim() ?? "");
        formData.set("as_of_utc", asOf);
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
      },
      {
        action: "run_gemini",
        message: "Ejecutando auditoria cualitativa con Gemini...",
      }
    );
  });

  byId(doc, "history-filter-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(async () => {
      const asOf = await ensureAsOfUtc();
      const signals = await client.listSignals(state.activeLeagueId, {
        ...currentHistoryFilters(),
        as_of_utc: asOf,
      });
      dispatch({ type: "SET_SIGNALS", payload: signals });
    });
  });

  byId(doc, "btn-refresh-history")?.addEventListener("click", () => {
    void runSafe(async () => {
      const asOf = await ensureAsOfUtc();
      const signals = await client.listSignals(state.activeLeagueId, {
        ...currentHistoryFilters(),
        as_of_utc: asOf,
      });
      dispatch({ type: "SET_SIGNALS", payload: signals });
    });
  });

  byId(doc, "btn-refresh-metrics")?.addEventListener("click", () => {
    void runSafe(async () => {
      const asOf = await ensureAsOfUtc();
      const metrics = await client.getMetrics(state.activeLeagueId, asOf);
      dispatch({ type: "SET_METRICS", payload: metrics });
      const status = await client.getLeagueStatus(state.activeLeagueId, asOf);
      dispatch({ type: "SET_LEAGUE_STATUS", payload: status });
    });
  });

  byId(doc, "settle-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(
      async () => {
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
      },
      {
        action: "settle_signal",
        message: "Liquidando senal y actualizando metricas...",
      }
    );
  });

  byId(doc, "calibration-review-form")?.addEventListener("submit", (event) => {
    event.preventDefault();
    void runSafe(
      async () => {
        const asOf = await ensureAsOfUtc();
        const payload = {
          calibration_reviewed: Boolean(byId(doc, "review-approved")?.checked),
          reviewer_note: byId(doc, "review-note")?.value.trim() ?? "",
          reviewed_at_utc: byId(doc, "review-at-utc")?.value.trim() || asOf,
        };
        await client.recordCalibrationReview(state.activeLeagueId, payload);
        await refreshSystem();
        await refreshLeagueSlices();
      },
      {
        action: "submit_review",
        message: "Registrando revision humana de calibracion...",
      }
    );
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
          switchView("advanced");
          byId(doc, "snapshot-viewer")?.scrollIntoView?.({ behavior: "smooth" });
        });
      }
    } else if (action === "prefill-gemini") {
      const gameId = btn.getAttribute("data-game-id") ?? "";
      const gameInfo = Object.hasOwn(state.gamesById, gameId) ? state.gamesById[gameId] : null;
      const gameIdInput = byId(doc, "gemini-game-id");
      const homeInput = byId(doc, "gemini-home");
      const awayInput = byId(doc, "gemini-away");
      const tipInput = byId(doc, "gemini-tipoff");
      const sigInput = byId(doc, "gemini-signal-id");
      const mathInput = byId(doc, "gemini-math-passed");
      if (gameIdInput) {
        gameIdInput.value = gameId;
      }
      if (homeInput && gameInfo && typeof gameInfo.home_team_name === "string") {
        homeInput.value = gameInfo.home_team_name;
      }
      if (awayInput && gameInfo && typeof gameInfo.away_team_name === "string") {
        awayInput.value = gameInfo.away_team_name;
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
      switchView("advanced");
      byId(doc, "section-gemini")?.scrollIntoView?.({ behavior: "smooth" });
    } else if (action === "prefill-settle") {
      const sigInput = byId(doc, "settle-signal-id");
      if (sigInput) {
        sigInput.value = btn.getAttribute("data-signal-id") ?? "";
      }
    }
  });

  setHtml(doc, "glossary-panel", renderGlossaryAccordion());
  render();
  void bootstrap();
  return { getState: () => state, bootstrap };
}

if (typeof document !== "undefined" && typeof window !== "undefined") {
  document.addEventListener("DOMContentLoaded", () => {
    initApp(document, window);
  });
}
