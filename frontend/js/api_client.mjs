/**
 * Relative-origin REST client covering strictly the 17 /api/v1 endpoints.
 * Only GET and POST verbs are permitted (zero mutating edit/remove verbs).
 */

import { assertRelativeApiPath } from "./guards.mjs";

export class ApiError extends Error {
  /**
   * @param {number} status
   * @param {string} errorCode
   * @param {string} message
   */
  constructor(status, errorCode, message) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
  }
}

function buildQuery(params) {
  const search = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value === undefined || value === null) {
      continue;
    }
    const normalized = typeof value === "string" ? value.trim() : String(value);
    if (normalized !== "") {
      search.set(key, normalized);
    }
  }
  const qs = search.toString();
  return qs ? `?${qs}` : "";
}

async function parseErrorResponse(response) {
  let errorCode = `http_${response.status}`;
  let message = `Error del servidor (${response.status}).`;
  try {
    const payload = await response.json();
    if (payload && typeof payload === "object") {
      if (typeof payload.error_code === "string" && payload.error_code) {
        errorCode = payload.error_code;
      }
      if (typeof payload.message === "string" && payload.message) {
        message = payload.message;
      } else if (typeof payload.detail === "string" && payload.detail) {
        message = payload.detail;
      }
    }
  } catch {
    message = `Respuesta de error no JSON (${response.status}).`;
  }
  return new ApiError(response.status, errorCode, message);
}

/**
 * Create a relative-origin API client bound to an injected fetch implementation.
 * @param {typeof fetch} fetchImpl
 */
export function createApiClient(fetchImpl) {
  if (typeof fetchImpl !== "function") {
    throw new Error("createApiClient requiere una funcion fetch valida.");
  }

  async function requestJson(method, path, body = undefined) {
    const safePath = assertRelativeApiPath(path);
    const options = {
      method,
      headers: { Accept: "application/json" },
    };
    if (body !== undefined) {
      options.headers["Content-Type"] = "application/json";
      options.body = JSON.stringify(body);
    }
    const response = await fetchImpl(safePath, options);
    if (!response.ok) {
      throw await parseErrorResponse(response);
    }
    return response.json();
  }

  async function requestForm(path, formData) {
    const safePath = assertRelativeApiPath(path);
    const response = await fetchImpl(safePath, {
      method: "POST",
      headers: { Accept: "application/json" },
      body: formData,
    });
    if (!response.ok) {
      throw await parseErrorResponse(response);
    }
    return response.json();
  }

  function encodeSegment(raw) {
    return encodeURIComponent(String(raw));
  }

  return Object.freeze({
    // 1. GET /api/v1/system/status
    getSystemStatus() {
      return requestJson("GET", "/api/v1/system/status");
    },

    // 2. GET /api/v1/leagues
    listLeagues() {
      return requestJson("GET", "/api/v1/leagues");
    },

    // 3. GET /api/v1/leagues/{league_id}/status
    getLeagueStatus(leagueId, asOfUtc) {
      const qs = buildQuery({ as_of_utc: asOfUtc });
      return requestJson("GET", `/api/v1/leagues/${encodeSegment(leagueId)}/status${qs}`);
    },

    // 4. POST /api/v1/leagues/{league_id}/analyze/slate
    analyzeSlate(leagueId, payload) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/analyze/slate`,
        payload
      );
    },

    // 5. POST /api/v1/leagues/{league_id}/analyze/game
    analyzeGame(leagueId, payload) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/analyze/game`,
        payload
      );
    },

    // 6. POST /api/v1/leagues/{league_id}/gemini/manual-audit (multipart/form-data)
    runManualGeminiAudit(leagueId, formData) {
      return requestForm(
        `/api/v1/leagues/${encodeSegment(leagueId)}/gemini/manual-audit`,
        formData
      );
    },

    // 7. GET /api/v1/leagues/{league_id}/signals
    listSignals(leagueId, params) {
      const qs = buildQuery({
        as_of_utc: params.as_of_utc,
        status: params.status,
        verdict: params.verdict,
        game_id: params.game_id,
        limit: params.limit,
        offset: params.offset,
      });
      return requestJson("GET", `/api/v1/leagues/${encodeSegment(leagueId)}/signals${qs}`);
    },

    // 8. GET /api/v1/leagues/{league_id}/signals/{signal_id}
    getSignal(leagueId, signalId) {
      return requestJson(
        "GET",
        `/api/v1/leagues/${encodeSegment(leagueId)}/signals/${encodeSegment(signalId)}`
      );
    },

    // 9. POST /api/v1/leagues/{league_id}/signals/{signal_id}/settle
    settleSignal(leagueId, signalId, payload) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/signals/${encodeSegment(signalId)}/settle`,
        payload
      );
    },

    // 10. GET /api/v1/leagues/{league_id}/metrics
    getMetrics(leagueId, asOfUtc) {
      const qs = buildQuery({ as_of_utc: asOfUtc });
      return requestJson("GET", `/api/v1/leagues/${encodeSegment(leagueId)}/metrics${qs}`);
    },

    // 11. POST /api/v1/leagues/{league_id}/calibration-review
    recordCalibrationReview(leagueId, payload) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/calibration-review`,
        payload
      );
    },

    // 12. GET /api/v1/leagues/{league_id}/games
    listScheduledGames(leagueId, asOfUtc = undefined, filter = undefined) {
      const qs = buildQuery({
        as_of_utc: asOfUtc,
        date: filter && typeof filter === "object" ? filter.date : undefined,
        days: filter && typeof filter === "object" ? filter.days : undefined,
      });
      return requestJson(
        "GET",
        `/api/v1/leagues/${encodeSegment(leagueId)}/games${qs}`
      );
    },

    // 13. GET /api/v1/leagues/{league_id}/injuries
    getLeagueInjuries(leagueId, asOfUtc = undefined) {
      const qs = buildQuery({ as_of_utc: asOfUtc });
      return requestJson(
        "GET",
        `/api/v1/leagues/${encodeSegment(leagueId)}/injuries${qs}`
      );
    },

    // 14. GET /api/v1/leagues/{league_id}/line-movements
    getLeagueLineMovements(leagueId, asOfUtc = undefined) {
      const qs = buildQuery({ as_of_utc: asOfUtc });
      return requestJson(
        "GET",
        `/api/v1/leagues/${encodeSegment(leagueId)}/line-movements${qs}`
      );
    },

    // 15. POST /api/v1/leagues/{league_id}/games/refresh
    refreshScheduledGames(leagueId, payload = {}) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/games/refresh`,
        payload && typeof payload === "object" ? payload : {}
      );
    },

    // 16. GET /api/v1/leagues/{league_id}/high-prob/budget
    getHighProbBudget(leagueId, params = {}) {
      const qs = buildQuery({
        as_of_utc: params && typeof params === "object" ? params.as_of_utc : undefined,
        game_id: params && typeof params === "object" ? params.game_id : undefined,
        regions: params && typeof params === "object" ? params.regions : undefined,
      });
      return requestJson(
        "GET",
        `/api/v1/leagues/${encodeSegment(leagueId)}/high-prob/budget${qs}`
      );
    },

    // 17. POST /api/v1/leagues/{league_id}/analyze/high-prob
    analyzeHighProb(leagueId, payload) {
      return requestJson(
        "POST",
        `/api/v1/leagues/${encodeSegment(leagueId)}/analyze/high-prob`,
        payload
      );
    },
  });
}
