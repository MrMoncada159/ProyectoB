import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  calculatePracticeStakeAmount,
  computeHoursToTipoff,
  extractTechnicalDetails,
  formatFriendlyApiError,
  formatLineMovementSummary,
  groupSignalsByGame,
  renderAnalysisSkeletons,
  renderGlobalStatusBanner,
  renderGlossaryAccordion,
  renderHighProbQuotaNotice,
  renderLoadingProgressBanner,
  renderScheduleFeedback,
  renderSimpleSignalCards,
  summarizeMatchupInjuries,
  summarizeSignalReason,
  translateBetHuman,
} from "../../frontend/js/explainers.mjs";

const XSS = `<script>alert("xss")</script><img src=x onerror=alert(1)>`;

describe("Spec 09 T01-T05 — explainers.mjs", () => {
  it("T01: computes practice stake amounts safely and forces 0 unless APROBAR (E01-E05)", () => {
    const approvedUsd = calculatePracticeStakeAmount({
      verdict: "APROBAR",
      stakePct: 1.25,
      bankroll: 1000,
      currency: "$",
    });
    assert.equal(approvedUsd.showAmount, true);
    assert.equal(approvedUsd.effectivePct, 1.25);
    assert.equal(approvedUsd.amount, 12.5);
    assert.equal(approvedUsd.label.includes("$12.50 (practica)"), true);

    const approvedEur = calculatePracticeStakeAmount({
      verdict: "APROBAR",
      stakePct: 2.0,
      bankroll: 500,
      currency: "€",
    });
    assert.equal(approvedEur.label.includes("€10.00 (practica)"), true);

    const approvedUnits = calculatePracticeStakeAmount({
      verdict: "APROBAR",
      stakePct: 1.5,
      bankroll: 100,
      currency: "u",
    });
    assert.equal(approvedUnits.label.includes("1.50 u (practica)"), true);

    const noBankroll = calculatePracticeStakeAmount({
      verdict: "APROBAR",
      stakePct: 1.0,
      bankroll: null,
      currency: "$",
    });
    assert.equal(noBankroll.showAmount, false);
    assert.equal(noBankroll.amount, null);
    assert.equal(noBankroll.label, "1.00% de la banca");

    const zeroStake = calculatePracticeStakeAmount({
      verdict: "APROBAR",
      stakePct: 0,
      bankroll: 1000,
      currency: "$",
    });
    assert.equal(zeroStake.effectivePct, 0);
    assert.equal(zeroStake.label, "0.00% de la banca");

    const review = calculatePracticeStakeAmount({
      verdict: "REVISION_MANUAL",
      stakePct: 1.8,
      bankroll: 1000,
      currency: "$",
      recommendedStakePct: 1.8,
    });
    assert.equal(review.showAmount, false);
    assert.equal(review.effectivePct, 0);
    assert.equal(review.amount, null);
    assert.equal(review.label.includes("$0.00 (practica)"), true);
    assert.equal(review.note.includes("1.80%"), true);

    const reviewNoBankroll = calculatePracticeStakeAmount({
      verdict: "REVISION_MANUAL",
      stakePct: 0,
      bankroll: null,
      currency: "$",
    });
    assert.equal(reviewNoBankroll.label, "0.00% efectivo (pendiente de revision)");
    assert.equal(reviewNoBankroll.note, null);

    const discard = calculatePracticeStakeAmount({
      verdict: "DESCARTAR",
      stakePct: 1.5,
      bankroll: 1000,
      currency: "$",
    });
    assert.equal(discard.effectivePct, 0);
    assert.equal(discard.amount, null);
    assert.equal(discard.label, "0.00% — No apostar");

    const bogus = calculatePracticeStakeAmount({
      verdict: "OK",
      stakePct: 1.5,
      bankroll: 1000,
      currency: "$",
    });
    assert.equal(bogus.effectivePct, 0);
    assert.equal(bogus.amount, null);
  });

  it("T02: translates all 12 spread/total line patterns including quarters and alternates (E06-E09)", () => {
    assert.equal(translateBetHuman({ market: "spread", selection: "home", line: NaN }).title, "Linea no disponible");

    const spNegHalf = translateBetHuman({
      market: "spread",
      selection: "home",
      line: -7.5,
      homeTeam: "Celtics",
      awayTeam: "Lakers",
      isAlternate: true,
    });
    assert.equal(spNegHalf.title, "Celtics -7.5");
    assert.equal(spNegHalf.explanation.includes("8 puntos o mas"), true);
    assert.equal(spNegHalf.isAlternate, true);

    const spPosHalf = translateBetHuman({
      market: "spread",
      selection: "away",
      line: 7.5,
      homeTeam: "Celtics",
      awayTeam: "Lakers",
    });
    assert.equal(spPosHalf.title, "Lakers +7.5");
    assert.equal(spPosHalf.explanation.includes("hasta 7 puntos"), true);

    const spNegInt = translateBetHuman({ market: "spread", selection: "home", line: -4.0 });
    assert.equal(spNegInt.isIntegerLine, true);
    assert.equal(spNegInt.explanation.includes("exactamente 4, se devuelve"), true);

    const spPosInt = translateBetHuman({ market: "spread", selection: "away", line: 4.0 });
    assert.equal(spPosInt.isIntegerLine, true);
    assert.equal(spPosInt.explanation.includes("pierde por exactamente 4, se devuelve"), true);

    const spZero = translateBetHuman({ market: "spread", selection: "home", line: -0.0 });
    assert.equal(spZero.isIntegerLine, true);
    assert.equal(spZero.title.includes("-0"), false);
    assert.equal(spZero.explanation.includes("si empata"), true);

    const spQuarterNeg = translateBetHuman({ market: "spread", selection: "home", line: -3.25 });
    assert.equal(spQuarterNeg.isQuarterLine, true);
    assert.equal(spQuarterNeg.explanation.includes("-3.5 y -3.0"), true);

    const spQuarterPos = translateBetHuman({ market: "spread", selection: "away", line: 3.75 });
    assert.equal(spQuarterPos.isQuarterLine, true);
    assert.equal(spQuarterPos.explanation.includes("+3.5 y +4.0"), true);

    const totOverHalf = translateBetHuman({ market: "total", selection: "over", line: 224.5 });
    assert.equal(totOverHalf.title, "Mas de 224.5 puntos (Over)");
    assert.equal(totOverHalf.explanation.includes("minimo 225 puntos"), true);

    const totUnderHalf = translateBetHuman({ market: "total", selection: "under", line: 224.5 });
    assert.equal(totUnderHalf.title, "Menos de 224.5 puntos (Under)");
    assert.equal(totUnderHalf.explanation.includes("maximo 224 puntos"), true);

    const totOverInt = translateBetHuman({ market: "total", selection: "over", line: 220.0 });
    assert.equal(totOverInt.isIntegerLine, true);
    assert.equal(totOverInt.explanation.includes("exactamente 220, se devuelve"), true);

    const totOverQ = translateBetHuman({ market: "total", selection: "over", line: 221.25 });
    assert.equal(totOverQ.isQuarterLine, true);
    assert.equal(totOverQ.explanation.includes("221.0 y 221.5"), true);

    const totUnderQ = translateBetHuman({ market: "total", selection: "under", line: 221.75 });
    assert.equal(totUnderQ.isQuarterLine, true);
    assert.equal(totUnderQ.explanation.includes("221.5 y 222.0"), true);
  });

  it("T03: covers all 10 summarizeSignalReason priority branches", () => {
    assert.equal(summarizeSignalReason(null).includes("conservadora"), true);
    assert.equal(
      summarizeSignalReason({ breakers: ["missing_critical_data"] }).includes("Faltan datos"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: ["daily_exposure_exhausted"] }).includes("6%"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: ["drawdown_limit"] }).includes("drawdown"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: ["sigma_above_max"] }).includes("varianza"),
      true
    );
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        gemini_json: JSON.stringify({ qualitative_flag: "block" }),
      }).includes("bloquea"),
      true
    );
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        gemini_json: JSON.stringify({ qualitative_flag: "caution" }),
      }).includes("cautela"),
      true
    );
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        verdict: "REVISION_MANUAL",
        recommended_stake_pct: 1.0,
        gemini_json: null,
      }).includes("falta completar"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: ["ev_below_min"] }).includes("EV% bajo"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: [], verdict: "APROBAR" }).includes("Ventaja matematica"),
      true
    );
    assert.equal(
      summarizeSignalReason({ breakers: [], verdict: "DESCARTAR" }).includes("conservadora"),
      true
    );
  });

  it("T04: parses technical details defensively and renders cards + glossary XSS-safe (E10, E11, E16)", () => {
    assert.equal(extractTechnicalDetails(null).hasProjectionParams, false);
    const corrupt = extractTechnicalDetails({
      features_json: "{broken",
      raw_odds_json: 42,
      gemini_json: '"string"',
    });
    assert.equal(corrupt.hasProjectionParams, false);
    assert.equal(corrupt.warnings.length, 3);

    const validDetails = extractTechnicalDetails({
      features_json: JSON.stringify({
        is_neutral_site: true,
        data_cutoff_utc: "2027-07-17T12:00:00.000000Z",
        home: {
          team_id: "h1",
          short: { ortg: 118.2, drtg: 109.1, pace: 99.4, efg_pct: 0.56 },
          rest_hours: 48,
          is_back_to_back: true,
          is_three_in_four: true,
        },
        away: null,
      }),
      raw_odds_json: { decimal_odds: 1.95 },
      gemini_json: JSON.stringify({
        report: {
          qualitative_flag: "clear",
          load_management_risk: "low",
          summary: `OK ${XSS}`,
          key_injuries: ["None"],
          red_flags: [],
        },
        from_cache: true,
        is_stale: true,
      }),
    });
    assert.equal(validDetails.featuresSummary.isNeutralSite, true);
    assert.equal(validDetails.geminiSummary.fromCache, true);
    assert.equal(validDetails.geminiSummary.isStale, true);

    assert.equal(renderSimpleSignalCards(null).includes("Analizar jornada completa"), true);
    assert.equal(
      renderSimpleSignalCards({ signals: [], warnings: [`warn ${XSS}`] }).includes("No se encontraron lineas"),
      true
    );

    const html = renderSimpleSignalCards(
      {
        game_results: [
          {
            signals: [
              {
                signal_id: 1,
                game_id: "nba-1",
                tipoff_utc: "2027-07-17T19:00:00.000000Z",
                market: "spread",
                is_alternate: false,
                selection: "home",
                line: -4.5,
                bookmaker_key: "pinnacle",
                decimal_odds: 1.95,
                model_prob: 0.58,
                market_fair_prob: 0.51,
                fair_odds: 1.72,
                ev_pct: 13.1,
                recommended_stake_pct: 1.2,
                stake_pct: 1.2,
                breakers: [],
                model_version: "nba-v1",
                verdict: "APROBAR",
                features_json: JSON.stringify({
                  is_neutral_site: false,
                  data_cutoff_utc: "2027-07-17T12:00:00.000000Z",
                  home: { short: { ortg: 115, drtg: 110, pace: 100, efg_pct: 0.54 }, rest_hours: 48, is_back_to_back: false, is_three_in_four: false },
                  away: { short: { ortg: 110, drtg: 112, pace: 98, efg_pct: 0.51 }, rest_hours: 24, is_back_to_back: true, is_three_in_four: false },
                }),
                gemini_json: JSON.stringify({
                  qualitative_flag: "clear",
                  load_management_risk: "low",
                  summary: XSS,
                  key_injuries: [XSS],
                  red_flags: [],
                }),
              },
              {
                signal_id: 2,
                game_id: "nba-2",
                market: "total",
                is_alternate: true,
                selection: "over",
                line: 224.5,
                bookmaker_key: "pinnacle",
                decimal_odds: 1.9,
                ev_pct: -2.0,
                recommended_stake_pct: 0,
                stake_pct: 0,
                breakers: ["ev_below_min"],
                model_version: "nba-v1",
                verdict: "DESCARTAR",
                features_json: "{bad",
                gemini_json: null,
              },
            ],
          },
        ],
      },
      {
        gamesById: {
          "nba-1": { home_team_name: `Celtics ${XSS}`, away_team_name: "Lakers" },
        },
        bankroll: 1000,
        currency: "$",
        readinessStatus: "EN_PRUEBAS",
      }
    );

    assert.equal(html.includes("Mas informacion / ¿Por que?"), true);
    assert.equal(html.includes("Ver partidos descartados (1)"), true);
    assert.equal(html.includes("Proyeccion cruda (μ, σ): no incluida"), true);
    assert.equal(html.includes("Linea alternativa"), true);
    assert.equal(html.includes("Simulado / EN_PRUEBAS"), true);
    assert.equal(html.includes("$12.00 (practica)"), true);
    assert.equal(html.includes("Auditar con Gemini"), true);
    assert.equal(html.includes("<script>"), false);
    assert.equal(html.includes("<input"), false);
    assert.equal(html.includes("<textarea"), false);
    assert.equal(html.includes("<select"), false);

    const onlyDiscarded = renderSimpleSignalCards({
      signals: [{ game_id: "g9", market: "total", selection: "under", line: 210.5, verdict: "DESCARTAR" }],
    });
    assert.equal(onlyDiscarded.includes("Ninguna jugada paso a APROBAR"), true);
    assert.equal(onlyDiscarded.includes("Ver partidos descartados (1)"), true);

    const glossary = renderGlossaryAccordion();
    assert.equal(glossary.includes("EV% (Valor Esperado)"), true);
    assert.equal(glossary.includes("Go-Live Gate"), true);
    assert.equal(glossary.includes("<details"), true);
    assert.equal(glossary.includes("<input"), false);
  });

  it("T05: renders compact global status banner with cap and inconsistent gate alerts (E13-E15)", () => {
    assert.equal(renderGlobalStatusBanner(null, null).includes("Cargando"), true);
    const mockHtml = renderGlobalStatusBanner(
      {
        mock_mode: true,
        providers: [
          { provider: "odds_api", used: 50, limit: 50, remaining: 0, cap_reached: true },
          { provider: "gemini_api", used: 1, limit: 30, remaining: 29, cap_reached: false },
        ],
        warnings: [`Stale cache ${XSS}`],
      },
      {
        league_id: "nba",
        go_live_gate: {
          readiness_status: "LISTA_PARA_OPERAR",
          min_signals_met: false,
          positive_clv_met: true,
          beats_market_logloss_met: true,
          calibration_reviewed: true,
        },
      }
    );
    assert.equal(mockHtml.includes("MOCK_MODE ACTIVO"), true);
    assert.equal(mockHtml.includes("HARD CAP ALCANZADO"), true);
    assert.equal(mockHtml.includes("odds_api"), true);
    assert.equal(mockHtml.includes("quota-grid"), false);
    assert.equal(mockHtml.includes("EN_PRUEBAS"), true);
    assert.equal(mockHtml.includes("Inconsistencia en Gate"), true);
    assert.equal(mockHtml.includes("<script>"), false);

    const liveClean = renderGlobalStatusBanner(
      { mock_mode: false, providers: [], warnings: [] },
      {
        league_id: "nba",
        go_live_gate: {
          readiness_status: "LISTA_PARA_OPERAR",
          min_signals_met: true,
          positive_clv_met: true,
          beats_market_logloss_met: true,
          calibration_reviewed: true,
        },
      }
    );
    assert.equal(liveClean.includes("MODO REAL"), true);
    assert.equal(liveClean.includes("LISTA_PARA_OPERAR"), true);
    assert.equal(liveClean.includes("HARD CAP ALCANZADO"), false);
  });

  it("Spec 10 T05: summarizes matchup injuries and renders XSS-safe badge + details (E14)", () => {
    assert.equal(summarizeMatchupInjuries({}).available, false);
    assert.equal(
      summarizeMatchupInjuries({
        injuriesMeta: { source: "unsupported_league" },
      }).badgeTone,
      "muted"
    );
    assert.equal(
      summarizeMatchupInjuries({
        injuriesMeta: { source: "espn_cache", is_stale: true, degraded: true },
      }).badgeTone,
      "warn"
    );
    assert.equal(
      summarizeMatchupInjuries({
        homeTeamId: "H1",
        awayTeamId: "A1",
        injuriesByTeamId: {},
        injuriesMeta: { source: "espn_live", is_stale: false, degraded: false },
      }).badgeText,
      "Sin bajas relevantes (ESPN)"
    );

    const mixed = summarizeMatchupInjuries({
      homeTeamId: "H1",
      awayTeamId: "A1",
      injuriesByTeamId: {
        H1: {
          entries: [
            { status: "out" },
            { status: "doubtful" },
          ],
        },
        A1: {
          entries: [
            { status: "questionable" },
            { status: "day_to_day" },
          ],
        },
      },
      injuriesMeta: { source: "espn_live", is_stale: false, degraded: false },
    });
    assert.equal(mixed.badgeTone, "danger");
    assert.equal(mixed.badgeText, "Bajas ESPN: 1 OUT · 1 D · 1 Q · 1 DD");

    const html = renderSimpleSignalCards(
      {
        signals: [
          {
            signal_id: 9,
            game_id: "g-inj",
            market: "spread",
            selection: "home",
            line: -3.5,
            verdict: "REVISION_MANUAL",
            bookmaker_key: "pinnacle",
            decimal_odds: 1.95,
            breakers: [],
          },
        ],
      },
      {
        gamesById: {
          "g-inj": {
            home_team_id: "H1",
            home_team_name: "Home",
            away_team_id: "A1",
            away_team_name: "Away",
          },
        },
        injuriesByTeamId: {
          H1: {
            entries: [
              {
                player_name: `Player ${XSS}`,
                status: "out",
                out_for_season: true,
                injury_detail: `Knee ${XSS}`,
                short_comment: `Comment ${XSS}`,
                updated_at_utc: "2027-07-17T14:00:00.000000Z",
              },
            ],
          },
        },
        injuriesMeta: { source: "mock_fixture", is_stale: false, degraded: false },
      }
    );
    assert.equal(html.includes("Bajas ESPN: 1 OUT"), true);
    assert.equal(html.includes("Reporte oficial de lesiones (ESPN)"), true);
    assert.equal(html.includes("OUT / OFS"), true);
    assert.equal(html.includes("<script>"), false);
    assert.equal(html.includes("<input"), false);
    assert.equal(html.includes("<textarea"), false);
    assert.equal(html.includes("<select"), false);
  });

  it("Spec 12 T07: formats line movement summaries and renders inside <details> with XSS safety", () => {
    assert.equal(formatLineMovementSummary(null).available, false);
    assert.equal(formatLineMovementSummary({ direction: "unavailable" }).available, false);
    const fav = formatLineMovementSummary({
      market: "spread",
      line_taken: -4.5,
      closing_line: -6.0,
      line_move_favorable_pts: 1.5,
      direction: "favorable",
      clv_pct: null,
    });
    assert.equal(fav.available, true);
    assert.equal(fav.badgeClass, "lm-badge-fav");
    assert.equal(fav.text, "-4.5 -> -6.0 (+1.50 pts)");
    assert.equal(fav.clvText, "");

    const unfav = formatLineMovementSummary({
      market: "total",
      line_taken: 220.5,
      closing_line: 218.5,
      line_move_favorable_pts: -2.0,
      direction: "unfavorable",
      clv_pct: -1.75,
    });
    assert.equal(unfav.badgeClass, "lm-badge-unfav");
    assert.equal(unfav.clvText, "CLV -1.75%");

    const flat = formatLineMovementSummary({
      market: "spread",
      line_taken: 3.5,
      closing_line: 3.5,
      line_move_favorable_pts: 0,
      direction: "flat",
      clv_pct: 2.1,
    });
    assert.equal(flat.badgeClass, "lm-badge-flat");
    assert.equal(flat.text, "+3.5 -> +3.5 (0.00 pts)");
    assert.equal(flat.clvText, "CLV +2.10%");

    const cardHtml = renderSimpleSignalCards(
      {
        signals: [
          {
            signal_id: 42,
            game_id: "g-lm",
            market: "spread",
            selection: "home",
            line: -4.5,
            verdict: "APROBAR",
            bookmaker_key: "pinnacle",
            decimal_odds: 1.95,
            breakers: [],
          },
        ],
      },
      {
        lineMovementsBySignalId: {
          42: {
            signal_id: 42,
            market: "spread",
            line_taken: -4.5,
            closing_line: -6.0,
            line_move_favorable_pts: 1.5,
            direction: "favorable",
            clv_pct: 3.1,
            closing_reference_bookmaker: XSS,
          },
        },
      }
    );
    assert.equal(cardHtml.includes("Movimiento de linea (cierre)"), true);
    assert.equal(cardHtml.includes("lm-badge-fav"), true);
    assert.equal(cardHtml.includes("-4.5 -&gt; -6.0 (+1.50 pts)"), true);
    assert.equal(cardHtml.includes("CLV +3.10%"), true);
    assert.equal(cardHtml.includes("<script>"), false);
    assert.equal(cardHtml.includes("<input"), false);
    assert.equal(cardHtml.includes("<textarea"), false);
    assert.equal(cardHtml.includes("<select"), false);
  });

  it("Spec 12b T05: formats friendly API errors and schedule feedback with XSS safety (E11, E12)", () => {
    const noOdds = formatFriendlyApiError({
      errorCode: "not_found",
      message: "No unambiguous odds event matched game 'espn_123' in nba",
    });
    assert.equal(noOdds.errorCode, "sin_cuotas_disponibles");
    assert.equal(noOdds.message.includes("aun no han abierto cuotas"), true);
    assert.equal(typeof noOdds.hint, "string");

    const hardCap = formatFriendlyApiError({
      errorCode: "daily_hard_cap_reached",
      message: "Daily hard cap reached",
    });
    assert.equal(hardCap.hint.includes("tope diario"), true);

    const badDate = formatFriendlyApiError({
      errorCode: "adapter_validation_error",
      message: "Invalid date '2026-02-30'",
    });
    assert.equal(badDate.hint.includes("YYYY-MM-DD"), true);

    const plain = formatFriendlyApiError({ errorCode: "other", message: "boom" });
    assert.equal(plain.errorCode, "other");
    assert.equal(plain.hint, null);

    assert.equal(renderScheduleFeedback(null), "");
    assert.equal(renderScheduleFeedback({ text: "   " }), "");
    const okHtml = renderScheduleFeedback({
      tone: "ok",
      text: "Calendario actualizado: 5 partido(s)",
      warnings: [],
    });
    assert.equal(okHtml.includes("schedule-feedback-ok"), true);
    assert.equal(okHtml.includes("<input"), false);

    const warnHtml = renderScheduleFeedback({
      tone: "warn",
      text: `Degradado ${XSS}`,
      warnings: [`Aviso ${XSS}`],
    });
    assert.equal(warnHtml.includes("schedule-feedback-warn"), true);
    assert.equal(warnHtml.includes("<script>"), false);
  });

  it("Spec 14 T07/E14: renders sanity_guard priorities, details, legacy fallback, and XSS safety", () => {
    const sanityRailRaw = JSON.stringify({
      sanity_guard: {
        blend_space: "linear",
        blend_weight: 0.25,
        p_model_raw: 0.72,
        p_market_fair: 0.5,
        p_effective: 0.555,
        ev_pct_raw: 40.4,
        ev_pct_effective: 16.5,
        ev_sanity_rail_triggered: true,
        max_sane_ev_pct: 15.0,
        per_game_cap_status: "within_cap",
        max_game_exposure_pct: 2.0,
        game_exposure_before_pct: 0.0,
        dedup_collapsed_count: 4,
      },
    });
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        verdict: "REVISION_MANUAL",
        raw_odds_json: sanityRailRaw,
      }).includes("Discrepancia extrema"),
      true
    );
    // Gemini BLOCK still outranks EV sanity rail
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        verdict: "DESCARTAR",
        gemini_json: JSON.stringify({ qualitative_flag: "block" }),
        raw_odds_json: sanityRailRaw,
      }).includes("bloquea"),
      true
    );
    assert.equal(
      summarizeSignalReason({
        breakers: [],
        verdict: "DESCARTAR",
        raw_odds_json: JSON.stringify({
          sanity_guard: { per_game_cap_status: "duplicate_side_blocked" },
        }),
      }).includes("doble exposicion"),
      true
    );
    assert.equal(
      summarizeSignalReason({
        breakers: ["daily_exposure_exhausted"],
        verdict: "DESCARTAR",
        raw_odds_json: JSON.stringify({
          sanity_guard: { per_game_cap_status: "exhausted" },
        }),
      }).includes("tope maximo de exposicion por partido"),
      true
    );

    const cardHtml = renderSimpleSignalCards({
      signals: [
        {
          signal_id: 99,
          game_id: "g-sg",
          market: "spread",
          selection: "away",
          line: 11.5,
          verdict: "REVISION_MANUAL",
          bookmaker_key: "pinnacle",
          decimal_odds: 1.95,
          model_prob: 0.555,
          market_fair_prob: 0.5,
          fair_odds: 1.802,
          ev_pct: 16.5,
          recommended_stake_pct: 2.0,
          stake_pct: 0.0,
          breakers: [],
          raw_odds_json: sanityRailRaw,
        },
        {
          signal_id: 100,
          game_id: "g-xss",
          market: "total",
          selection: "over",
          line: 220.5,
          verdict: "DESCARTAR",
          bookmaker_key: "pinnacle",
          decimal_odds: 1.91,
          breakers: ["ev_below_min"],
          raw_odds_json: JSON.stringify({
            sanity_guard: {
              blend_space: XSS,
              per_game_cap_status: XSS,
              dedup_collapsed_count: -1,
            },
          }),
        },
        {
          signal_id: 101,
          game_id: "g-legacy",
          market: "total",
          selection: "under",
          line: 215.5,
          verdict: "DESCARTAR",
          bookmaker_key: "pinnacle",
          decimal_odds: 1.91,
          breakers: ["ev_below_min"],
          raw_odds_json: "{corrupt-legacy",
        },
      ],
    });
    assert.equal(cardHtml.includes("Calibracion con mercado"), true);
    assert.equal(cardHtml.includes("72.00% -> calibrada 55.50%"), true);
    assert.equal(cardHtml.includes("Riel EV activo"), true);
    assert.equal(cardHtml.includes("4 duplicadas colapsadas"), true);
    assert.equal(cardHtml.includes("<script>"), false);
    assert.equal(cardHtml.includes("raw_odds_json no es JSON valido"), true);

    assert.equal(
      extractTechnicalDetails({ raw_odds_json: JSON.stringify({ other: 1 }) }).sanityGuard,
      null
    );
  });

  it("Spec 15 T07/E14: renders high-prob quota notice, badge, vig details, zero-result funnel, and XSS safety", () => {
    assert.equal(renderHighProbQuotaNotice(null).includes("Consultando presupuesto"), true);
    const mockNotice = renderHighProbQuotaNotice({
      mock_mode: true,
      odds_api_used: 0,
      odds_api_limit: 15,
      odds_api_remaining: 15,
      daily_quota_reserve: 2,
      min_blended_prob: 0.67,
      min_ev_pct_applied: 2.0,
      max_alt_overround: 1.08,
      alternate_regions: "eu",
      estimated_credits_per_uncached_event: 2,
      target_cached: true,
      can_fetch_live: true,
      warnings: [],
    });
    assert.equal(mockNotice.includes("MOCK_MODE activo"), true);
    assert.equal(mockNotice.includes("67%"), true);

    const blockedNotice = renderHighProbQuotaNotice(
      {
        mock_mode: false,
        odds_api_used: 13,
        odds_api_limit: 15,
        odds_api_remaining: 2,
        daily_quota_reserve: 2,
        min_blended_prob: 0.67,
        min_ev_pct_applied: 2.0,
        max_alt_overround: 1.08,
        alternate_regions: "eu",
        estimated_credits_per_uncached_event: 2,
        target_cached: false,
        can_fetch_live: false,
        warnings: [`Reserva protegida ${XSS}`],
      },
      3
    );
    assert.equal(blockedNotice.includes("banner-error"), true);
    assert.equal(blockedNotice.includes("tope jornada: 3"), true);
    assert.equal(blockedNotice.includes("<script>"), false);
    assert.equal(blockedNotice.includes("&lt;script&gt;"), true);

    const cachedLiveNotice = renderHighProbQuotaNotice({
      mock_mode: false,
      odds_api_used: 3,
      odds_api_limit: 15,
      odds_api_remaining: 12,
      daily_quota_reserve: 2,
      target_cached: true,
      can_fetch_live: true,
    });
    assert.equal(cachedLiveNotice.includes("cache fresca"), true);

    const zeroHtml = renderSimpleSignalCards({
      mode: "high_prob_alternates",
      signals: [],
      warnings: [`sin datos ${XSS}`],
      quota_summary: {
        candidates_evaluated: 12,
        discarded_high_vig: 2,
        discarded_no_sharp_consensus: 1,
        discarded_low_prob: 5,
        discarded_low_ev: 4,
        qualifying_persisted: 0,
        events_served_from_cache: 1,
        events_fetched_live: 0,
        estimated_credits_used: 0,
        alternate_regions: "eu",
      },
    });
    assert.equal(zeroHtml.includes("Embudo Alta Probabilidad"), true);
    assert.equal(zeroHtml.includes("Descartadas por vig: 2"), true);
    assert.equal(zeroHtml.includes("Prob. insuficiente: 5"), true);
    assert.equal(zeroHtml.includes("EV insuficiente: 4"), true);
    assert.equal(zeroHtml.includes("<script>"), false);

    const hpCardHtml = renderSimpleSignalCards({
      mode: "high_prob_alternates",
      signals: [
        {
          signal_id: 201,
          game_id: "g-hp-1",
          market: "spread",
          selection: "home",
          line: 6.5,
          is_alternate: true,
          verdict: "APROBAR",
          bookmaker_key: "draftkings",
          decimal_odds: 1.5,
          model_prob: 0.69,
          market_fair_prob: 0.6728,
          fair_odds: 1.449,
          ev_pct: 3.5,
          recommended_stake_pct: 1.4,
          stake_pct: 1.4,
          breakers: [],
          raw_odds_json: JSON.stringify({
            high_prob_filter: {
              mode: "high_prob_alternates",
              min_blended_prob: 0.67,
              min_ev_pct_applied: 2.0,
              max_alt_overround: 1.08,
              reference_overround: 1.0334,
              reference_margin_pct: 3.34,
              kept_books_count: 2,
              discarded_high_vig_books_count: 1,
            },
          }),
        },
        {
          signal_id: 202,
          game_id: "g-hp-xss",
          market: "total",
          selection: "over",
          line: 210.5,
          is_alternate: true,
          verdict: "DESCARTAR",
          bookmaker_key: "draftkings",
          decimal_odds: 1.45,
          breakers: ["ev_below_min"],
          raw_odds_json: JSON.stringify({
            high_prob_filter: {
              mode: XSS,
              kept_books_count: -2,
              discarded_high_vig_books_count: -1,
            },
          }),
        },
      ],
    });
    assert.equal(hpCardHtml.includes("Alta Probabilidad (&gt;= 67%)"), true);
    assert.equal(hpCardHtml.includes("Prob. estimada"), true);
    assert.equal(hpCardHtml.includes("Calidad de margen (vig)"), true);
    assert.equal(hpCardHtml.includes("descartadas por vig 1"), true);
    assert.equal(hpCardHtml.includes("<script>"), false);
  });

  it("UX grouping & loading: groups multi-picks per game, sorts by verdict/EV/prob, and renders spinners/skeletons XSS-safe", () => {
    assert.deepEqual(groupSignalsByGame(null), []);
    assert.deepEqual(groupSignalsByGame([]), []);

    const groups = groupSignalsByGame([
      null,
      {
        signal_id: 30,
        game_id: "g-a",
        tipoff_utc: "2027-07-17T20:00:00.000000Z",
        verdict: "REVISION_MANUAL",
        ev_pct: 18.0,
        model_prob: 0.72,
      },
      {
        signal_id: 12,
        game_id: "g-a",
        tipoff_utc: "2027-07-17T20:00:00.000000Z",
        verdict: "APROBAR",
        ev_pct: 6.5,
        model_prob: 0.68,
      },
      {
        signal_id: 11,
        game_id: "g-a",
        tipoff_utc: "2027-07-17T20:00:00.000000Z",
        verdict: "APROBAR",
        ev_pct: 6.5,
        model_prob: 0.71,
      },
      {
        signal_id: 10,
        game_id: "g-a",
        tipoff_utc: "2027-07-17T20:00:00.000000Z",
        verdict: "APROBAR",
        ev_pct: 9.2,
        model_prob: 0.65,
      },
      {
        signal_id: 40,
        game_id: "g-b",
        tipoff_utc: "2027-07-17T18:00:00.000000Z",
        verdict: "REVISION_MANUAL",
        ev_pct: 4.0,
        model_prob: 0.59,
      },
    ]);
    assert.equal(groups.length, 2);
    assert.equal(groups[0].gameId, "g-a");
    assert.equal(groups[1].gameId, "g-b");
    assert.deepEqual(
      groups[0].picks.map((p) => p.signal_id),
      [10, 11, 12, 30]
    );
    assert.deepEqual(groups[0].counts, { APROBAR: 3, REVISION_MANUAL: 1, DESCARTAR: 0 });

    const groupedHtml = renderSimpleSignalCards(
      {
        mode: "standard",
        signals: [
          {
            signal_id: 101,
            game_id: "g-multi",
            tipoff_utc: "2027-07-17T20:00:00.000000Z",
            market: "total",
            selection: "over",
            line: 215.5,
            verdict: "REVISION_MANUAL",
            bookmaker_key: "fanduel",
            decimal_odds: 1.92,
            model_prob: 0.62,
            ev_pct: 16.5,
            stake_pct: 0.0,
            breakers: [],
          },
          {
            signal_id: 102,
            game_id: "g-multi",
            tipoff_utc: "2027-07-17T20:00:00.000000Z",
            market: "spread",
            selection: "home",
            line: -4.5,
            verdict: "APROBAR",
            bookmaker_key: "pinnacle",
            decimal_odds: 1.95,
            model_prob: 0.57,
            ev_pct: 7.4,
            recommended_stake_pct: 1.1,
            stake_pct: 1.1,
            breakers: [],
          },
        ],
      },
      {
        gamesById: {
          "g-multi": {
            home_team_id: "BOS",
            away_team_id: "LAL",
            home_team_name: "Celtics",
            away_team_name: "Lakers",
          },
        },
        readinessStatus: "EN_PRUEBAS",
        injuriesByTeamId: { BOS: { entries: [{ status: "out", player_name: "Star" }] } },
        injuriesMeta: { source: "espn_live", is_stale: false, degraded: false },
      }
    );
    assert.equal(groupedHtml.split("Celtics vs Lakers").length - 1, 1);
    assert.equal(groupedHtml.split("Reporte oficial de lesiones (ESPN)").length - 1, 1);
    assert.equal(groupedHtml.includes("2 jugadas"), true);
    assert.equal(groupedHtml.includes("pick-kpi-strip"), true);
    assert.equal(groupedHtml.includes("Cuota + Casa"), true);
    assert.equal(groupedHtml.includes("1.950 · pinnacle"), true);
    assert.equal(groupedHtml.includes("1.920 · fanduel"), true);
    assert.equal(groupedHtml.includes("details-trigger"), true);
    assert.equal(
      groupedHtml.indexOf("1.950 · pinnacle") < groupedHtml.indexOf("1.920 · fanduel"),
      true
    );
    assert.equal(groupedHtml.includes("metric-pos"), true);
    assert.equal(groupedHtml.includes("<input"), false);

    // Loading progress banner & skeletons
    assert.equal(renderLoadingProgressBanner(null, "ignored"), "");
    assert.equal(renderLoadingProgressBanner("   ", "ignored"), "");
    const barDefault = renderLoadingProgressBanner("analyze_slate", "");
    assert.equal(barDefault.includes("Procesando solicitud..."), true);
    assert.equal(barDefault.includes("progress-indeterminate"), true);
    const barXss = renderLoadingProgressBanner("analyze_slate", `Buscando ${XSS}`);
    assert.equal(barXss.includes("spinner-sm"), true);
    assert.equal(barXss.includes('aria-busy="true"'), true);
    assert.equal(barXss.includes("<script>"), false);
    assert.equal(barXss.includes("&lt;script&gt;"), true);

    assert.equal((renderAnalysisSkeletons(0).match(/class="skeleton-card"/g) ?? []).length, 1);
    assert.equal((renderAnalysisSkeletons(9).match(/class="skeleton-card"/g) ?? []).length, 4);
    assert.equal((renderAnalysisSkeletons(2).match(/class="skeleton-card"/g) ?? []).length, 2);

    const loadingCards = renderSimpleSignalCards(null, {
      isLoading: true,
      loadingMessage: `Calculando ${XSS}`,
      skeletonCount: 3,
    });
    assert.equal(loadingCards.includes("loading-status-bar"), true);
    assert.equal((loadingCards.match(/class="skeleton-card"/g) ?? []).length, 3);
    assert.equal(loadingCards.includes("<script>"), false);

    const skeletonsOnly = renderSimpleSignalCards(null, {
      isLoading: true,
      showProgressBar: false,
      skeletonCount: 2,
    });
    assert.equal(skeletonsOnly.includes("loading-status-bar"), false);
    assert.equal((skeletonsOnly.match(/class="skeleton-card"/g) ?? []).length, 2);
  });

  it("Spec 16 T05 — early tipoff warning (> 4.0h), new quality gate labels, sharp floor funnel, and legacy compat (E15-E16)", () => {
    // E15: deterministic hours computation (no Date.now)
    assert.equal(computeHoursToTipoff("2027-01-01T12:00:00Z", "2027-01-01T16:00:00Z"), 4.0);
    const slightlyOver = computeHoursToTipoff("2027-01-01T12:00:00Z", "2027-01-01T16:00:36Z");
    assert.equal(slightlyOver !== null && slightlyOver > 4.0, true);
    assert.equal(computeHoursToTipoff("2027-01-01T16:00:00Z", "2027-01-01T12:00:00Z"), null);
    assert.equal(computeHoursToTipoff("not-a-date", "2027-01-01T16:00:00Z"), null);
    assert.equal(computeHoursToTipoff("2027-01-01T12:00:00Z", ""), null);
    assert.equal(computeHoursToTipoff(null, "2027-01-01T16:00:00Z"), null);

    // Boundary 4.0h -> NO pill
    const exactFourHtml = renderSimpleSignalCards({
      as_of_utc: "2027-01-01T12:00:00Z",
      signals: [
        {
          signal_id: 301,
          game_id: "g-exact-4h",
          tipoff_utc: "2027-01-01T16:00:00Z",
          market: "spread",
          selection: "home",
          line: -4.5,
          verdict: "APROBAR",
          bookmaker_key: "pinnacle",
          decimal_odds: 1.95,
          model_prob: 0.56,
          ev_pct: 5.0,
          recommended_stake_pct: 1.0,
          stake_pct: 1.0,
          breakers: [],
        },
      ],
    });
    assert.equal(exactFourHtml.includes("early-tipoff-pill"), false);

    // Boundary 4.01h via fallback signal.as_of_utc -> pill rendered
    const overFourHtml = renderSimpleSignalCards({
      signals: [
        {
          signal_id: 302,
          game_id: "g-over-4h",
          as_of_utc: "2027-01-01T12:00:00Z",
          tipoff_utc: "2027-01-01T16:00:36Z",
          market: "spread",
          selection: "home",
          line: -4.5,
          verdict: "APROBAR",
          bookmaker_key: "pinnacle",
          decimal_odds: 1.95,
          model_prob: 0.56,
          ev_pct: 5.0,
          recommended_stake_pct: 1.0,
          stake_pct: 1.0,
          breakers: [],
        },
      ],
    });
    assert.equal(overFourHtml.includes("early-tipoff-pill"), true);
    assert.equal(overFourHtml.includes("Faltan 4.0h para el salto inicial"), true);

    // New Spec 16 reason messages & precedence
    const spreadCapSig = {
      verdict: "DESCARTAR",
      breakers: [],
      raw_odds_json: JSON.stringify({
        sanity_guard: {
          per_game_cap_status: "spread_cap_exceeded",
          max_abs_spread: 18.0,
          spread_cap_triggered: true,
          market_gate_mode: "active",
          market_gate_triggered: false,
          max_picks_per_game: 1,
        },
      }),
    };
    assert.equal(
      summarizeSignalReason(spreadCapSig).includes("tope maximo permitido"),
      true
    );

    const blockedGateSig = {
      verdict: "DESCARTAR",
      breakers: [],
      raw_odds_json: JSON.stringify({
        sanity_guard: {
          per_game_cap_status: "not_applicable",
          market_gate_mode: "blocked",
          market_gate_triggered: true,
          max_picks_per_game: 1,
        },
      }),
    };
    assert.equal(summarizeSignalReason(blockedGateSig).includes("bloqueado"), true);

    const gamePickLimitSig = {
      verdict: "DESCARTAR",
      breakers: [],
      raw_odds_json: JSON.stringify({
        sanity_guard: {
          per_game_cap_status: "game_pick_limit_reached",
          market_gate_mode: "active",
          max_picks_per_game: 1,
        },
      }),
    };
    assert.equal(
      summarizeSignalReason(gamePickLimitSig).includes("limite maximo de jugadas"),
      true
    );

    const reviewOnlySig = {
      verdict: "REVISION_MANUAL",
      breakers: [],
      raw_odds_json: JSON.stringify({
        sanity_guard: {
          per_game_cap_status: "within_cap",
          market_gate_mode: "review_only",
          market_gate_triggered: true,
          max_picks_per_game: 1,
        },
      }),
    };
    assert.equal(
      summarizeSignalReason(reviewOnlySig).includes("modo revision"),
      true
    );

    // E16: Spec 16 fields in high-prob card + funnel + XSS safety + legacy compat
    const s16HpHtml = renderSimpleSignalCards({
      mode: "high_prob_alternates",
      as_of_utc: "2027-01-01T10:00:00Z",
      quota_summary: {
        candidates_evaluated: 10,
        discarded_high_vig: 1,
        discarded_no_sharp_consensus: 1,
        discarded_low_market_prob: 3,
        discarded_low_prob: 2,
        discarded_low_ev: 2,
        qualifying_persisted: 1,
        events_served_from_cache: 1,
        events_fetched_live: 0,
        estimated_credits_used: 0,
        alternate_regions: "eu",
      },
      signals: [
        {
          signal_id: 303,
          game_id: "g-s16-hp",
          tipoff_utc: "2027-01-01T18:30:00Z",
          market: "spread",
          selection: "home",
          line: 8.5,
          is_alternate: true,
          verdict: "REVISION_MANUAL",
          bookmaker_key: "draftkings",
          decimal_odds: 1.48,
          model_prob: 0.7,
          market_fair_prob: 0.65,
          fair_odds: 1.428,
          ev_pct: 3.6,
          recommended_stake_pct: 1.0,
          stake_pct: 0.0,
          breakers: [],
          raw_odds_json: JSON.stringify({
            sanity_guard: {
              blend_space: "linear",
              blend_weight: 0.25,
              p_model_raw: 0.72,
              p_market_fair: 0.65,
              p_effective: 0.7,
              ev_pct_raw: 6.5,
              ev_pct_effective: 3.6,
              ev_sanity_rail_triggered: false,
              max_sane_ev_pct: 15.0,
              per_game_cap_status: "spread_cap_exceeded",
              max_game_exposure_pct: 1.5,
              game_exposure_before_pct: 0.0,
              dedup_collapsed_count: 1,
              max_abs_spread: 18.0,
              spread_cap_triggered: true,
              market_gate_mode: XSS,
              market_gate_triggered: true,
              max_picks_per_game: 1,
            },
            high_prob_filter: {
              mode: "high_prob_alternates",
              min_blended_prob: 0.67,
              min_market_fair_prob: 0.63,
              min_ev_pct_applied: 3.0,
              max_alt_overround: 1.08,
              reference_overround: 1.04,
              reference_margin_pct: 4.0,
              kept_books_count: 2,
              discarded_high_vig_books_count: 0,
            },
          }),
        },
      ],
    });
    assert.equal(s16HpHtml.includes("Faltan 8.5h para el salto inicial"), true);
    assert.equal(s16HpHtml.includes("Piso sharp insuficiente: 3"), true);
    assert.equal(s16HpHtml.includes("Sharp &gt;= 63%"), true);
    assert.equal(s16HpHtml.includes("Spread sobre el tope maximo"), true);
    assert.equal(s16HpHtml.includes("Tope spread ±18.0"), true);
    assert.equal(s16HpHtml.includes("Max 1 pick/partido"), true);
    assert.equal(s16HpHtml.includes("<script>"), false);

    // Legacy Spec 14/15 snapshot omits new optional fields cleanly
    const legacyParsed = extractTechnicalDetails({
      raw_odds_json: JSON.stringify({
        sanity_guard: {
          blend_space: "linear",
          per_game_cap_status: "within_cap",
        },
        high_prob_filter: {
          mode: "high_prob_alternates",
          min_blended_prob: 0.67,
        },
      }),
    });
    assert.equal(legacyParsed.sanityGuard?.maxAbsSpread, null);
    assert.equal(legacyParsed.sanityGuard?.spreadCapTriggered, false);
    assert.equal(legacyParsed.sanityGuard?.marketGateMode, null);
    assert.equal(legacyParsed.sanityGuard?.maxPicksPerGame, null);
    assert.equal(legacyParsed.highProbFilter?.minMarketFairProb, null);
    assert.equal(s16HpHtml.includes("NaN"), false);
  });
});
