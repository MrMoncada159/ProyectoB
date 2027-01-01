/**
 * Pure beginner-friendly explainers, human bet translation, practice bankroll display,
 * compact global status banner, and glossary accordion for Spec 09 (progressive disclosure).
 * Zero DOM dependencies, zero network access, zero mutable input elements.
 */

import {
  formatBreaker,
  formatLeagueLabel,
  formatLine,
  formatNumber,
  formatOdds,
  formatPercent,
  formatRawPercent,
  formatSignedPercent,
  formatUtcTimestamp,
} from "./formatters.mjs";
import {
  escapeHtml,
  evaluateSafeReadiness,
  sanitizePracticeCurrency,
  sanitizeSafeVerdict,
} from "./guards.mjs";

const STALE_OR_BLOCK_RE = /(stale|hard cap|cap reached|cache|blocked|bloquead|expirad)/i;

const VERDICT_SUBTITLES = Object.freeze({
  APROBAR: "Pasa filtros matematicos y revision cualitativa",
  REVISION_MANUAL: "Requiere revisar noticias/contexto antes de decidir",
  DESCARTAR: "No cumple los criterios de valor o seguridad",
});

const GLOSSARY_ENTRIES = Object.freeze([
  {
    term: "EV% (Valor Esperado)",
    body: "Ventaja promedio que se espera ganar o perder por cada 100 unidades apostadas a largo plazo. Un EV% positivo indica que la cuota paga mas de lo que sugiere la probabilidad estimada.",
  },
  {
    term: "Criterio de Kelly (0.25x con topes)",
    body: "Formula que ajusta el tamano sugerido segun el tamano de la ventaja. El sistema usa Kelly fraccional conservador (0.25x), con tope duro de 2% por jugada y 6% acumulado por dia UTC.",
  },
  {
    term: "CLV (Closing Line Value)",
    body: "Comparacion entre la cuota que tomaste y la cuota justa justo antes del inicio del partido. Batir consistentemente la linea de cierre (CLV > 0%) es la senal mas confiable de ventaja real.",
  },
  {
    term: "Log-Loss (Perdida Logaritmica)",
    body: "Metrica que premia probabilidades bien calibradas y castiga predicciones seguras equivocadas. Un Log-Loss mas bajo significa mejores probabilidades que la referencia del mercado.",
  },
  {
    term: "Calibracion y ECE",
    body: "Mide si cuando el modelo dice 60% de probabilidad, realmente se acierta alrededor del 60% de las veces. El ECE resume el error promedio entre los 10 grupos (bins): mientras mas cerca de 0, mejor.",
  },
  {
    term: "Handicap / Spread (.5, .0, .25 / .75)",
    body: "Ventaja o desventaja ficticia de puntos aplicada a un equipo. Con .5 no hay empate posible; con .0 puede devolverse el monto (Push); con .25 o .75 la jugada se divide en dos medias apuestas.",
  },
  {
    term: "Over / Under (Total de puntos)",
    body: "Apuesta sobre si la suma de puntos entre ambos equipos superara (Over / Mas de) o quedara por debajo (Under / Menos de) de la linea indicada, con las mismas reglas para .5, .0 y .25/.75.",
  },
  {
    term: "Cuota justa (Fair Odds) y margen (Vig)",
    body: "La cuota justa es el pago minimo para empatar segun una probabilidad limpia (1 / probabilidad). Las casas incluyen un margen (vig) que reduce las cuotas reales frente a la cuota justa.",
  },
  {
    term: "Go-Live Gate y Paper Trading (EN_PRUEBAS vs LISTA_PARA_OPERAR)",
    body: "Periodo obligatorio de simulacion sin dinero real. Una liga solo pasa a LISTA_PARA_OPERAR cuando cumple simultaneamente >= 200 senales cerradas, CLV medio > 0%, mejor Log-Loss que el mercado y revision humana.",
  },
]);

function isFiniteNum(value) {
  return typeof value === "number" && Number.isFinite(value);
}

function normalizeZero(value) {
  return value === 0 ? 0 : value;
}

function formatMoneyAmount(amount, currency) {
  const clean = normalizeZero(amount).toFixed(2);
  if (currency === "u") {
    return `${clean} u (practica)`;
  }
  return `${currency}${clean} (practica)`;
}

function parseJsonSafe(raw) {
  if (raw === null || raw === undefined || raw === "") {
    return { ok: false, value: null, corrupt: false };
  }
  if (typeof raw === "object") {
    return { ok: true, value: raw, corrupt: false };
  }
  if (typeof raw !== "string") {
    return { ok: false, value: null, corrupt: true };
  }
  try {
    const parsed = JSON.parse(raw);
    if (parsed && typeof parsed === "object") {
      return { ok: true, value: parsed, corrupt: false };
    }
    return { ok: false, value: null, corrupt: true };
  } catch {
    return { ok: false, value: null, corrupt: true };
  }
}

function formatQuarterPart(value, market) {
  const clean = normalizeZero(value);
  const absScaled = Math.round(Math.abs(clean) * 100);
  const decimals = absScaled % 100 === 0 ? 1 : absScaled % 50 === 0 ? 1 : 2;
  const text = clean.toFixed(decimals);
  if (market === "spread" && clean > 0) {
    return `+${text}`;
  }
  return text;
}

/**
 * Compute purely visual practice bankroll stake amount.
 * Never returns positive effectivePct or amount unless verdict === "APROBAR".
 */
export function calculatePracticeStakeAmount({
  verdict,
  stakePct,
  bankroll = null,
  currency = "$",
  recommendedStakePct = null,
}) {
  const safe = sanitizeSafeVerdict(verdict);
  const sym = sanitizePracticeCurrency(currency);
  const rawStake = isFiniteNum(stakePct) && stakePct > 0 ? stakePct : 0;
  const validBankroll = isFiniteNum(bankroll) && bankroll > 0 ? bankroll : null;
  const recPct =
    isFiniteNum(recommendedStakePct) && recommendedStakePct > 0
      ? recommendedStakePct
      : null;

  if (safe.verdict === "DESCARTAR") {
    return {
      showAmount: false,
      effectivePct: 0,
      amount: null,
      label: "0.00% — No apostar",
      note: null,
    };
  }
  if (safe.verdict !== "APROBAR") {
    const note =
      recPct !== null
        ? `Calculo matematico previo: ${formatRawPercent(recPct, 2)}, bloqueado hasta revision`
        : null;
    return {
      showAmount: false,
      effectivePct: 0,
      amount: null,
      label:
        validBankroll !== null
          ? `0.00% efectivo (${formatMoneyAmount(0, sym)} — pendiente de revision)`
          : "0.00% efectivo (pendiente de revision)",
      note,
    };
  }
  if (rawStake <= 0) {
    return {
      showAmount: false,
      effectivePct: 0,
      amount: null,
      label: "0.00% de la banca",
      note: null,
    };
  }
  if (validBankroll !== null) {
    const amount = Number(((validBankroll * rawStake) / 100).toFixed(2));
    return {
      showAmount: true,
      effectivePct: rawStake,
      amount,
      label: `${formatRawPercent(rawStake, 2)} de la banca · ${formatMoneyAmount(amount, sym)}`,
      note: null,
    };
  }
  return {
    showAmount: false,
    effectivePct: rawStake,
    amount: null,
    label: `${formatRawPercent(rawStake, 2)} de la banca`,
    note: null,
  };
}

/**
 * Deterministically translate spread/total lines into plain Spanish aligned with Spec 01.
 */
