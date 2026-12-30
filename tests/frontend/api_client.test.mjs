import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { ApiError, createApiClient } from "../../frontend/js/api_client.mjs";

function makeJsonResponse(status, body) {
  return {
    ok: status >= 200 && status < 300,
    status,
    async json() {
      return body;
    },
  };
}

describe("T03 — api_client.mjs (E07, E09, E10)", () => {
  it("requires a fetch implementation function", () => {
    assert.throws(() => createApiClient(null));
  });

  it("calls all 17 /api/v1 endpoints strictly with GET or POST relative paths", async () => {
    const calls = [];
    const mockFetch = async (url, options) => {
      calls.push({ url, method: options.method, body: options.body, headers: options.headers });
      return makeJsonResponse(200, { ok: true });
    };
    const api = createApiClient(mockFetch);

    await api.getSystemStatus();
    await api.listLeagues();
    await api.getLeagueStatus("nba", "2027-07-17T16:00:00Z");
    await api.analyzeSlate("nba", { as_of_utc: "2027-07-17T16:00:00Z", include_alternates: true });
    await api.analyzeGame("nba", { game_id: "nba-web-1", as_of_utc: "2027-07-17T16:00:00Z" });
    const fd = new FormData();
    fd.set("game_id", "nba-web-1");
    await api.runManualGeminiAudit("nba", fd);
    await api.listSignals("nba", {
      as_of_utc: "2027-07-17T16:00:00Z",
      status: "open",
      verdict: "",
      game_id: null,
      limit: 50,
      offset: 0,
    });
    await api.getSignal("nba", 7);
    await api.settleSignal("nba", 7, {
      home_score: 110,
      away_score: 100,
      settled_at_utc: "2027-07-17T22:00:00Z",
    });
    await api.getMetrics("nba", "2027-07-17T16:00:00Z");
    await api.recordCalibrationReview("nba", {
      calibration_reviewed: true,
      reviewer_note: "Checked",
      reviewed_at_utc: "2027-07-17T16:00:00Z",
    });
    await api.listScheduledGames("nba", "2027-07-17T16:00:00Z");
    await api.listScheduledGames("euroleague");
    await api.listScheduledGames("ncaab", "   ");
    await api.listScheduledGames("nba", "2027-07-17T16:00:00Z", { date: "2027-07-18" });
    await api.listScheduledGames("nba", "2027-07-17T16:00:00Z", { days: 5 });
    await api.getLeagueInjuries("nba", "2027-07-17T16:00:00Z");
    await api.getLeagueInjuries("euroleague");
    await api.getLeagueInjuries("ncaab", "");
    await api.getLeagueLineMovements("nba", "2027-07-17T16:00:00Z");
    await api.getLeagueLineMovements("euroleague");
    await api.getLeagueLineMovements("ncaab", "   ");
    await api.refreshScheduledGames("nba", { days: 5, start_date: null });
    await api.getHighProbBudget("nba", {
      as_of_utc: "2027-07-17T16:00:00Z",
      game_id: "nba-web-1",
      regions: "eu",
    });
    await api.getHighProbBudget("euroleague");
    await api.analyzeHighProb("nba", {
      as_of_utc: "2027-07-17T16:00:00Z",
      game_id: "nba-web-1",
      max_events: 1,
      regions: "eu",
    });

    assert.equal(calls.length, 26);
    for (const call of calls) {
      assert.equal(call.url.startsWith("/api/v1/"), true);
      assert.equal(call.method === "GET" || call.method === "POST", true);
    }
    assert.equal(calls[0].url, "/api/v1/system/status");
    assert.equal(calls[1].url, "/api/v1/leagues");
    assert.equal(calls[2].url.includes("as_of_utc="), true);
    assert.equal(calls[3].url, "/api/v1/leagues/nba/analyze/slate");
    assert.equal(calls[4].url, "/api/v1/leagues/nba/analyze/game");
    assert.equal(calls[5].url, "/api/v1/leagues/nba/gemini/manual-audit");
    assert.equal(calls[5].body instanceof FormData, true);
    assert.equal(calls[6].url.includes("status=open"), true);
    assert.equal(calls[6].url.includes("verdict="), false);
    assert.equal(calls[7].url, "/api/v1/leagues/nba/signals/7");
    assert.equal(calls[8].url, "/api/v1/leagues/nba/signals/7/settle");
    assert.equal(calls[9].url.includes("/api/v1/leagues/nba/metrics?"), true);
    assert.equal(calls[10].url, "/api/v1/leagues/nba/calibration-review");
    assert.equal(calls[11].url.includes("/api/v1/leagues/nba/games?as_of_utc="), true);
    assert.equal(calls[12].url, "/api/v1/leagues/euroleague/games");
    assert.equal(calls[13].url, "/api/v1/leagues/ncaab/games");
    assert.equal(calls[14].url.includes("date=2027-07-18"), true);
    assert.equal(calls[15].url.includes("days=5"), true);
    assert.equal(calls[16].url.includes("/api/v1/leagues/nba/injuries?as_of_utc="), true);
    assert.equal(calls[17].url, "/api/v1/leagues/euroleague/injuries");
    assert.equal(calls[18].url, "/api/v1/leagues/ncaab/injuries");
    assert.equal(calls[19].url.includes("/api/v1/leagues/nba/line-movements?as_of_utc="), true);
    assert.equal(calls[20].url, "/api/v1/leagues/euroleague/line-movements");
    assert.equal(calls[21].url, "/api/v1/leagues/ncaab/line-movements");
    assert.equal(calls[22].url, "/api/v1/leagues/nba/games/refresh");
    assert.equal(calls[22].method, "POST");
    assert.equal(calls[23].url.includes("/api/v1/leagues/nba/high-prob/budget?"), true);
    assert.equal(calls[23].url.includes("regions=eu"), true);
    assert.equal(calls[23].method, "GET");
    assert.equal(calls[24].url, "/api/v1/leagues/euroleague/high-prob/budget");
    assert.equal(calls[25].url, "/api/v1/leagues/nba/analyze/high-prob");
    assert.equal(calls[25].method, "POST");
  });

  it("parses JSON ErrorResponse, detail fallback, and non-JSON error responses (E09, E10)", async () => {
    const api409 = createApiClient(async () =>
      makeJsonResponse(409, {
        error_code: "gemini_invocation_blocked",
        message: "Requires manual_override=True",
      })
    );
    await assert.rejects(
      () => api409.runManualGeminiAudit("nba", new FormData()),
      (err) => {
        assert.equal(err instanceof ApiError, true);
        assert.equal(err.status, 409);
        assert.equal(err.errorCode, "gemini_invocation_blocked");
        assert.equal(err.message, "Requires manual_override=True");
        return true;
      }
    );

    const apiDetail = createApiClient(async () =>
      makeJsonResponse(422, { detail: "Invalid payload" })
    );
    await assert.rejects(
      () => apiDetail.getSystemStatus(),
      (err) => err.status === 422 && err.errorCode === "http_422" && err.message === "Invalid payload"
    );

    const apiNonJson = createApiClient(async () => ({
      ok: false,
      status: 502,
      async json() {
        throw new SyntaxError("bad json");
      },
    }));
    await assert.rejects(
      () => apiNonJson.getSystemStatus(),
      (err) => err.status === 502 && err.errorCode === "http_502" && err.message.includes("no JSON")
    );
  });

  it("rejects traversal segments before invoking fetch (E07)", async () => {
    let called = false;
    const api = createApiClient(async () => {
      called = true;
      return makeJsonResponse(200, {});
    });
    await assert.rejects(() => api.getSignal("nba", "1/../2"));
    assert.equal(called, false);
    const api2 = createApiClient(async (url) => {
      assert.equal(url.includes(".."), false);
      return makeJsonResponse(200, {});
    });
    await api2.getLeagueStatus("nba", "2027-07-17T16:00:00Z");
  });
});
