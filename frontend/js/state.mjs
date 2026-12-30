/**
 * Pure immutable UI state store enforcing strict league isolation.
 * Switching activeLeagueId purges every league-scoped slice immediately
 * while preserving purely local UI preferences (viewMode, bankroll, currency).
 */

import {
  parsePracticeBankroll,
  sanitizeAlternateRegions,
  sanitizeAnalysisMode,
  sanitizeHighProbMaxEvents,
  sanitizePracticeCurrency,
  sanitizeViewMode,
} from "./guards.mjs";

export const UI_PREFS_STORAGE_KEY = "bve_ui_prefs_v1";

const VALID_LEAGUES = new Set(["nba", "euroleague", "ncaab"]);

export function createInitialState() {
  return Object.freeze({
    systemStatus: null,
    leagues: Object.freeze([]),
    activeLeagueId: "nba",
    asOfUtc: "",
    viewMode: "simple",
    practiceBankrollInput: "",
    practiceBankroll: null,
    practiceBankrollError: null,
    practiceCurrency: "$",
    scheduledGames: Object.freeze([]),
    gamesById: Object.freeze({}),
    selectedGameId: "",
    scheduleDateFilter: "",
    scheduleRefreshing: false,
    scheduleFeedback: null,
    analysisMode: "standard",
    highProbRegions: "eu",
    highProbMaxEvents: 2,
    highProbBudget: null,
    highProbSummary: null,
    injuriesReport: null,
    injuriesByTeamId: Object.freeze({}),
    lineMovementsBySignalId: Object.freeze({}),
    leagueStatus: null,
    lastAnalysis: null,
    lastManualAudit: null,
    signalsResponse: null,
    selectedSignal: null,
    metrics: null,
    leagueWarnings: Object.freeze([]),
    globalError: null,
    busy: false,
    loadingAction: null,
    loadingMessage: "",
  });
}

function freezeArray(items) {
  return Object.freeze(Array.isArray(items) ? [...items] : []);
}

function buildGamesById(games) {
  const map = {};
  for (const game of games) {
    if (game && typeof game === "object" && typeof game.game_id === "string" && game.game_id) {
      map[game.game_id] = Object.freeze({ ...game });
    }
  }
  return Object.freeze(map);
}

function buildInjuriesByTeamId(report) {
  if (!report || typeof report !== "object" || !report.teams || typeof report.teams !== "object") {
    return Object.freeze({});
  }
  const map = {};
  for (const [teamId, teamReport] of Object.entries(report.teams)) {
    if (teamId && teamReport && typeof teamReport === "object") {
      map[teamId] = Object.freeze({ ...teamReport });
    }
  }
  return Object.freeze(map);
}

function buildLineMovementsBySignalId(report) {
  const items = report && Array.isArray(report.movements) ? report.movements : [];
  const map = {};
  for (const item of items) {
    if (item && typeof item === "object" && item.signal_id !== null && item.signal_id !== undefined) {
      map[String(item.signal_id)] = Object.freeze({ ...item });
    }
  }
  return Object.freeze(map);
}

/**
 * Safely load local UI preferences from an injectable Storage implementation.
 * Never throws when storage is unavailable, blocked, or contains invalid JSON.
 * @param {Pick<Storage, "getItem"> | null | undefined} storage
 */
export function loadUiPreferences(storage) {
  const defaults = Object.freeze({
    viewMode: "simple",
    practiceBankrollInput: "",
    practiceBankroll: null,
    practiceCurrency: "$",
  });
  if (!storage || typeof storage.getItem !== "function") {
    return defaults;
  }
  let raw = null;
  try {
    raw = storage.getItem(UI_PREFS_STORAGE_KEY);
  } catch {
    return defaults;
  }
  if (typeof raw !== "string" || raw.length === 0) {
    return defaults;
  }
  let parsed = null;
  try {
    parsed = JSON.parse(raw);
  } catch {
    return defaults;
  }
  if (!parsed || typeof parsed !== "object") {
    return defaults;
  }
  const viewMode = sanitizeViewMode(parsed.viewMode);
  const practiceCurrency = sanitizePracticeCurrency(parsed.practiceCurrency);
  const rawBankroll =
    typeof parsed.practiceBankrollInput === "string" ? parsed.practiceBankrollInput : "";
  const bankrollCheck = parsePracticeBankroll(rawBankroll);
  const validBankroll = bankrollCheck.valid && bankrollCheck.amount !== null;
  return Object.freeze({
    viewMode,
    practiceBankrollInput: validBankroll ? rawBankroll.trim() : "",
    practiceBankroll: validBankroll ? bankrollCheck.amount : null,
    practiceCurrency,
  });
}

/**
 * Safely persist local-only UI preferences (never secrets or backend payloads).
 * @param {Pick<Storage, "setItem"> | null | undefined} storage
 * @param {{ viewMode?: unknown, practiceBankrollInput?: unknown, practiceCurrency?: unknown }} prefs
 * @returns {boolean}
 */