export function translateBetHuman({
  market,
  selection,
  line,
  homeTeam = "",
  awayTeam = "",
  isAlternate = false,
}) {
  const alt = Boolean(isAlternate);
  if (!isFiniteNum(line)) {
    return {
      title: "Linea no disponible",
      explanation: "El snapshot no contiene una linea numerica valida.",
      isQuarterLine: false,
      isIntegerLine: false,
      isAlternate: alt,
    };
  }
  const cleanLine = normalizeZero(line);
  const absScaled = Math.round(Math.abs(cleanLine) * 100);
  const rem100 = absScaled % 100;
  const isQuarterLine = rem100 === 25 || rem100 === 75;
  const isIntegerLine = rem100 === 0;
  const formattedLine = formatLine(cleanLine, market);

  if (market === "spread") {
    const teamName =
      selection === "away"
        ? (typeof awayTeam === "string" && awayTeam.trim() ? awayTeam.trim() : "Equipo visitante")
        : (typeof homeTeam === "string" && homeTeam.trim() ? homeTeam.trim() : "Equipo local");
    const title = `${teamName} ${formattedLine}`;
    if (isQuarterLine) {
      const low = formatQuarterPart(cleanLine - 0.25, "spread");
      const high = formatQuarterPart(cleanLine + 0.25, "spread");
      return {
        title,
        explanation: `Linea partida en dos medias apuestas: ${low} y ${high} (la mitad puede devolverse o cobrarse).`,
        isQuarterLine: true,
        isIntegerLine: false,
        isAlternate: alt,
      };
    }
    if (cleanLine === 0) {
      return {
        title,
        explanation: `${teamName} 0.0 (gana si vence el partido; si empata en el marcador, se devuelve).`,
        isQuarterLine: false,
        isIntegerLine: true,
        isAlternate: alt,
      };
    }
    const absInt = Math.floor(Math.abs(cleanLine));
    if (isIntegerLine) {
      if (cleanLine < 0) {
        return {
          title,
          explanation: `${teamName} ${formattedLine} (gana por ${absInt + 1} o mas; si gana por exactamente ${absInt}, se devuelve).`,
          isQuarterLine: false,
          isIntegerLine: true,
          isAlternate: alt,
        };
      }
      return {
        title,
        explanation: `${teamName} ${formattedLine} (gana o pierde por menos de ${absInt}; si pierde por exactamente ${absInt}, se devuelve).`,
        isQuarterLine: false,
        isIntegerLine: true,
        isAlternate: alt,
      };
    }
    if (cleanLine < 0) {
      return {
        title,
        explanation: `${teamName} ${formattedLine} (debe ganar por ${absInt + 1} puntos o mas).`,
        isQuarterLine: false,
        isIntegerLine: false,
        isAlternate: alt,
      };
    }
    return {
      title,
      explanation: `${teamName} ${formattedLine} (gana o pierde por hasta ${absInt} puntos).`,
      isQuarterLine: false,
      isIntegerLine: false,
      isAlternate: alt,
    };
  }

  const isUnder = selection === "under";
  const prefix = isUnder ? "Menos de" : "Mas de";
  const tag = isUnder ? "Under" : "Over";
  const title = `${prefix} ${formattedLine} puntos (${tag})`;
  if (isQuarterLine) {
    const low = formatQuarterPart(cleanLine - 0.25, "total");
    const high = formatQuarterPart(cleanLine + 0.25, "total");
    return {
      title,
      explanation: `${prefix} ${formattedLine} puntos (partida en dos medias apuestas: ${low} y ${high}).`,
      isQuarterLine: true,
      isIntegerLine: false,
      isAlternate: alt,
    };
  }
  if (isIntegerLine) {
    const whole = Math.round(cleanLine);
    return {
      title,
      explanation: `${prefix} ${formattedLine} puntos (si suman exactamente ${whole}, se devuelve).`,
      isQuarterLine: false,
      isIntegerLine: true,
      isAlternate: alt,
    };
  }
  const floorVal = Math.floor(cleanLine);
  const explanation = isUnder
    ? `Menos de ${formattedLine} puntos entre ambos equipos (maximo ${floorVal} puntos).`
    : `Mas de ${formattedLine} puntos entre ambos equipos (minimo ${floorVal + 1} puntos).`;
  return {
    title,
    explanation,
    isQuarterLine: false,
    isIntegerLine: false,
    isAlternate: alt,
  };
}

/**
 * Compute non-negative decimal hours from an explicit asOfUtc reference to tipoffUtc.
 * Pure and deterministic: never reads the browser or system clock (Spec 16 §7).
 */
export function computeHoursToTipoff(asOfUtc, tipoffUtc) {
  if (
    typeof asOfUtc !== "string" ||
    !asOfUtc.trim() ||
    typeof tipoffUtc !== "string" ||
    !tipoffUtc.trim()
  ) {
    return null;
  }
  const asOfMs = Date.parse(asOfUtc.trim());
  const tipoffMs = Date.parse(tipoffUtc.trim());
  if (!Number.isFinite(asOfMs) || !Number.isFinite(tipoffMs)) {
    return null;
  }
  const diffMs = tipoffMs - asOfMs;
  if (diffMs < 0) {
    return null;
  }
  return diffMs / 3600000;
}

const PER_GAME_CAP_LABELS = Object.freeze({
  within_cap: "Dentro del tope",
  capped: "Recortado al tope",
  exhausted: "Tope por partido agotado",
  duplicate_side_blocked: "Lado duplicado bloqueado",
  spread_cap_exceeded: "Spread sobre el tope maximo",
  game_pick_limit_reached: "Limite de jugadas por partido alcanzado",
  not_applicable: "No aplica",
});

function parseSanityGuard(rawOddsValue) {
  if (!rawOddsValue || typeof rawOddsValue !== "object") {
    return null;
  }
  const sg = rawOddsValue.sanity_guard;
  if (!sg || typeof sg !== "object") {
    return null;
  }
  return {
    blendSpace: typeof sg.blend_space === "string" ? sg.blend_space : null,
    blendWeight: isFiniteNum(sg.blend_weight) ? sg.blend_weight : null,
    pModelRaw: isFiniteNum(sg.p_model_raw) ? sg.p_model_raw : null,
    pMarketFair: isFiniteNum(sg.p_market_fair) ? sg.p_market_fair : null,
    pEffective: isFiniteNum(sg.p_effective) ? sg.p_effective : null,
    evPctRaw: isFiniteNum(sg.ev_pct_raw) ? sg.ev_pct_raw : null,
    evPctEffective: isFiniteNum(sg.ev_pct_effective) ? sg.ev_pct_effective : null,
    evSanityRailTriggered: sg.ev_sanity_rail_triggered === true,
    maxSaneEvPct: isFiniteNum(sg.max_sane_ev_pct) ? sg.max_sane_ev_pct : null,
    perGameCapStatus:
      typeof sg.per_game_cap_status === "string" ? sg.per_game_cap_status : null,
    maxGameExposurePct: isFiniteNum(sg.max_game_exposure_pct)
      ? sg.max_game_exposure_pct
      : null,
    gameExposureBeforePct: isFiniteNum(sg.game_exposure_before_pct)
      ? sg.game_exposure_before_pct
      : null,
    dedupCollapsedCount:
      isFiniteNum(sg.dedup_collapsed_count) && sg.dedup_collapsed_count >= 0
        ? Math.trunc(sg.dedup_collapsed_count)
        : 0,
    maxAbsSpread: isFiniteNum(sg.max_abs_spread) ? sg.max_abs_spread : null,
    spreadCapTriggered: sg.spread_cap_triggered === true,
    marketGateMode: typeof sg.market_gate_mode === "string" ? sg.market_gate_mode : null,
    marketGateTriggered: sg.market_gate_triggered === true,
    maxPicksPerGame:
      isFiniteNum(sg.max_picks_per_game) && sg.max_picks_per_game >= 1
        ? Math.trunc(sg.max_picks_per_game)
        : null,
  };
}

/**
 * Return one deterministic plain-Spanish reason sentence ordered by priority (Spec 09 §5.2.4, Spec 14 §7, Spec 16 §7).
 */
export function summarizeSignalReason(signal) {
  if (!signal || typeof signal !== "object") {
    return "Evaluacion conservadora: revisa el detalle tecnico y las alertas antes de tomar decisiones.";
  }
  const breakers = Array.isArray(signal.breakers) ? signal.breakers : [];
  if (breakers.includes("missing_critical_data")) {
    return "Faltan datos historicos suficientes para evaluar este partido con seguridad.";
  }
  if (breakers.includes("drawdown_limit")) {
    return "Se activo el freno de seguridad por caida acumulada (drawdown).";
  }
  if (breakers.includes("sigma_above_max")) {
    return "La incertidumbre proyectada (varianza) supera el limite permitido para esta liga.";
  }
  const geminiParsed = parseJsonSafe(signal.gemini_json);
  const geminiPayload = geminiParsed.ok ? geminiParsed.value : null;
  const flag =
    geminiPayload && typeof geminiPayload.qualitative_flag === "string"
      ? geminiPayload.qualitative_flag.toLowerCase()
      : "";
  if (flag === "block") {
    return "La revision cualitativa (Gemini) detecto una senal de alerta que bloquea la jugada.";
  }
  const rawOddsParsed = parseJsonSafe(signal.raw_odds_json);
  const sanityGuard = rawOddsParsed.ok ? parseSanityGuard(rawOddsParsed.value) : null;
  if (
    sanityGuard?.perGameCapStatus === "spread_cap_exceeded" ||
    sanityGuard?.spreadCapTriggered === true
  ) {
    return "El handicap excede el tope maximo permitido para esta liga (se evitan lineas de paliza).";
  }
  if (
    sanityGuard?.marketGateTriggered === true &&
    sanityGuard?.marketGateMode === "blocked"
  ) {
    return "Este mercado esta bloqueado temporalmente para esta liga hasta validar ventaja frente al mercado.";
  }
  if (sanityGuard?.evSanityRailTriggered === true) {
    return "Discrepancia extrema frente al mercado sharp (EV% sobre el techo de cordura); posible informacion de plantel/bajas no reflejada en el modelo.";
  }
  if (sanityGuard?.perGameCapStatus === "duplicate_side_blocked") {
    return "Ya existe una jugada aprobada hoy para este mismo lado; se evita doble exposicion.";
  }
  if (sanityGuard?.perGameCapStatus === "exhausted") {
    return "Se alcanzo el tope maximo de exposicion por partido para este encuentro hoy.";
  }
  if (sanityGuard?.perGameCapStatus === "game_pick_limit_reached") {
    return "Ya se alcanzo el limite maximo de jugadas aprobadas por partido hoy.";
  }
  if (breakers.includes("daily_exposure_exhausted")) {
    return "Se alcanzo el tope maximo diario de exposicion (6%) para esta liga.";
  }
  if (
    sanityGuard?.marketGateTriggered === true &&
    sanityGuard?.marketGateMode === "review_only"
  ) {
    return "Mercado en modo revision hasta superar Log-Loss del mercado.";
  }
  if (flag === "caution") {
    return "La revision cualitativa (Gemini) pide cautela; revisa lesiones o contexto antes de decidir.";
  }
  const safe = sanitizeSafeVerdict(signal.verdict);
  const hasGemini = geminiPayload !== null;
  const mathPassed =
    breakers.length === 0 &&
    isFiniteNum(signal.recommended_stake_pct) &&
    signal.recommended_stake_pct > 0;
  if (safe.verdict === "REVISION_MANUAL" && !hasGemini && mathPassed) {
    return "Los numeros son favorables, pero falta completar la auditoria de noticias/lesiones.";
  }
  if (breakers.includes("ev_below_min")) {
    return "La cuota ofrecida no paga suficiente ventaja matematica (EV% bajo el minimo exigido).";
  }
  if (safe.verdict === "APROBAR") {
    return "Ventaja matematica positiva (EV% sobre el minimo) y sin alertas en la auditoria de contexto.";
  }
  return "Evaluacion conservadora: revisa el detalle tecnico y las alertas antes de tomar decisiones.";
}

