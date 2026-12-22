/**
 * Pure immutable UI state store enforcing strict league isolation.
 * Switching activeLeagueId purges every league-scoped slice immediately.
 */

const VALID_LEAGUES = new Set(["nba", "euroleague", "ncaab"]);

export function createInitialState() {
  return Object.freeze({
    systemStatus: null,
    leagues: Object.freeze([]),
    activeLeagueId: "nba",
    asOfUtc: "",
    leagueStatus: null,
    lastAnalysis: null,
    lastManualAudit: null,
    signalsResponse: null,
    selectedSignal: null,
    metrics: null,
    leagueWarnings: Object.freeze([]),
    globalError: null,
    busy: false,
  });
}

function freezeArray(items) {
  return Object.freeze(Array.isArray(items) ? [...items] : []);
}

/**
 * Pure state reducer.
 * @param {ReturnType<typeof createInitialState>} state
 * @param {{ type: string, payload?: unknown }} action
 */
export function reduceState(state, action) {
  const payload = action ? action.payload : undefined;
  switch (action?.type) {
    case "SET_BUSY":
      return Object.freeze({ ...state, busy: Boolean(payload) });

    case "SET_ERROR":
      return Object.freeze({ ...state, globalError: payload ?? null });

    case "CLEAR_ERROR":
      return Object.freeze({ ...state, globalError: null });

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
        leagueStatus: null,
        lastAnalysis: null,
        lastManualAudit: null,
        signalsResponse: null,
        selectedSignal: null,
        metrics: null,
        leagueWarnings: Object.freeze([]),
        globalError: null,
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
      return Object.freeze({
        ...state,
        lastAnalysis: analysis,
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