export function saveUiPreferences(storage, prefs) {
  if (!storage || typeof storage.setItem !== "function") {
    return false;
  }
  const rawInput =
    prefs && typeof prefs.practiceBankrollInput === "string"
      ? prefs.practiceBankrollInput.trim()
      : "";
  const bankrollCheck = parsePracticeBankroll(rawInput);
  const payload = {
    viewMode: sanitizeViewMode(prefs?.viewMode),
    practiceBankrollInput: bankrollCheck.valid && bankrollCheck.amount !== null ? rawInput : "",
    practiceCurrency: sanitizePracticeCurrency(prefs?.practiceCurrency),
  };
  try {
    storage.setItem(UI_PREFS_STORAGE_KEY, JSON.stringify(payload));
    return true;
  } catch {
    return false;
  }
}

/**
 * Safely remove local-only UI preferences from storage.
 * @param {Pick<Storage, "removeItem"> | null | undefined} storage
 * @returns {boolean}
 */
export function clearUiPreferences(storage) {
  if (!storage || typeof storage.removeItem !== "function") {
    return false;
  }
  try {
    storage.removeItem(UI_PREFS_STORAGE_KEY);
    return true;
  } catch {
    return false;
  }
}

/**
 * Pure state reducer.
 * @param {ReturnType<typeof createInitialState>} state
 * @param {{ type: string, payload?: unknown }} action
 */