function summarizeTeamFeatures(teamSnap) {
  if (!teamSnap || typeof teamSnap !== "object") {
    return null;
  }
  const shortWin =
    teamSnap.short && typeof teamSnap.short === "object" ? teamSnap.short : null;
  return {
    teamId: typeof teamSnap.team_id === "string" ? teamSnap.team_id : null,
    ortg: shortWin && isFiniteNum(shortWin.ortg) ? shortWin.ortg : null,
    drtg: shortWin && isFiniteNum(shortWin.drtg) ? shortWin.drtg : null,
    pace: shortWin && isFiniteNum(shortWin.pace) ? shortWin.pace : null,
    efgPct: shortWin && isFiniteNum(shortWin.efg_pct) ? shortWin.efg_pct : null,
    restHours: isFiniteNum(teamSnap.rest_hours) ? teamSnap.rest_hours : null,
    isBackToBack: teamSnap.is_back_to_back === true,
    isThreeInFour: teamSnap.is_three_in_four === true,
  };
}

function parseHighProbFilter(rawOddsValue) {
  if (!rawOddsValue || typeof rawOddsValue !== "object") {
    return null;
  }
  const hp = rawOddsValue.high_prob_filter;
  if (!hp || typeof hp !== "object") {
    return null;
  }
  return {
    mode: typeof hp.mode === "string" ? hp.mode : null,
    minBlendedProb: isFiniteNum(hp.min_blended_prob) ? hp.min_blended_prob : null,
    minMarketFairProb: isFiniteNum(hp.min_market_fair_prob)
      ? hp.min_market_fair_prob
      : null,
    minEvPctApplied: isFiniteNum(hp.min_ev_pct_applied) ? hp.min_ev_pct_applied : null,
    maxAltOverround: isFiniteNum(hp.max_alt_overround) ? hp.max_alt_overround : null,
    referenceOverround: isFiniteNum(hp.reference_overround) ? hp.reference_overround : null,
    referenceMarginPct: isFiniteNum(hp.reference_margin_pct) ? hp.reference_margin_pct : null,
    keptBooksCount:
      isFiniteNum(hp.kept_books_count) && hp.kept_books_count >= 0
        ? Math.trunc(hp.kept_books_count)
        : 0,
    discardedHighVigBooksCount:
      isFiniteNum(hp.discarded_high_vig_books_count) && hp.discarded_high_vig_books_count >= 0
        ? Math.trunc(hp.discarded_high_vig_books_count)
        : 0,
  };
}

/**
 * Defensively extract features_json, raw_odds_json, and gemini_json without throwing.
 */
export function extractTechnicalDetails(signal) {
  const warnings = [];
  if (!signal || typeof signal !== "object") {
    return {
      featuresSummary: null,
      geminiSummary: null,
      sanityGuard: null,
      highProbFilter: null,
      hasProjectionParams: false,
      warnings: ["Snapshot no disponible"],
    };
  }

  const featuresRes = parseJsonSafe(signal.features_json);
  if (featuresRes.corrupt) {
    warnings.push("features_json no es JSON valido");
  }
  let featuresSummary = null;
  if (featuresRes.ok && featuresRes.value) {
    const f = featuresRes.value;
    featuresSummary = {
      isNeutralSite: f.is_neutral_site === true,
      dataCutoffUtc: typeof f.data_cutoff_utc === "string" ? f.data_cutoff_utc : null,
      home: summarizeTeamFeatures(f.home),
      away: summarizeTeamFeatures(f.away),
    };
  }

  const rawOddsRes = parseJsonSafe(signal.raw_odds_json);
  if (rawOddsRes.corrupt) {
    warnings.push("raw_odds_json no es JSON valido");
  }
  const sanityGuard = rawOddsRes.ok ? parseSanityGuard(rawOddsRes.value) : null;
  const highProbFilter = rawOddsRes.ok ? parseHighProbFilter(rawOddsRes.value) : null;

  const geminiRes = parseJsonSafe(signal.gemini_json);
  if (geminiRes.corrupt) {
    warnings.push("gemini_json no es JSON valido");
  }
  let geminiSummary = null;
  if (geminiRes.ok && geminiRes.value) {
    const g = geminiRes.value;
    const report =
      g.report && typeof g.report === "object" ? g.report : g;
    geminiSummary = {
      qualitativeFlag:
        typeof report.qualitative_flag === "string" ? report.qualitative_flag : null,
      loadManagementRisk:
        typeof report.load_management_risk === "string" ? report.load_management_risk : null,
      summary: typeof report.summary === "string" ? report.summary : null,
      keyInjuries: Array.isArray(report.key_injuries)
        ? report.key_injuries.map((item) => String(item))
        : [],
      redFlags: Array.isArray(report.red_flags)
        ? report.red_flags.map((item) => String(item))
        : [],
      fromCache: g.from_cache === true,
      isStale: g.is_stale === true,
    };
  }

  return {
    featuresSummary,
    geminiSummary,
    sanityGuard,
    highProbFilter,
    hasProjectionParams: false,
    warnings,
  };
}

function renderCompactVerdictBadge(rawVerdict) {
  const safe = sanitizeSafeVerdict(rawVerdict);
  const cssClass =
    safe.verdict === "APROBAR"
      ? "badge-approve"
      : safe.verdict === "DESCARTAR"
        ? "badge-discard"
        : "badge-review";
  const untrustedTag = safe.untrusted
    ? ` <span class="badge badge-warn">Valor no confiable</span>`
    : "";
  return `<span class="badge ${cssClass}">${escapeHtml(safe.verdict)}</span>${untrustedTag}`;
}

/**
 * Compact persistent status banner for Modo Simple (Spec 09 §4.2, Q6).
 * Shows real/mock mode, Go-Live Gate readiness, and alerts ONLY when cap_reached or warnings exist.
 */
