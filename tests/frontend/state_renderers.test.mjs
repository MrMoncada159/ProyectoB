import assert from "node:assert/strict";
import { describe, it } from "node:test";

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
} from "../../frontend/js/renderers.mjs";
import {
  UI_PREFS_STORAGE_KEY,
  clearUiPreferences,
  createInitialState,
  loadUiPreferences,
  reduceState,
  saveUiPreferences,
} from "../../frontend/js/state.mjs";

const XSS = `<script>alert("xss")</script><img src=x onerror=alert(1)>`;

describe("T05 — state.mjs & renderers.mjs (E01-E06, E11-E12, E16, INV-UI-01..07)", () => {
  it("purges every league-scoped slice on SELECT_LEAGUE (E16, INV-UI-07)", () => {
    let state = createInitialState();
    state = reduceState(state, { type: "SET_BUSY", payload: true });
    state = reduceState(state, {
      type: "SET_SYSTEM_STATUS",
      payload: { server_time_utc: "2027-07-17T16:00:00.000000Z" },
    });
    state = reduceState(state, { type: "SET_LEAGUES", payload: [{ config: { league_id: "nba" } }] });
    state = reduceState(state, { type: "SET_AS_OF_UTC", payload: "2027-07-17T16:00:00Z" });
    state = reduceState(state, { type: "SET_LEAGUE_STATUS", payload: { league_id: "nba" } });
    state = reduceState(state, { type: "SET_ANALYSIS_MODE", payload: "high_prob_alternates" });
    state = reduceState(state, { type: "SET_HIGH_PROB_REGIONS", payload: "us" });
    state = reduceState(state, { type: "SET_HIGH_PROB_MAX_EVENTS", payload: 3 });
    state = reduceState(state, { type: "SET_HIGH_PROB_BUDGET", payload: { odds_api_remaining: 10 } });
    state = reduceState(state, {
      type: "SET_ANALYSIS",
      payload: { warnings: ["w1"], quota_summary: { qualifying_persisted: 0 } },
    });
    state = reduceState(state, { type: "ADD_WARNING", payload: "w2" });
    state = reduceState(state, { type: "ADD_WARNING", payload: "w2" });
    state = reduceState(state, { type: "ADD_WARNING", payload: "" });
    state = reduceState(state, { type: "SET_MANUAL_AUDIT", payload: { audit_id: 1 } });
    state = reduceState(state, { type: "SET_SIGNALS", payload: { signals: [] } });
    state = reduceState(state, { type: "SET_SELECTED_SIGNAL", payload: { signal_id: 1 } });
    state = reduceState(state, { type: "SET_METRICS", payload: { total_signals: 1 } });
    state = reduceState(state, { type: "SET_ERROR", payload: { errorCode: "x", message: "m" } });
    state = reduceState(state, { type: "CLEAR_ERROR" });

    assert.equal(state.leagueWarnings.length, 2);
    assert.equal(Object.isFrozen(state), true);

    const unchanged = reduceState(state, { type: "SELECT_LEAGUE", payload: "invalid" });
    assert.equal(unchanged, state);
    assert.equal(reduceState(state, { type: "NOOP" }), state);

    const switched = reduceState(state, { type: "SELECT_LEAGUE", payload: "euroleague" });
    assert.equal(switched.activeLeagueId, "euroleague");
    assert.equal(switched.leagueStatus, null);
    assert.equal(switched.lastAnalysis, null);
    assert.equal(switched.lastManualAudit, null);
    assert.equal(switched.signalsResponse, null);
    assert.equal(switched.selectedSignal, null);
    assert.equal(switched.metrics, null);
    assert.equal(switched.highProbBudget, null);
    assert.equal(switched.highProbSummary, null);
    assert.equal(switched.leagueWarnings.length, 0);
    assert.equal(switched.analysisMode, "high_prob_alternates");
    assert.equal(switched.highProbRegions, "us");
    assert.equal(switched.highProbMaxEvents, 3);
  });

  it("renders MOCK_MODE, Hard Cap, and stale warnings safely escaped (E01, E02, E03, E06)", () => {
    assert.equal(renderSystemStatusBar(null).includes("Cargando"), true);
    const html = renderSystemStatusBar(
      {
        mock_mode: true,
        server_time_utc: "2027-07-17T16:00:00.000000Z",
        usage_date_utc: "2027-07-17",
        api_version: "1.0.0",
        providers: [
          { provider: "odds_api", used: 50, limit: 50, remaining: 0, cap_reached: true },
          { provider: "gemini_api", used: 3, limit: 30, remaining: 27, cap_reached: false },
        ],
        warnings: [`Daily hard cap reached ${XSS}`],
      },
      ["Serving stale cache fallback"]
    );
    assert.equal(html.includes("MOCK_MODE ACTIVO"), true);
    assert.equal(html.includes("HARD CAP ALCANZADO"), true);
    assert.equal(html.includes("warn-strong"), true);
    assert.equal(html.includes("<script>"), false);
    assert.equal(html.includes("&lt;script&gt;"), true);

    const liveHtml = renderSystemStatusBar({
      mock_mode: false,
      providers: [],
      warnings: [],
    });
    assert.equal(liveHtml.includes("MODO REAL"), true);
  });

  it("renders league selector and Go-Live Gate fail-closed (E05)", () => {
    assert.equal(renderLeagueSelector([], "nba").includes("Sin ligas"), true);
    const sel = renderLeagueSelector(
      [
        { config: { league_id: "nba" }, readiness_status: "EN_PRUEBAS" },
        { config: { league_id: "euroleague" }, readiness_status: "LISTA_PARA_OPERAR" },
      ],
      "nba"
    );
    assert.equal(sel.includes("is-active"), true);
    assert.equal(sel.includes("Euroliga"), true);

    assert.equal(renderLeagueBoardAndGate(null).includes("Selecciona una liga"), true);
    const board = renderLeagueBoardAndGate({
      league_id: "nba",
      config: {
        league_id: "nba",
        regulation_minutes: 48,
        distribution: "student_t",
        df: 8.0,
        max_sigma_spread: 14.5,
        max_sigma_total: 19.0,
        min_ev_pct: 2.0,
        max_drawdown_fraction: 0.15,
        stake_limits: {
          kelly_fraction: 0.25,
          max_stake_fraction: 0.02,
          max_daily_exposure_fraction: 0.06,
        },
        alt_line_min_prob: 0.7,
        alt_line_min_ev_pct: 2.5,
      },
      go_live_gate: {
        readiness_status: "LISTA_PARA_OPERAR",
        settled_signals: 12,
        min_signals_required: 200,
        min_signals_met: false,
        mean_clv_pct: 1.2,
        positive_clv_met: true,
        model_log_loss: 0.61,
        market_log_loss: 0.63,
        beats_market_logloss_met: true,
        calibration_reviewed: false,
        blocking_reasons: [`Need 200 ${XSS}`],
      },
    });
    assert.equal(board.includes("EN_PRUEBAS"), true);
    assert.equal(board.includes("Inconsistencia en Gate"), true);
    assert.equal(board.includes("<script>"), false);
  });

  it("renders main vs alternate analysis, untrusted verdict, and manual Gemini result (E04, E06)", () => {
    assert.equal(renderAnalysisPanel(null).includes("Ejecuta un analisis"), true);
    const html = renderAnalysisPanel({
      games_analyzed: 1,
      total_signals: 2,
      approved_signals: 1,
      daily_exposure_used_fraction: 0.02,
      warnings: [`warn ${XSS}`],
      game_results: [
        {
          signals: [
            {
              signal_id: 10,
              game_id: "nba-web-1",
              tipoff_utc: "2027-07-17T19:00:00.000000Z",
              market: "spread",
              is_alternate: false,
              selection: "home",
              line: -4.5,
              bookmaker_key: "pinnacle",
              decimal_odds: 3.4,
              model_prob: 0.45,
              fair_odds: 2.22,
              ev_pct: 53.0,
              recommended_stake_pct: 2.0,
              stake_pct: 0.0,
              breakers: [],
              verdict: "BOGUS",
            },
            {
              signal_id: 11,
              game_id: "nba-web-1",
              tipoff_utc: "2027-07-17T19:00:00.000000Z",
              market: "total",
              is_alternate: true,
              selection: "over",
              line: 208.5,
              bookmaker_key: "pinnacle",
              decimal_odds: 1.34,
              model_prob: 0.8,
              fair_odds: 1.25,
              ev_pct: 7.2,
              recommended_stake_pct: 1.1,
              stake_pct: 1.1,
              breakers: ["ev_below_min"],
              verdict: "APROBAR",
            },
          ],
        },
      ],
    });
    assert.equal(html.includes("Lineas principales"), true);
    assert.equal(html.includes("Lineas alternativas"), true);
    assert.equal(html.includes("Valor no confiable"), true);
    assert.equal(html.includes("REVISION_MANUAL"), true);
    assert.equal(html.includes("APROBAR"), true);
    assert.equal(html.includes("(rec. 2.00%)"), true);
    assert.equal(html.includes("<script>"), false);

    assert.equal(renderManualGeminiResult(null).includes("manual_gemini_audits"), true);
    const manualHtml = renderManualGeminiResult({
      audit: {
        audit_id: 3,
        game_id: "nba-web-1",
        math_passed: false,
        manual_override: true,
        verdict: "DESCARTAR",
        created_at_utc: "2027-07-17T16:00:00.000000Z",
        warnings_json: "[]",
        gemini_json: JSON.stringify({ summary: XSS }),
      },
    });
    assert.equal(manualHtml.includes("DESCARTAR"), true);
    assert.equal(manualHtml.includes("<script>"), false);

    // Single-game GameAnalysisResult shape (direct signals array) + empty alternate lines + live gate
    const singleGameHtml = renderAnalysisPanel({
      game_id: "nba-web-2",
      model_version: "nba-v1",
      critical_data_complete: false,
      signals: [],
    });
    assert.equal(singleGameHtml.includes("Datos criticos completos: No"), true);
    assert.equal(singleGameHtml.includes("Sin lineas emitidas"), true);

    const liveBoard = renderLeagueBoardAndGate({
      league_id: "euroleague",
      config: {
        league_id: "euroleague",
        regulation_minutes: 40,
        distribution: "normal",
        df: null,
        max_sigma_spread: 12.0,
        max_sigma_total: 16.0,
        min_ev_pct: 2.0,
        max_drawdown_fraction: 0.15,
        stake_limits: { kelly_fraction: 0.25, max_stake_fraction: 0.02, max_daily_exposure_fraction: 0.06 },
        alt_line_min_prob: null,
        alt_line_min_ev_pct: null,
      },
      go_live_gate: {
        readiness_status: "LISTA_PARA_OPERAR",
        settled_signals: 210,
        min_signals_required: 200,
        min_signals_met: true,
        mean_clv_pct: 1.5,
        positive_clv_met: true,
        model_log_loss: 0.58,
        market_log_loss: 0.62,
        beats_market_logloss_met: true,
        calibration_reviewed: true,
        blocking_reasons: [],
      },
    });
    assert.equal(liveBoard.includes("LISTA_PARA_OPERAR"), true);
    assert.equal(liveBoard.includes("Deshabilitado"), true);
    assert.equal(liveBoard.includes("Sin motivos de bloqueo"), true);
  });

  it("renders read-only snapshot, history, metrics, calibration, and errors (E11, E12, INV-UI-06)", () => {
    assert.equal(renderSignalsHistory(null).includes("No hay senales"), true);
    const openSig = {
      signal_id: 1,
      league_id: "nba",
      game_id: "nba-web-1",
      odds_event_id: "ev-1",
      as_of_utc: "2027-07-17T16:00:00.000000Z",
      usage_date_utc: "2027-07-17",
      tipoff_utc: "2027-07-17T19:00:00.000000Z",
      market: "spread",
      is_alternate: false,
      selection: "home",
      line: -4.5,
      bookmaker_key: "pinnacle",
      decimal_odds: 2.0,
      model_version: "nba-v1",
      model_prob: 0.55,
      fair_odds: 1.82,
      market_fair_prob: 0.5,
      ev_pct: 10.0,
      recommended_stake_pct: 1.25,
      stake_pct: 1.25,
      breakers: [],
      verdict: "APROBAR",
      closing_odds: null,
      closing_fair_odds: null,
      clv_pct: null,
      home_score: null,
      away_score: null,
      settlement_outcome: null,
      pnl_units: null,
      settled_at_utc: null,
      features_json: '{"a":1}',
      raw_odds_json: '{"b":2}',
      gemini_json: JSON.stringify({ summary: XSS }),
    };
    const settledSig = {
      ...openSig,
      signal_id: 2,
      home_score: 110,
      away_score: 100,
      settlement_outcome: "win",
      pnl_units: 1.25,
      settled_at_utc: "2027-07-17T22:00:00.000000Z",
    };

    const history = renderSignalsHistory({
      as_of_utc: "2027-07-17T16:00:00.000000Z",
      signals: [openSig, settledSig],
    });
    assert.equal(history.includes('data-action="prefill-settle" data-signal-id="1"'), true);
    assert.equal(history.includes('data-action="prefill-settle" data-signal-id="2"'), false);

    const historyWithMoves = renderSignalsHistory(
      {
        as_of_utc: "2027-07-17T16:00:00.000000Z",
        signals: [openSig, settledSig],
      },
      {
        lineMovementsBySignalId: {
          1: {
            signal_id: 1,
            line_taken: -4.5,
            closing_line: -6.0,
            line_move_favorable_pts: 1.5,
            direction: "favorable",
            clv_pct: null,
          },
          2: {
            signal_id: 2,
            line_taken: -4.5,
            closing_line: -3.0,
            line_move_favorable_pts: -1.5,
            direction: "unfavorable",
            clv_pct: -2.5,
          },
        },
      }
    );
    assert.equal(historyWithMoves.includes("lm-badge-fav"), true);
    assert.equal(historyWithMoves.includes("lm-badge-unfav"), true);
    assert.equal(historyWithMoves.includes("-4.5 -&gt; -6.0 (+1.50 pts)"), true);
    assert.equal(historyWithMoves.includes("-4.5 -&gt; -3.0 (-1.50 pts)"), true);
    assert.equal(historyWithMoves.includes("-2.50%"), true);
    assert.equal(historyWithMoves.includes("<input"), false);
    assert.equal(historyWithMoves.includes("<script>"), false);

    const historyFlat = renderSignalsHistory(
      { as_of_utc: "2027-07-17T16:00:00.000000Z", signals: [openSig] },
      {
        lineMovementsBySignalId: {
          1: {
            signal_id: 1,
            line_taken: -4.5,
            closing_line: -4.5,
            line_move_favorable_pts: 0,
            direction: "flat",
            clv_pct: null,
          },
        },
      }
    );
    assert.equal(historyFlat.includes("lm-badge-flat"), true);

    assert.equal(renderImmutableSnapshot(null).includes("Selecciona"), true);
    const snap = renderImmutableSnapshot(settledSig);
    assert.equal(snap.includes("Snapshot inmutable #2 — Solo lectura"), true);
    assert.equal(snap.includes("<input"), false);
    assert.equal(snap.includes("<textarea"), false);
    assert.equal(snap.includes("<select"), false);
    assert.equal(snap.includes("<script>"), false);

    assert.equal(renderMetricsAndCalibration(null).includes("Sin metricas"), true);
    const metricsHtml = renderMetricsAndCalibration({
      total_signals: 1,
      open_approved_signals: 0,
      settled_approved_signals: 1,
      wins: 1,
      half_wins: 0,
      pushes: 0,
      half_losses: 0,
      losses: 0,
      mean_clv_pct: 2.0,
      clv_sample_size: 1,
      yield_pct: 100.0,
      total_pnl_units: 1.25,
      total_staked_units: 1.25,
      current_equity_units: 101.25,
      peak_equity_units: 101.25,
      current_drawdown_fraction: 0,
      max_drawdown_fraction: 0,
      daily_exposure_used_fraction: 0.0125,
      model_log_loss: 0.59,
      market_log_loss: 0.69,
      ece: 0.05,
      calibration_bins: [
        {
          bin_index: 5,
          bin_lower: 0.5,
          bin_upper: 0.6,
          count: 1,
          weight_sum: 1.0,
          mean_predicted_prob: 0.55,
          empirical_win_rate: 1.0,
          abs_gap: 0.45,
        },
      ],
    });
    assert.equal(metricsHtml.includes("<svg "), true);
    assert.equal(metricsHtml.includes("50%–60%"), true);

    assert.equal(renderErrorBanner(null), "");
    const errHtml = renderErrorBanner({ errorCode: "boom", message: XSS, hint: `Tip ${XSS}` });
    assert.equal(errHtml.includes("boom"), true);
    assert.equal(errHtml.includes("error-hint"), true);
    assert.equal(errHtml.includes("<script>"), false);
  });

  it("handles localStorage preferences safely and preserves them on league switch (Spec 09 E12, E18)", () => {
    const map = new Map();
    const memStorage = {
      getItem: (k) => (map.has(k) ? map.get(k) : null),
      setItem: (k, v) => map.set(k, v),
      removeItem: (k) => map.delete(k),
    };
    assert.deepEqual(loadUiPreferences(null), {
      viewMode: "simple",
      practiceBankrollInput: "",
      practiceBankroll: null,
      practiceCurrency: "$",
    });
    assert.equal(saveUiPreferences(null, { viewMode: "advanced" }), false);
    assert.equal(clearUiPreferences(null), false);

    const throwingStorage = {
      getItem: () => {
        throw new Error("blocked");
      },
      setItem: () => {
        throw new Error("blocked");
      },
      removeItem: () => {
        throw new Error("blocked");
      },
    };
    assert.equal(loadUiPreferences(throwingStorage).viewMode, "simple");
    assert.equal(saveUiPreferences(throwingStorage, { viewMode: "advanced" }), false);
    assert.equal(clearUiPreferences(throwingStorage), false);

    memStorage.setItem(UI_PREFS_STORAGE_KEY, "{not-json");
    assert.equal(loadUiPreferences(memStorage).viewMode, "simple");
    memStorage.setItem(UI_PREFS_STORAGE_KEY, "123");
    assert.equal(loadUiPreferences(memStorage).practiceCurrency, "$");
    memStorage.setItem(
      UI_PREFS_STORAGE_KEY,
      JSON.stringify({ viewMode: "advanced", practiceBankrollInput: "-50", practiceCurrency: "€" })
    );
    const badLoaded = loadUiPreferences(memStorage);
    assert.equal(badLoaded.viewMode, "advanced");
    assert.equal(badLoaded.practiceBankroll, null);
    assert.equal(badLoaded.practiceCurrency, "€");

    assert.equal(
      saveUiPreferences(memStorage, {
        viewMode: "advanced",
        practiceBankrollInput: "1500,5",
        practiceCurrency: "u",
      }),
      true
    );
    const goodLoaded = loadUiPreferences(memStorage);
    assert.equal(goodLoaded.practiceBankroll, 1500.5);
    assert.equal(goodLoaded.practiceCurrency, "u");
    assert.equal(clearUiPreferences(memStorage), true);
    assert.equal(map.has(UI_PREFS_STORAGE_KEY), false);

    let state = createInitialState();
    state = reduceState(state, { type: "HYDRATE_UI_PREFS", payload: goodLoaded });
    state = reduceState(state, { type: "SET_VIEW_MODE", payload: "simple" });
    state = reduceState(state, { type: "SET_PRACTICE_CURRENCY", payload: "€" });
    state = reduceState(state, { type: "SET_PRACTICE_BANKROLL", payload: "1000" });
    assert.equal(state.practiceBankroll, 1000);
    state = reduceState(state, { type: "SET_PRACTICE_BANKROLL", payload: "bad" });
    assert.equal(state.practiceBankroll, null);
    assert.equal(typeof state.practiceBankrollError, "string");
    state = reduceState(state, { type: "CLEAR_PRACTICE_BANKROLL" });
    assert.equal(state.practiceBankrollInput, "");
    assert.equal(state.practiceBankrollError, null);
    state = reduceState(state, { type: "SET_PRACTICE_BANKROLL", payload: "500" });
    state = reduceState(state, {
      type: "SET_SCHEDULED_GAMES",
      payload: [
        { game_id: "g1", home_team_name: "Boston", away_team_name: "Lakers" },
        { game_id: "g2", home_team_name: "Denver", away_team_name: "Miami" },
      ],
    });
    assert.equal(state.selectedGameId, "g1");
    state = reduceState(state, { type: "SET_SELECTED_GAME", payload: "g2" });
    state = reduceState(state, {
      type: "SET_SCHEDULED_GAMES",
      payload: [{ game_id: "g2", home_team_name: "Denver", away_team_name: "Miami" }],
    });
    assert.equal(state.selectedGameId, "g2");
    state = reduceState(state, { type: "SET_SCHEDULED_GAMES", payload: [] });
    assert.equal(state.selectedGameId, "");

    const withNames = renderAnalysisPanel(
      {
        game_id: "g1",
        model_version: "v1",
        critical_data_complete: true,
        signals: [
          {
            signal_id: 5,
            game_id: "g1",
            tipoff_utc: "2027-07-17T19:00:00.000000Z",
            market: "spread",
            is_alternate: false,
            selection: "home",
            line: -3.5,
            bookmaker_key: "pinnacle",
            decimal_odds: 1.95,
            model_prob: 0.55,
            fair_odds: 1.82,
            ev_pct: 7.2,
            recommended_stake_pct: 1.0,
            stake_pct: 1.0,
            breakers: [],
            verdict: "APROBAR",
          },
        ],
      },
      { gamesById: { g1: { home_team_name: "Boston", away_team_name: "Lakers" } } }
    );
    assert.equal(withNames.includes("Boston vs Lakers"), true);

    state = reduceState(state, {
      type: "SET_SCHEDULED_GAMES",
      payload: [{ game_id: "nba-1", home_team_name: "BOS", away_team_name: "LAL" }],
    });
    state = reduceState(state, {
      type: "SET_INJURIES",
      payload: {
        league_id: "nba",
        source: "mock_fixture",
        degraded: false,
        is_stale: false,
        teams: { BOS: { team_id: "BOS", team_name: "Boston", entries: [] } },
      },
    });
    assert.equal(Object.hasOwn(state.injuriesByTeamId, "BOS"), true);
    state = reduceState(state, { type: "SET_INJURIES", payload: null });
    assert.equal(Object.keys(state.injuriesByTeamId).length, 0);
    state = reduceState(state, {
      type: "SET_INJURIES",
      payload: {
        league_id: "nba",
        source: "mock_fixture",
        teams: { LAL: { team_id: "LAL", team_name: "Lakers", entries: [] } },
      },
    });
    state = reduceState(state, {
      type: "SET_LINE_MOVEMENTS",
      payload: {
        movements: [
          { signal_id: 11, direction: "favorable", line_taken: -4.5, closing_line: -6.0 },
        ],
      },
    });
    assert.equal(Object.hasOwn(state.lineMovementsBySignalId, "11"), true);
    state = reduceState(state, { type: "SET_SCHEDULE_DATE", payload: " 2026-12-27 " });
    state = reduceState(state, { type: "SET_SCHEDULE_REFRESHING", payload: true });
    state = reduceState(state, {
      type: "SET_SCHEDULE_FEEDBACK",
      payload: { tone: "ok", text: "Actualizado", warnings: [] },
    });
    assert.equal(state.scheduleDateFilter, "2026-12-27");
    assert.equal(state.scheduleRefreshing, true);
    assert.equal(state.scheduleFeedback.text, "Actualizado");
    const switched = reduceState(state, { type: "SELECT_LEAGUE", payload: "ncaab" });
    assert.equal(switched.scheduledGames.length, 0);
    assert.equal(Object.keys(switched.gamesById).length, 0);
    assert.equal(switched.selectedGameId, "");
    assert.equal(switched.scheduleDateFilter, "");
    assert.equal(switched.scheduleRefreshing, false);
    assert.equal(switched.scheduleFeedback, null);
    assert.equal(switched.injuriesReport, null);
    assert.equal(Object.keys(switched.injuriesByTeamId).length, 0);
    assert.equal(Object.keys(switched.lineMovementsBySignalId).length, 0);
    assert.equal(switched.practiceBankroll, 500);
    assert.equal(switched.practiceCurrency, "€");
    assert.equal(switched.viewMode, "simple");

    // Loading state transitions & league-switch purge
    let loading = reduceState(switched, {
      type: "SET_LOADING",
      payload: { action: "analyze_slate", message: "Consultando cuotas..." },
    });
    assert.equal(loading.busy, true);
    assert.equal(loading.loadingAction, "analyze_slate");
    assert.equal(loading.loadingMessage, "Consultando cuotas...");

    loading = reduceState(loading, { type: "SET_BUSY", payload: true });
    assert.equal(loading.loadingAction, "analyze_slate");

    const clearedByBusy = reduceState(loading, { type: "SET_BUSY", payload: false });
    assert.equal(clearedByBusy.busy, false);
    assert.equal(clearedByBusy.loadingAction, null);
    assert.equal(clearedByBusy.loadingMessage, "");

    const loadingAgain = reduceState(clearedByBusy, {
      type: "SET_LOADING",
      payload: { action: "refresh_schedule", message: "Actualizando..." },
    });
    const purgedByLeague = reduceState(loadingAgain, { type: "SELECT_LEAGUE", payload: "nba" });
    assert.equal(purgedByLeague.loadingAction, null);
    assert.equal(purgedByLeague.loadingMessage, "");

    const clearedByNull = reduceState(loadingAgain, { type: "SET_LOADING", payload: null });
    assert.equal(clearedByNull.busy, false);
    assert.equal(clearedByNull.loadingAction, null);
    assert.equal(clearedByNull.loadingMessage, "");
  });
});