export function reduceState(state, action) {
  const payload = action ? action.payload : undefined;
  switch (action?.type) {
    case "SET_BUSY": {
      const nextBusy = Boolean(payload);
      return Object.freeze({
        ...state,
        busy: nextBusy,
        loadingAction: nextBusy ? state.loadingAction : null,
        loadingMessage: nextBusy ? state.loadingMessage : "",
      });
    }

    case "SET_LOADING": {
      const info = payload && typeof payload === "object" ? payload : null;
      const actionName =
        info && typeof info.action === "string" ? info.action.trim() : "";
      if (!actionName) {
        return Object.freeze({
          ...state,
          busy: false,
          loadingAction: null,
          loadingMessage: "",
        });
      }
      const message =
        typeof info.message === "string" ? info.message.trim() : "";
      return Object.freeze({
        ...state,
        busy: true,
        loadingAction: actionName,
        loadingMessage: message,
      });
    }

    case "SET_ERROR":
      return Object.freeze({ ...state, globalError: payload ?? null });

    case "CLEAR_ERROR":
      return Object.freeze({ ...state, globalError: null });

    case "SET_VIEW_MODE":
      return Object.freeze({
        ...state,
        viewMode: sanitizeViewMode(payload),
      });

    case "SET_PRACTICE_BANKROLL": {
      const raw = typeof payload === "string" ? payload : payload === null || payload === undefined ? "" : String(payload);
      const check = parsePracticeBankroll(raw);
      return Object.freeze({
        ...state,
        practiceBankrollInput: raw,
        practiceBankroll: check.valid ? check.amount : null,
        practiceBankrollError: check.error,
      });
    }

    case "SET_PRACTICE_CURRENCY":
      return Object.freeze({
        ...state,
        practiceCurrency: sanitizePracticeCurrency(payload),
      });

    case "CLEAR_PRACTICE_BANKROLL":
      return Object.freeze({
        ...state,
        practiceBankrollInput: "",
        practiceBankroll: null,
        practiceBankrollError: null,
      });

    case "HYDRATE_UI_PREFS": {
      const prefs = payload && typeof payload === "object" ? payload : {};
      const rawInput =
        typeof prefs.practiceBankrollInput === "string" ? prefs.practiceBankrollInput : "";
      const check = parsePracticeBankroll(rawInput);
      const validAmount = check.valid && check.amount !== null ? check.amount : null;
      return Object.freeze({
        ...state,
        viewMode: sanitizeViewMode(prefs.viewMode),
        practiceBankrollInput: validAmount !== null ? rawInput.trim() : "",
        practiceBankroll: validAmount,
        practiceBankrollError: null,
        practiceCurrency: sanitizePracticeCurrency(prefs.practiceCurrency),
      });
    }

    case "SET_SCHEDULED_GAMES": {
      const list = Array.isArray(payload) ? payload : [];
      const frozenGames = freezeArray(list);
      const gamesById = buildGamesById(frozenGames);
      const keepCurrent =
        state.selectedGameId && Object.hasOwn(gamesById, state.selectedGameId);
      const firstId =
        frozenGames.length > 0 &&
        frozenGames[0] &&
        typeof frozenGames[0].game_id === "string"
          ? frozenGames[0].game_id
          : "";
      return Object.freeze({
        ...state,
        scheduledGames: frozenGames,
        gamesById,
        selectedGameId: keepCurrent ? state.selectedGameId : firstId,
      });
    }

    case "SET_SELECTED_GAME":
      return Object.freeze({
        ...state,
        selectedGameId: typeof payload === "string" ? payload : "",
      });

    case "SET_SCHEDULE_DATE":
      return Object.freeze({
        ...state,
        scheduleDateFilter: typeof payload === "string" ? payload.trim() : "",
      });

    case "SET_SCHEDULE_REFRESHING":
      return Object.freeze({
        ...state,
        scheduleRefreshing: Boolean(payload),
      });

    case "SET_SCHEDULE_FEEDBACK":
      return Object.freeze({
        ...state,
        scheduleFeedback:
          payload && typeof payload === "object" ? Object.freeze({ ...payload }) : null,
      });

    case "SET_ANALYSIS_MODE":
      return Object.freeze({
        ...state,
        analysisMode: sanitizeAnalysisMode(payload),
      });

    case "SET_HIGH_PROB_REGIONS":
      return Object.freeze({
        ...state,
        highProbRegions: sanitizeAlternateRegions(payload),
      });

    case "SET_HIGH_PROB_MAX_EVENTS":
      return Object.freeze({
        ...state,
        highProbMaxEvents: sanitizeHighProbMaxEvents(payload),
      });

    case "SET_HIGH_PROB_BUDGET":
      return Object.freeze({
        ...state,
        highProbBudget: payload && typeof payload === "object" ? Object.freeze({ ...payload }) : null,
      });

    case "SET_INJURIES": {
      const report = payload && typeof payload === "object" ? payload : null;
      return Object.freeze({
        ...state,
        injuriesReport: report,
        injuriesByTeamId: buildInjuriesByTeamId(report),
      });
    }

    case "SET_LINE_MOVEMENTS": {
      return Object.freeze({
        ...state,
        lineMovementsBySignalId: buildLineMovementsBySignalId(payload),
      });
    }

    case "SET_SYSTEM_STATUS": {
      const status = payload && typeof payload === "object" ? payload : null;
      const nextAsOf =
        !state.asOfUtc && status && typeof status.server_time_utc === "string"
          ? status.server_time_utc
          : state.asOfUtc;
      return Object.freeze({
        ...state,
        systemStatus: status,
        asOfUtc: nextAsOf,
      });
    }

    case "SET_LEAGUES":
      return Object.freeze({ ...state, leagues: freezeArray(payload) });

    case "SET_AS_OF_UTC":
      return Object.freeze({
        ...state,
        asOfUtc: typeof payload === "string" ? payload : state.asOfUtc,
      });

    case "SELECT_LEAGUE": {
      const nextLeague = typeof payload === "string" ? payload : "";
      if (!VALID_LEAGUES.has(nextLeague)) {
        return state;
      }
      // Strictly purge every slice from the previous league (INV-UI-07).
      return Object.freeze({
        ...state,
        activeLeagueId: nextLeague,
        scheduledGames: Object.freeze([]),
        gamesById: Object.freeze({}),
        selectedGameId: "",
        scheduleDateFilter: "",
        scheduleRefreshing: false,
        scheduleFeedback: null,
        highProbBudget: null,
        highProbSummary: null,
        injuriesReport: null,
        injuriesByTeamId: Object.freeze({}),
        lineMovementsBySignalId: Object.freeze({}),
        leagueStatus: null,
        lastAnalysis: null,
        lastManualAudit: null,
        signalsResponse: null,
        selectedSignal: null,
        metrics: null,
        leagueWarnings: Object.freeze([]),
        globalError: null,
        loadingAction: null,
        loadingMessage: "",
      });
    }

    case "SET_LEAGUE_STATUS":
      return Object.freeze({ ...state, leagueStatus: payload ?? null });

    case "SET_ANALYSIS": {
      const analysis = payload && typeof payload === "object" ? payload : null;
      const warnings =
        analysis && Array.isArray(analysis.warnings)
          ? freezeArray(analysis.warnings)
          : state.leagueWarnings;
      const hpSummary =
        analysis && analysis.quota_summary && typeof analysis.quota_summary === "object"
          ? Object.freeze({ ...analysis.quota_summary })
          : null;
      return Object.freeze({
        ...state,
        lastAnalysis: analysis,
        highProbSummary: hpSummary,
        leagueWarnings: warnings,
      });
    }

    case "SET_MANUAL_AUDIT":
      return Object.freeze({ ...state, lastManualAudit: payload ?? null });

    case "SET_SIGNALS":
      return Object.freeze({ ...state, signalsResponse: payload ?? null });

    case "SET_SELECTED_SIGNAL":
      return Object.freeze({ ...state, selectedSignal: payload ?? null });

    case "SET_METRICS":
      return Object.freeze({ ...state, metrics: payload ?? null });

    case "ADD_WARNING": {
      if (typeof payload !== "string" || !payload) {
        return state;
      }
      if (state.leagueWarnings.includes(payload)) {
        return state;
      }
      return Object.freeze({
        ...state,
        leagueWarnings: freezeArray([...state.leagueWarnings, payload]),
      });
    }

    default:
      return state;
  }
}