export function renderGlobalStatusBanner(systemStatus, leagueStatus, extraWarnings = []) {
  if (!systemStatus || typeof systemStatus !== "object") {
    return `<div class="banner banner-warn" role="status">Cargando estado operativo...</div>`;
  }
  const modeChip = systemStatus.mock_mode
    ? `<span class="badge badge-warn">MOCK_MODE ACTIVO</span>`
    : `<span class="badge badge-ok">MODO REAL</span>`;
  const modeText = systemStatus.mock_mode
    ? "Datos simulados locales (sin llamadas externas)."
    : "Conectado a APIs bajo Hard Cap diario UTC.";

  const hasGate = leagueStatus && typeof leagueStatus === "object" && leagueStatus.go_live_gate;
  let gateHtml = "";
  if (hasGate) {
    const safeGate = evaluateSafeReadiness(leagueStatus.go_live_gate);
    const gateClass =
      safeGate.status === "LISTA_PARA_OPERAR" ? "badge-approve" : "badge-review";
    const leagueName = formatLeagueLabel(leagueStatus.league_id);
    const simNote =
      safeGate.status === "LISTA_PARA_OPERAR"
        ? "Go-Live Gate cumplido"
        : "Simulacion / Paper Trading — no apostar dinero real";
    const inconsTag = safeGate.inconsistent
      ? ` <span class="badge badge-danger">Inconsistencia en Gate</span>`
      : "";
    gateHtml = `<span class="compact-sep">·</span><span class="compact-league">${escapeHtml(leagueName)}:</span> <span class="badge ${gateClass}">${escapeHtml(safeGate.status)}</span>${inconsTag} <span class="compact-note">${escapeHtml(simNote)}</span>`;
  }

  const providers = Array.isArray(systemStatus.providers) ? systemStatus.providers : [];
  const cappedProviders = providers
    .filter((p) => p && p.cap_reached === true)
    .map((p) => String(p.provider));
  const capBanner = cappedProviders.length
    ? `<div class="banner banner-error" role="alert"><strong>HARD CAP ALCANZADO:</strong> ${escapeHtml(cappedProviders.join(", "))} — nuevas llamadas externas bloqueadas hasta el proximo dia UTC.</div>`
    : "";

  const mergedWarnings = [
    ...(Array.isArray(systemStatus.warnings) ? systemStatus.warnings : []),
    ...(Array.isArray(extraWarnings) ? extraWarnings : []),
  ].filter((w) => typeof w === "string" && w.length > 0);
  const warningsBanner = mergedWarnings.length
    ? `<div class="banner banner-warn" role="alert"><strong>Alertas operativas:</strong><ul>${mergedWarnings
        .map((w) => `<li class="${STALE_OR_BLOCK_RE.test(w) ? "warn-strong" : ""}">${escapeHtml(w)}</li>`)
        .join("")}</ul></div>`
    : "";

  return [
    `<div class="compact-status ${systemStatus.mock_mode ? "compact-status-mock" : "compact-status-live"}" role="status">`,
    `${modeChip} <span class="compact-note">${escapeHtml(modeText)}</span>${gateHtml}`,
    `</div>`,
    capBanner,
    warningsBanner,
  ].join("");
}

const INJURY_STATUS_LABELS = Object.freeze({
  out: "OUT",
  doubtful: "DOUBTFUL",
  questionable: "QUESTIONABLE",
  day_to_day: "DAY-TO-DAY",
  probable: "PROBABLE",
  unknown: "UNKNOWN",
});

/**
 * Summarize matchup injuries from a LeagueInjuriesSnapshot for Modo Simple cards.
 */
export function summarizeMatchupInjuries({
  homeTeamId = "",
  awayTeamId = "",
  injuriesByTeamId = {},
  injuriesMeta = null,
}) {
  if (!injuriesMeta || typeof injuriesMeta !== "object") {
    return {
      available: false,
      badgeText: "",
      badgeTone: "muted",
      totalRelevant: 0,
      homeEntries: [],
      awayEntries: [],
    };
  }
  const source = typeof injuriesMeta.source === "string" ? injuriesMeta.source : "";
  if (source === "unsupported_league") {
    return {
      available: true,
      badgeText: "Lesiones automaticas no disponibles en esta liga",
      badgeTone: "muted",
      totalRelevant: 0,
      homeEntries: [],
      awayEntries: [],
    };
  }
  const isStaleOrDegraded =
    injuriesMeta.degraded === true ||
    injuriesMeta.is_stale === true ||
    source === "unavailable";
  const map =
    injuriesByTeamId && typeof injuriesByTeamId === "object" ? injuriesByTeamId : {};
  const homeEntries =
    homeTeamId && Object.hasOwn(map, homeTeamId) && Array.isArray(map[homeTeamId]?.entries)
      ? map[homeTeamId].entries
      : [];
  const awayEntries =
    awayTeamId && Object.hasOwn(map, awayTeamId) && Array.isArray(map[awayTeamId]?.entries)
      ? map[awayTeamId].entries
      : [];

  if (isStaleOrDegraded) {
    return {
      available: true,
      badgeText: "Lesiones desactualizadas / no disponibles",
      badgeTone: "warn",
      totalRelevant: 0,
      homeEntries,
      awayEntries,
    };
  }

  let outCount = 0;
  let doubtfulCount = 0;
  let questionableCount = 0;
  let dayToDayCount = 0;
  for (const entry of [...homeEntries, ...awayEntries]) {
    const st = typeof entry?.status === "string" ? entry.status : "";
    if (st === "out") outCount += 1;
    else if (st === "doubtful") doubtfulCount += 1;
    else if (st === "questionable") questionableCount += 1;
    else if (st === "day_to_day") dayToDayCount += 1;
  }
  const totalRelevant = outCount + doubtfulCount + questionableCount + dayToDayCount;
  if (totalRelevant === 0) {
    return {
      available: true,
      badgeText: "Sin bajas relevantes (ESPN)",
      badgeTone: "ok",
      totalRelevant: 0,
      homeEntries,
      awayEntries,
    };
  }
  const parts = [];
  if (outCount > 0) parts.push(`${outCount} OUT`);
  if (doubtfulCount > 0) parts.push(`${doubtfulCount} D`);
  if (questionableCount > 0) parts.push(`${questionableCount} Q`);
  if (dayToDayCount > 0) parts.push(`${dayToDayCount} DD`);
  return {
    available: true,
    badgeText: `Bajas ESPN: ${parts.join(" · ")}`,
    badgeTone: outCount > 0 ? "danger" : "warn",
    totalRelevant,
    homeEntries,
    awayEntries,
  };
}

function renderInjuryTeamList(label, entries) {
  if (!Array.isArray(entries) || entries.length === 0) {
    return `<div class="injury-team-col"><strong>${escapeHtml(label)}</strong><p class="muted">Sin bajas reportadas.</p></div>`;
  }
  const items = entries
    .map((entry) => {
      const st = typeof entry?.status === "string" ? entry.status : "unknown";
      const labelTxt = Object.hasOwn(INJURY_STATUS_LABELS, st)
        ? INJURY_STATUS_LABELS[st]
        : "UNKNOWN";
      const ofsTag = entry?.out_for_season === true ? " / OFS" : "";
      const detail = entry?.injury_detail ? ` — ${escapeHtml(entry.injury_detail)}` : "";
      const comment = entry?.short_comment
        ? `<div class="injury-comment">${escapeHtml(entry.short_comment)}</div>`
        : "";
      const updated = entry?.updated_at_utc
        ? ` <span class="muted">(${escapeHtml(formatUtcTimestamp(entry.updated_at_utc))})</span>`
        : "";
      return `<li><span class="chip">${escapeHtml(labelTxt + ofsTag)}</span> <strong>${escapeHtml(entry?.player_name ?? "Jugador")}</strong>${detail}${updated}${comment}</li>`;
    })
    .join("");
  return `<div class="injury-team-col"><strong>${escapeHtml(label)}</strong><ul class="injury-list">${items}</ul></div>`;
}

function renderTeamStatsRow(label, stats) {
  if (!stats) {
    return "";
  }
  const fatigue = [];
  if (stats.isBackToBack) {
    fatigue.push("Back-to-back");
  }
  if (stats.isThreeInFour) {
    fatigue.push("3 en 4 dias");
  }
  const restText = stats.restHours !== null ? `${formatNumber(stats.restHours, 1)} h` : "—";
  return [
    `<li><strong>${escapeHtml(label)}:</strong> `,
    `ORtg ${escapeHtml(formatNumber(stats.ortg, 1))} · `,
    `DRtg ${escapeHtml(formatNumber(stats.drtg, 1))} · `,
    `Pace ${escapeHtml(formatNumber(stats.pace, 1))} · `,
    `eFG% ${escapeHtml(formatPercent(stats.efgPct, 1))} · `,
    `Descanso ${escapeHtml(restText)}`,
    fatigue.length ? ` (${escapeHtml(fatigue.join(", "))})` : "",
    `</li>`,
  ].join("");
}

const VERDICT_RANK = Object.freeze({
  APROBAR: 0,
  REVISION_MANUAL: 1,
  DESCARTAR: 2,
});

function finiteOrNegInf(value) {
  return isFiniteNum(value) ? value : -Infinity;
}

function compareSignalsByPriority(a, b) {
  const rankA = VERDICT_RANK[sanitizeSafeVerdict(a?.verdict).verdict];
  const rankB = VERDICT_RANK[sanitizeSafeVerdict(b?.verdict).verdict];
  if (rankA !== rankB) {
    return rankA - rankB;
  }
  const evDiff = finiteOrNegInf(b?.ev_pct) - finiteOrNegInf(a?.ev_pct);
  if (evDiff !== 0) {
    return evDiff;
  }
  const probDiff = finiteOrNegInf(b?.model_prob) - finiteOrNegInf(a?.model_prob);
  if (probDiff !== 0) {
    return probDiff;
  }
  const idA = isFiniteNum(a?.signal_id) ? a.signal_id : Number.MAX_SAFE_INTEGER;
  const idB = isFiniteNum(b?.signal_id) ? b.signal_id : Number.MAX_SAFE_INTEGER;
  if (idA !== idB) {
    return idA - idB;
  }
  return String(a?.selection ?? "").localeCompare(String(b?.selection ?? ""));
}

/**
 * Group signals by game_id and sort picks deterministically:
 * APROBAR > REVISION_MANUAL > DESCARTAR, then EV% desc, then model_prob desc.
 */
export function groupSignalsByGame(signals) {
  if (!Array.isArray(signals) || signals.length === 0) {
    return [];
  }
  const buckets = new Map();
  for (const sig of signals) {
    if (!sig || typeof sig !== "object") {
      continue;
    }
    const rawGameId =
      typeof sig.game_id === "string" && sig.game_id.trim()
        ? sig.game_id.trim()
        : "unknown";
    if (!buckets.has(rawGameId)) {
      buckets.set(rawGameId, []);
    }
    buckets.get(rawGameId).push(sig);
  }
  const groups = [];
  for (const [gameId, items] of buckets.entries()) {
    const picks = [...items].sort(compareSignalsByPriority);
    const counts = { APROBAR: 0, REVISION_MANUAL: 0, DESCARTAR: 0 };
    let tipoffUtc = "";
    for (const pick of picks) {
      const safe = sanitizeSafeVerdict(pick.verdict);
      counts[safe.verdict] += 1;
      if (!tipoffUtc && typeof pick.tipoff_utc === "string" && pick.tipoff_utc) {
        tipoffUtc = pick.tipoff_utc;
      }
    }
    const lead = picks[0];
    groups.push({
      gameId,
      tipoffUtc,
      picks,
      counts,
      bestVerdictRank: VERDICT_RANK[sanitizeSafeVerdict(lead?.verdict).verdict],
      bestEvPct: finiteOrNegInf(lead?.ev_pct),
      bestModelProb: finiteOrNegInf(lead?.model_prob),
    });
  }
  groups.sort((a, b) => {
    if (a.bestVerdictRank !== b.bestVerdictRank) {
      return a.bestVerdictRank - b.bestVerdictRank;
    }
    if (a.bestEvPct !== b.bestEvPct) {
      return b.bestEvPct - a.bestEvPct;
    }
    if (a.bestModelProb !== b.bestModelProb) {
      return b.bestModelProb - a.bestModelProb;
    }
    if (a.tipoffUtc !== b.tipoffUtc) {
      return a.tipoffUtc.localeCompare(b.tipoffUtc);
    }
    return a.gameId.localeCompare(b.gameId);
  });
  return groups;
}

/**
 * Pure loading status bar with spinner, live Spanish message, and indeterminate progress bar.
 */
export function renderLoadingProgressBanner(loadingAction, loadingMessage = "") {
  const action = typeof loadingAction === "string" ? loadingAction.trim() : "";
  if (!action) {
    return "";
  }
  const text =
    typeof loadingMessage === "string" && loadingMessage.trim()
      ? loadingMessage.trim()
      : "Procesando solicitud...";
  return [
    `<div class="loading-status-bar" role="status" aria-live="polite" aria-busy="true">`,
    `<div class="loading-status-head"><span class="spinner spinner-sm" aria-hidden="true"></span><span>${escapeHtml(text)}</span></div>`,
    `<div class="progress-track" aria-hidden="true"><div class="progress-indeterminate"></div></div>`,
    `</div>`,
  ].join("");
}

/**
 * Pure shimmer skeleton cards matching the grouped game-card geometry while fetching results.
 */
export function renderAnalysisSkeletons(count = 2) {
  const numeric = isFiniteNum(count) ? Math.trunc(count) : 2;
  const clamped = Math.min(4, Math.max(1, numeric));
  const cards = [];
  for (let i = 0; i < clamped; i += 1) {
    cards.push(
      [
        `<div class="skeleton-card" aria-hidden="true">`,
        `<div class="skeleton-header">`,
        `<div class="skeleton-title-wrap">`,
        `<div class="skeleton-line skeleton-line-lg"></div>`,
        `<div class="skeleton-line skeleton-line-sm"></div>`,
        `</div>`,
        `<div class="skeleton-pill"></div>`,
        `</div>`,
        `<div class="skeleton-subcard">`,
        `<div class="skeleton-line skeleton-line-md"></div>`,
        `<div class="skeleton-kpi-row">`,
        `<div class="skeleton-block"></div>`,
        `<div class="skeleton-block"></div>`,
        `<div class="skeleton-block"></div>`,
        `</div>`,
        `<div class="skeleton-line skeleton-line-sm"></div>`,
        `</div>`,
        `</div>`,
      ].join("")
    );
  }
  return `<div class="skeleton-list" role="status" aria-busy="true"><span class="sr-only">Cargando resultados del analisis...</span>${cards.join("")}</div>`;
}

function renderPickSubCard(signal, sharedContext, options) {
  const { homeTeam, awayTeam } = sharedContext;
  const safe = sanitizeSafeVerdict(signal.verdict);
  const bet = translateBetHuman({
    market: signal.market,
    selection: signal.selection,
    line: signal.line,
    homeTeam,
    awayTeam,
    isAlternate: signal.is_alternate === true,
  });
  const stake = calculatePracticeStakeAmount({
    verdict: signal.verdict,
    stakePct: signal.stake_pct,
    bankroll: options?.bankroll ?? null,
    currency: options?.currency ?? "$",
    recommendedStakePct: signal.recommended_stake_pct,
  });
  const reason = summarizeSignalReason(signal);
  const details = extractTechnicalDetails(signal);
  const subtitle = VERDICT_SUBTITLES[safe.verdict];
  const cardTone =
    safe.verdict === "APROBAR"
      ? "simple-card-approve"
      : safe.verdict === "DESCARTAR"
        ? "simple-card-discard"
        : "simple-card-review";

  const altBadge = bet.isAlternate
    ? ` <span class="badge badge-discard">Linea alternativa</span>`
    : "";

  const evToneClass = !isFiniteNum(signal.ev_pct)
    ? "metric-neutral"
    : signal.ev_pct > 0
      ? "metric-pos"
      : signal.ev_pct < 0
        ? "metric-neg"
        : "metric-neutral";

  const breakersList =
    Array.isArray(signal.breakers) && signal.breakers.length > 0
      ? signal.breakers.map((b) => formatBreaker(b)).join(", ")
      : "Ninguno";

  const featuresBlock = details.featuresSummary
    ? [
        `<ul class="detail-list">`,
        renderTeamStatsRow(homeTeam || "Equipo local", details.featuresSummary.home),
        renderTeamStatsRow(awayTeam || "Equipo visitante", details.featuresSummary.away),
        `<li><strong>Cancha neutral:</strong> ${details.featuresSummary.isNeutralSite ? "Si" : "No"} · <strong>Corte datos:</strong> <code>${escapeHtml(formatUtcTimestamp(details.featuresSummary.dataCutoffUtc))}</code></li>`,
        `</ul>`,
      ].join("")
    : `<p class="muted">Resumen estadistico no disponible / no parseable en este snapshot.</p>`;

  const geminiBlock = details.geminiSummary
    ? [
        `<dl class="kv-grid">`,
        `<dt>Bandera cualitativa</dt><dd><code>${escapeHtml(details.geminiSummary.qualitativeFlag ?? "—")}</code></dd>`,
        `<dt>Riesgo de descanso</dt><dd><code>${escapeHtml(details.geminiSummary.loadManagementRisk ?? "—")}</code></dd>`,
        `<dt>Resumen</dt><dd>${escapeHtml(details.geminiSummary.summary ?? "—")}</dd>`,
        `<dt>Lesiones clave</dt><dd>${escapeHtml(details.geminiSummary.keyInjuries.length ? details.geminiSummary.keyInjuries.join(", ") : "Ninguna reportada")}</dd>`,
        `<dt>Banderas rojas</dt><dd>${escapeHtml(details.geminiSummary.redFlags.length ? details.geminiSummary.redFlags.join(", ") : "Ninguna")}</dd>`,
        `<dt>Origen cache</dt><dd>${details.geminiSummary.fromCache ? "Si" : "No"}${details.geminiSummary.isStale ? " (stale)" : ""}</dd>`,
        `</dl>`,
      ].join("")
    : `<p class="muted">Sin auditoria cualitativa registrada.</p>`;

  const movementRaw =
    signal.signal_id !== null &&
    signal.signal_id !== undefined &&
    options?.lineMovementsBySignalId &&
    typeof options.lineMovementsBySignalId === "object"
      ? options.lineMovementsBySignalId[String(signal.signal_id)] ?? null
      : null;
  const movementSummary = formatLineMovementSummary(movementRaw, signal.market);
  const movementRowHtml = movementSummary.available
    ? `<dt>Movimiento de linea (cierre)<span class="help-line">Cambio entre la linea tomada y el cierre antes del inicio.</span></dt><dd><span class="lm-badge ${escapeHtml(movementSummary.badgeClass)}">${escapeHtml(movementSummary.text)}</span>${movementSummary.clvText ? ` · ${escapeHtml(movementSummary.clvText)}` : ""}</dd>`
    : "";

  const hp = details.highProbFilter;
  const highProbFilterRowsHtml = hp
    ? [
        `<dt>Filtro Alta Probabilidad<span class="help-line">Doble puerta: probabilidad calibrada y EV minimo exigido.</span></dt>`,
        `<dd>Prob. &gt;= ${escapeHtml(formatPercent(hp.minBlendedProb, 0))}${hp.minMarketFairProb !== null ? ` · Sharp &gt;= ${escapeHtml(formatPercent(hp.minMarketFairProb, 0))}` : ""} · EV &gt;= ${escapeHtml(formatRawPercent(hp.minEvPctApplied, 1))} · Modo <code>${escapeHtml(hp.mode ?? "high_prob_alternates")}</code></dd>`,
        `<dt>Calidad de margen (vig)<span class="help-line">Descarta casas con margen abusivo antes de combinar probabilidades.</span></dt>`,
        `<dd>Vig ref. ${escapeHtml(formatRawPercent(hp.referenceMarginPct, 2))} (overround ${escapeHtml(formatNumber(hp.referenceOverround, 4))} / tope ${escapeHtml(formatNumber(hp.maxAltOverround, 2))}) · Casas validas ${escapeHtml(String(hp.keptBooksCount))} · descartadas por vig ${escapeHtml(String(hp.discardedHighVigBooksCount))}</dd>`,
      ].join("")
    : "";

  const sg = details.sanityGuard;
  const sanityGuardRowsHtml = sg
    ? [
        `<dt>Calibracion con mercado<span class="help-line">Probabilidad pura del modelo combinada con la referencia sin margen.</span></dt>`,
        `<dd>Prob. pura ${escapeHtml(formatPercent(sg.pModelRaw, 2))} -> calibrada ${escapeHtml(formatPercent(sg.pEffective, 2))} (peso ${escapeHtml(formatNumber(sg.blendWeight, 2))} · <code>${escapeHtml(sg.blendSpace ?? "linear")}</code>) · EV puro ${escapeHtml(formatSignedPercent(sg.evPctRaw, 2))} -> ${escapeHtml(formatSignedPercent(sg.evPctEffective, 2))}${sg.evSanityRailTriggered ? ` · <span class="badge badge-warn">Riel EV activo (&gt;${escapeHtml(formatRawPercent(sg.maxSaneEvPct, 1))})</span>` : ""}</dd>`,
        `<dt>Guardias por partido<span class="help-line">Deduplicacion de lineas y limite de exposicion por encuentro.</span></dt>`,
        `<dd>${escapeHtml(
          sg.perGameCapStatus && Object.hasOwn(PER_GAME_CAP_LABELS, sg.perGameCapStatus)
            ? PER_GAME_CAP_LABELS[sg.perGameCapStatus]
            : (sg.perGameCapStatus ?? "—")
        )} · Tope ${escapeHtml(formatRawPercent(sg.maxGameExposurePct, 2))} · ${escapeHtml(String(sg.dedupCollapsedCount))} duplicadas colapsadas${sg.maxAbsSpread !== null ? ` · Tope spread ±${escapeHtml(formatNumber(sg.maxAbsSpread, 1))}` : ""}${sg.maxPicksPerGame !== null ? ` · Max ${escapeHtml(String(sg.maxPicksPerGame))} pick/partido` : ""}${sg.marketGateMode && sg.marketGateMode !== "active" ? ` · Compuerta <code>${escapeHtml(sg.marketGateMode)}</code>` : ""}</dd>`,
      ].join("")
    : "";

  const sigIdAttr =
    signal.signal_id !== null && signal.signal_id !== undefined
      ? escapeHtml(signal.signal_id)
      : "";
  const mathPassed =
    (!Array.isArray(signal.breakers) || signal.breakers.length === 0) &&
    isFiniteNum(signal.recommended_stake_pct) &&
    signal.recommended_stake_pct > 0;
  const bookLabel =
    typeof signal.bookmaker_key === "string" && signal.bookmaker_key.trim()
      ? signal.bookmaker_key.trim()
      : "—";

  return [
    `<section class="pick-subcard simple-card ${cardTone}">`,
    `<div class="pick-subcard-head">`,
    `<div class="simple-bet-box">`,
    `<div class="simple-bet-title">${escapeHtml(bet.title)}${altBadge}</div>`,
    `<p class="simple-bet-expl">${escapeHtml(bet.explanation)}</p>`,
    `</div>`,
    `<div class="simple-verdict">${renderCompactVerdictBadge(signal.verdict)}<div class="simple-verdict-sub">${escapeHtml(subtitle)}</div></div>`,
    `</div>`,
    `<div class="pick-kpi-strip">`,
    `<div class="pick-kpi"><span class="pick-kpi-label">Prob. estimada</span><strong class="pick-kpi-value">${escapeHtml(formatPercent(signal.model_prob, 1))}</strong></div>`,
    `<div class="pick-kpi"><span class="pick-kpi-label">EV%</span><strong class="pick-kpi-value ${evToneClass}">${escapeHtml(formatSignedPercent(signal.ev_pct, 2))}</strong></div>`,
    `<div class="pick-kpi pick-kpi-odds"><span class="pick-kpi-label">Cuota + Casa</span><strong class="pick-kpi-value">${escapeHtml(formatOdds(signal.decimal_odds))} · ${escapeHtml(bookLabel)}</strong></div>`,
    `</div>`,
    `<div class="simple-stake-row">`,
    `<div><span class="simple-stake-label">Riesgo sugerido:</span> <strong>${escapeHtml(stake.label)}</strong>${stake.note ? `<div class="muted">${escapeHtml(stake.note)}</div>` : ""}</div>`,
    `</div>`,
    `<p class="simple-reason">${escapeHtml(reason)}</p>`,
    `<details class="signal-details">`,
    `<summary class="details-trigger">Mas informacion / ¿Por que?</summary>`,
    `<div class="details-body">`,
    `<dl class="kv-grid">`,
    `<dt>Prob. modelo vs mercado<span class="help-line">Estimacion del modelo frente al mercado sin margen.</span></dt><dd>${escapeHtml(formatPercent(signal.model_prob, 2))} vs ${escapeHtml(formatPercent(signal.market_fair_prob, 2))}</dd>`,
    `<dt>Cuota ofrecida vs justa<span class="help-line">Pago de la casa frente al minimo para empatar segun el modelo.</span></dt><dd>${escapeHtml(formatOdds(signal.decimal_odds))} vs ${escapeHtml(formatOdds(signal.fair_odds))}</dd>`,
    `<dt>EV%<span class="help-line">Ventaja esperada promedio por cada 100 unidades jugadas.</span></dt><dd>${escapeHtml(formatSignedPercent(signal.ev_pct, 2))}</dd>`,
    `<dt>Kelly rec. vs efectivo<span class="help-line">Porcentaje calculado (0.25x) frente al aplicado tras frenos.</span></dt><dd>${escapeHtml(formatRawPercent(signal.recommended_stake_pct, 2))} vs ${escapeHtml(formatRawPercent(signal.stake_pct, 2))}</dd>`,
    `<dt>Cortacircuitos<span class="help-line">Frenos de seguridad activos, casa y version del modelo.</span></dt><dd>${escapeHtml(breakersList)} · ${escapeHtml(bookLabel)} · <code>${escapeHtml(signal.model_version)}</code></dd>`,
    highProbFilterRowsHtml,
    sanityGuardRowsHtml,
    movementRowHtml,
    `</dl>`,
    `<h5>Contexto estadistico del snapshot</h5>`,
    featuresBlock,
    `<p class="muted">Proyeccion cruda (μ, σ): no incluida en el snapshot actual.</p>`,
    `<h5>Auditoria cualitativa (Gemini)</h5>`,
    geminiBlock,
    details.warnings.length
      ? `<div class="banner banner-warn">${escapeHtml(details.warnings.join(" · "))}</div>`
      : "",
    `<div class="quick-actions">`,
    sigIdAttr
      ? `<button type="button" class="btn-sm" data-action="inspect-signal" data-signal-id="${sigIdAttr}">Ver snapshot completo</button>`
      : "",
    `<button type="button" class="btn-sm btn-secondary" data-action="prefill-gemini" data-game-id="${escapeHtml(signal.game_id)}" data-tipoff="${escapeHtml(signal.tipoff_utc)}" data-signal-id="${sigIdAttr}" data-math-passed="${mathPassed ? "true" : "false"}">Auditar con Gemini</button>`,
    `</div>`,
    `</div></details>`,
    `</section>`,
  ].join("");
}

function renderGameGroupCard(group, options, isHighProbMode = false, analysisAsOfUtc = null) {
  const gamesById =
    options && options.gamesById && typeof options.gamesById === "object"
      ? options.gamesById
      : {};
  const gameInfo = Object.hasOwn(gamesById, group.gameId)
    ? gamesById[group.gameId]
    : null;
  const homeTeam =
    gameInfo && typeof gameInfo.home_team_name === "string"
      ? gameInfo.home_team_name
      : "";
  const awayTeam =
    gameInfo && typeof gameInfo.away_team_name === "string"
      ? gameInfo.away_team_name
      : "";
  const matchupHeader =
    homeTeam && awayTeam
      ? `${escapeHtml(homeTeam)} vs ${escapeHtml(awayTeam)}`
      : `Partido ${escapeHtml(group.gameId)}`;
  const tipoffMeta = group.tipoffUtc ? formatUtcTimestamp(group.tipoffUtc) : "—";

  const homeTeamId =
    gameInfo && typeof gameInfo.home_team_id === "string" ? gameInfo.home_team_id : "";
  const awayTeamId =
    gameInfo && typeof gameInfo.away_team_id === "string" ? gameInfo.away_team_id : "";
  const injurySummary = summarizeMatchupInjuries({
    homeTeamId,
    awayTeamId,
    injuriesByTeamId: options?.injuriesByTeamId ?? {},
    injuriesMeta: options?.injuriesMeta ?? null,
  });

  let highProbMinProb = null;
  let hasHighProbPick = false;
  for (const pick of group.picks) {
    const parsed = parseJsonSafe(pick.raw_odds_json);
    const hp = parsed.ok ? parseHighProbFilter(parsed.value) : null;
    if (hp) {
      hasHighProbPick = true;
      highProbMinProb = hp.minBlendedProb ?? 0.67;
      break;
    }
  }
  const highProbBadge =
    hasHighProbPick || isHighProbMode
      ? ` <span class="badge badge-high-prob">Alta Probabilidad (&gt;= ${escapeHtml(formatPercent(highProbMinProb ?? 0.67, 0))})</span>`
      : "";
  const simBadge =
    options?.readinessStatus === "LISTA_PARA_OPERAR"
      ? ""
      : ` <span class="badge badge-review">Simulado / EN_PRUEBAS</span>`;
  const pickCountLabel = `${group.picks.length} ${group.picks.length === 1 ? "jugada" : "jugadas"}`;

  const groupTone =
    group.counts.APROBAR > 0
      ? "game-group-approve"
      : group.counts.REVISION_MANUAL > 0
        ? "game-group-review"
        : "game-group-discard";

  const summaryPills = [];
  if (group.counts.APROBAR > 0) {
    summaryPills.push(`<span class="badge badge-approve">${group.counts.APROBAR} APROBAR</span>`);
  }
  if (group.counts.REVISION_MANUAL > 0) {
    summaryPills.push(
      `<span class="badge badge-review">${group.counts.REVISION_MANUAL} REVISION_MANUAL</span>`
    );
  }
  if (group.counts.DESCARTAR > 0) {
    summaryPills.push(`<span class="badge badge-discard">${group.counts.DESCARTAR} DESCARTAR</span>`);
  }

  const refAsOf =
    typeof analysisAsOfUtc === "string" && analysisAsOfUtc.trim()
      ? analysisAsOfUtc.trim()
      : (typeof group.picks[0]?.as_of_utc === "string" ? group.picks[0].as_of_utc : null);
  const hoursToTipoff = computeHoursToTipoff(refAsOf, group.tipoffUtc);
  const earlyTipoffHtml =
    hoursToTipoff !== null && hoursToTipoff > 4.0
      ? `<div class="early-tipoff-row"><span class="early-tipoff-pill">${escapeHtml(`Faltan ${hoursToTipoff.toFixed(1)}h para el salto inicial — alineaciones y lesiones aun pueden cambiar`)}</span></div>`
      : "";

  const injuryBadgeHtml = injurySummary.available
    ? `<div class="injury-badge-row"><span class="injury-pill injury-pill-${escapeHtml(injurySummary.badgeTone)}">${escapeHtml(injurySummary.badgeText)}</span></div>`
    : "";
  const injuryDetailsHtml = injurySummary.available
    ? [
        `<details class="game-injuries-details">`,
        `<summary class="details-trigger details-trigger-subtle">Reporte oficial de lesiones (ESPN)</summary>`,
        `<div class="details-body"><div class="injury-team-grid">`,
        renderInjuryTeamList(homeTeam || "Equipo local", injurySummary.homeEntries),
        renderInjuryTeamList(awayTeam || "Equipo visitante", injurySummary.awayEntries),
        `</div></div></details>`,
      ].join("")
    : "";

  const sharedContext = { homeTeam, awayTeam };
  const subCardsHtml = group.picks
    .map((sig) => renderPickSubCard(sig, sharedContext, options))
    .join("");

  return [
    `<article class="game-group-card ${groupTone} anim-card-in" data-game-id="${escapeHtml(group.gameId)}">`,
    `<header class="game-group-header">`,
    `<div class="game-group-head-main">`,
    `<div class="simple-matchup">${matchupHeader}</div>`,
    `<div class="simple-meta"><code>${escapeHtml(group.gameId)}</code> · ${escapeHtml(tipoffMeta)} · <span class="chip">${escapeHtml(pickCountLabel)}</span>${highProbBadge}${simBadge}</div>`,
    injuryBadgeHtml,
    earlyTipoffHtml,
    `</div>`,
    `<div class="game-group-summary">${summaryPills.join(" ")}</div>`,
    `</header>`,
    `<div class="game-group-picks">${subCardsHtml}</div>`,
    injuryDetailsHtml,
    `</article>`,
  ].join("");
}

function collectSignals(analysis) {
  if (!analysis || typeof analysis !== "object") {
    return [];
  }
  if (Array.isArray(analysis.signals)) {
    return analysis.signals;
  }
  if (Array.isArray(analysis.game_results)) {
    return analysis.game_results.flatMap((gr) =>
      gr && Array.isArray(gr.signals) ? gr.signals : []
    );
  }
  return [];
}

/**
 * Format causal line movement (linea_tomada -> linea_cierre (±pts)) for UI badges.
 * Returns { available: false, ... } when no pre-tipoff closing snapshot exists.
 */
export function formatLineMovementSummary(movement, market = undefined) {
  if (
    !movement ||
    typeof movement !== "object" ||
    movement.direction === "unavailable" ||
    typeof movement.closing_line !== "number" ||
    !Number.isFinite(movement.closing_line) ||
    typeof movement.line_taken !== "number" ||
    !Number.isFinite(movement.line_taken)
  ) {
    return Object.freeze({
      available: false,
      direction: "unavailable",
      badgeClass: "lm-badge-flat",
      text: "Sin cuota de cierre",
      clvText: "",
    });
  }

  const effectiveMarket = market ?? movement.market;
  const takenLabel = formatLine(movement.line_taken, effectiveMarket);
  const closingLabel = formatLine(movement.closing_line, effectiveMarket);
  const delta =
    typeof movement.line_move_favorable_pts === "number" &&
    Number.isFinite(movement.line_move_favorable_pts)
      ? movement.line_move_favorable_pts
      : 0;
  const deltaSign = delta > 0 ? "+" : "";
  const deltaText = `${deltaSign}${formatNumber(delta, 2)} pts`;
  const direction =
    movement.direction === "favorable"
      ? "favorable"
      : movement.direction === "unfavorable"
        ? "unfavorable"
        : "flat";
  const badgeClass =
    direction === "favorable"
      ? "lm-badge-fav"
      : direction === "unfavorable"
        ? "lm-badge-unfav"
        : "lm-badge-flat";
  const clvText =
    typeof movement.clv_pct === "number" && Number.isFinite(movement.clv_pct)
      ? `CLV ${formatSignedPercent(movement.clv_pct, 2)}`
      : "";
  return Object.freeze({
    available: true,
    direction,
    badgeClass,
    text: `${takenLabel} -> ${closingLabel} (${deltaText})`,
    clvText,
  });
}

function renderHighProbFunnel(summary) {
  if (!summary || typeof summary !== "object") {
    return "";
  }
  const parts = [
    `Evaluadas: ${summary.candidates_evaluated ?? 0}`,
    `Descartadas por vig: ${summary.discarded_high_vig ?? 0}`,
    `Sin sharp/consenso: ${summary.discarded_no_sharp_consensus ?? 0}`,
    ...(isFiniteNum(summary.discarded_low_market_prob)
      ? [`Piso sharp insuficiente: ${Math.trunc(summary.discarded_low_market_prob)}`]
      : []),
    `Prob. insuficiente: ${summary.discarded_low_prob ?? 0}`,
    `EV insuficiente: ${summary.discarded_low_ev ?? 0}`,
    `Calificadas: ${summary.qualifying_persisted ?? 0}`,
  ];
  const callsLine = `Eventos en cache: ${summary.events_served_from_cache ?? 0} · En vivo: ${summary.events_fetched_live ?? 0} · Creditos est.: ${summary.estimated_credits_used ?? 0} · Region: ${summary.alternate_regions ?? "eu"}`;
  return [
    `<div class="funnel-box" role="status">`,
    `<strong>Embudo Alta Probabilidad (&gt;= 67%):</strong> ${escapeHtml(parts.join(" · "))}`,
    `<div class="muted">${escapeHtml(callsLine)}</div>`,
    `</div>`,
  ].join("");
}

/**
 * Render pre-flight Odds API quota notice before invoking High-Probability mode (Spec 15 §8).
 */
export function renderHighProbQuotaNotice(budget, maxEvents = 2) {
  if (!budget || typeof budget !== "object") {
    return `<div class="note-box">Consultando presupuesto diario de The Odds API antes de buscar lineas alternativas...</div>`;
  }
  const safeMax = Number(maxEvents) === 1 || Number(maxEvents) === 3 ? Number(maxEvents) : 2;
  const cachedNote =
    budget.mock_mode === true
      ? "MOCK_MODE activo: 0 llamadas externas / 0 creditos (fixtures locales)."
      : budget.target_cached === true
        ? "Partido seleccionado ya en cache fresca (0 llamadas / 0 creditos)."
        : `Coste estimado si consulta en vivo: ~${budget.estimated_credits_per_uncached_event ?? 2} creditos/evento (regiones: ${budget.alternate_regions ?? "eu"}, tope jornada: ${safeMax} evento(s)).`;
  const blockedClass = budget.can_fetch_live === false ? "banner banner-error" : "note-box";
  const warns = Array.isArray(budget.warnings)
    ? budget.warnings.filter((w) => typeof w === "string" && w.trim())
    : [];
  const warnHtml = warns.length
    ? `<ul>${warns.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul>`
    : "";
  return [
    `<div class="${blockedClass}">`,
    `<strong>Aviso de cuota Odds API:</strong> ${escapeHtml(budget.odds_api_used ?? 0)} / ${escapeHtml(budget.odds_api_limit ?? 0)} usadas hoy UTC · restantes: <strong>${escapeHtml(budget.odds_api_remaining ?? 0)}</strong> (reserva protegida: ${escapeHtml(budget.daily_quota_reserve ?? 2)}).`,
    `<div>${escapeHtml(cachedNote)}</div>`,
    `<div class="muted">Solo se muestran jugadas con prob. calibrada &gt;= ${escapeHtml(formatPercent(budget.min_blended_prob ?? 0.67, 0))} y EV &gt;= ${escapeHtml(formatRawPercent(budget.min_ev_pct_applied ?? 2.0, 1))} (vig &lt;= ${escapeHtml(formatNumber(budget.max_alt_overround ?? 1.08, 2))}). Es frecuente obtener 0 resultados en mercados ajustados.</div>`,
    warnHtml,
    `</div>`,
  ].join("");
}

/**
 * Render beginner-friendly Modo Simple cards grouped by game_id (one mother card per game)
 * with picks sorted APROBAR > REVISION_MANUAL > DESCARTAR, then EV% / probability desc.
 * Supports shimmer skeleton loading state when options.isLoading is true.
 */
export function renderSimpleSignalCards(analysis, options = {}) {
  if (options && options.isLoading === true) {
    const progress =
      options.showProgressBar === false
        ? ""
        : renderLoadingProgressBanner(
            "analyze",
            options.loadingMessage || "Consultando cuotas y calculando probabilidades..."
          );
    return `${progress}${renderAnalysisSkeletons(options.skeletonCount ?? 2)}`;
  }
  if (!analysis || typeof analysis !== "object") {
    return `<div class="empty-state"><p>Pulsa <strong>Analizar jornada completa</strong> o elige un partido para ver las jugadas traducidas a lenguaje sencillo.</p></div>`;
  }
  const signals = collectSignals(analysis);
  const warnings = Array.isArray(analysis.warnings) ? analysis.warnings : [];
  const warnHtml = warnings.length
    ? `<div class="banner banner-warn"><ul>${warnings.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul></div>`
    : "";
  const funnelHtml = renderHighProbFunnel(analysis.quota_summary);
  const isHighProbMode = analysis.mode === "high_prob_alternates";

  if (signals.length === 0) {
    const emptyMsg = isHighProbMode
      ? "Ninguna linea cumplio simultaneamente prob. calibrada >= 67% y EV >= minimo exigido. Es normal en mercados eficientes."
      : "No se encontraron lineas evaluables para este analisis. Revisa si hay partidos programados y cuotas disponibles.";
    return `${funnelHtml}${warnHtml}<div class="empty-state"><p>${escapeHtml(emptyMsg)}</p></div>`;
  }

  const approved = [];
  const review = [];
  const discarded = [];
  for (const sig of signals) {
    const safe = sanitizeSafeVerdict(sig?.verdict);
    if (safe.verdict === "APROBAR") {
      approved.push(sig);
    } else if (safe.verdict === "DESCARTAR") {
      discarded.push(sig);
    } else {
      review.push(sig);
    }
  }

  const primaryGroups = groupSignalsByGame([...approved, ...review]);
  const discardedGroups = groupSignalsByGame(discarded);

  const analysisAsOfUtc =
    typeof analysis.as_of_utc === "string" ? analysis.as_of_utc : null;
  const primaryCards = primaryGroups
    .map((group) => renderGameGroupCard(group, options, isHighProbMode, analysisAsOfUtc))
    .join("");
  const discardedCards = discardedGroups
    .map((group) => renderGameGroupCard(group, options, isHighProbMode, analysisAsOfUtc))
    .join("");

  const totalGames = groupSignalsByGame(signals).length;
  const summary = `<div class="summary-line">Resumen: <strong>${totalGames}</strong> ${totalGames === 1 ? "partido" : "partidos"} · <strong>${approved.length}</strong> APROBAR · <strong>${review.length}</strong> REVISION_MANUAL · <strong>${discarded.length}</strong> DESCARTAR</div>`;
  const primarySection = primaryCards
    ? `<div class="game-groups-list">${primaryCards}</div>`
    : `<p class="muted">Ninguna jugada paso a APROBAR ni quedo en REVISION_MANUAL en este analisis.</p>`;
  const discardedSection = discarded.length
    ? `<details class="discarded-group"><summary>Ver partidos descartados (${discarded.length})</summary><div class="game-groups-list">${discardedCards}</div></details>`
    : "";

  return `${summary}${funnelHtml}${warnHtml}${primarySection}${discardedSection}`;
}

/**
 * Native <details> plain-Spanish glossary for Panel Avanzado (Spec 09 §6.6).
 */
export function renderGlossaryAccordion() {
  const items = GLOSSARY_ENTRIES.map(
    (entry) =>
      `<details class="glossary-item"><summary>${escapeHtml(entry.term)}</summary><p>${escapeHtml(entry.body)}</p></details>`
  ).join("");
  return `<div class="glossary-list">${items}</div>`;
}

/**
 * Translate technical API errors into plain-Spanish guidance without altering data.
 */
export function formatFriendlyApiError(error) {
  const errorCode =
    error && typeof error === "object" && typeof error.errorCode === "string" && error.errorCode
      ? error.errorCode
      : "client_error";
  const message =
    error && typeof error === "object" && typeof error.message === "string"
      ? error.message
      : String(error ?? "Error desconocido.");

  if (
    errorCode === "not_found" &&
    /no unambiguous odds event matched game/i.test(message)
  ) {
    return Object.freeze({
      errorCode: "sin_cuotas_disponibles",
      message: "Las casas de apuestas aun no han abierto cuotas para este partido futuro.",
      hint: "Es normal cuando faltan varios dias para el partido. Prueba de nuevo mas cerca del inicio (12-24 h antes) o selecciona un partido de hoy.",
    });
  }
  if (errorCode === "daily_hard_cap_reached") {
    return Object.freeze({
      errorCode,
      message,
      hint: "Se alcanzo el tope diario de consultas de la API. Puedes seguir revisando datos cacheados o intentar manana (UTC).",
    });
  }
  if (
    errorCode === "adapter_validation_error" &&
    /(date|days)/i.test(message)
  ) {
    return Object.freeze({
      errorCode,
      message,
      hint: "Verifica que la fecha tenga formato YYYY-MM-DD (UTC) y que el rango sea de 1 a 7 dias.",
    });
  }
  return Object.freeze({ errorCode, message, hint: null });
}

/**
 * XSS-safe status banner for the Step 2 schedule refresh action (zero inputs).
 */
export function renderScheduleFeedback(feedback) {
  if (!feedback || typeof feedback !== "object" || typeof feedback.text !== "string" || !feedback.text.trim()) {
    return "";
  }
  const toneClass =
    feedback.tone === "warn"
      ? "schedule-feedback-warn"
      : feedback.tone === "ok"
        ? "schedule-feedback-ok"
        : "";
  const warnings = Array.isArray(feedback.warnings)
    ? feedback.warnings.filter((w) => typeof w === "string" && w.trim())
    : [];
  const warnList = warnings.length
    ? `<ul class="schedule-feedback-list">${warnings.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul>`
    : "";
  return `<div class="${toneClass}"><span>${escapeHtml(feedback.text)}</span>${warnList}</div>`;
}
