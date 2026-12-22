/**
 * Pure deterministic formatters for probabilities, odds, lines, metrics, and JSON.
 */

const BREAKER_LABELS = Object.freeze({
  ev_below_min: "EV bajo minimo",
  sigma_above_max: "Sigma sobre maximo",
  missing_critical_data: "Datos criticos incompletos",
  drawdown_limit: "Limite de drawdown",
  daily_exposure_exhausted: "Tope diario 6% agotado",
});

const OUTCOME_LABELS = Object.freeze({
  win: "Ganada",
  half_win: "Media ganada",
  push: "Push (nula)",
  half_loss: "Media perdida",
  loss: "Perdida",
});

const LEAGUE_LABELS = Object.freeze({
  nba: "NBA",
  euroleague: "Euroliga",
  ncaab: "NCAAB",
});

function isFiniteNumber(value) {
  return typeof value === "number" && Number.isFinite(value);
}

/** @param {unknown} leagueId */
export function formatLeagueLabel(leagueId) {
  if (typeof leagueId === "string" && Object.hasOwn(LEAGUE_LABELS, leagueId)) {
    return LEAGUE_LABELS[leagueId];
  }
  return typeof leagueId === "string" ? leagueId : "—";
}

/** @param {unknown} value */
export function formatNumber(value, decimals = 2) {
  if (!isFiniteNumber(value)) {
    return "—";
  }
  return value.toFixed(decimals);
}

/** @param {unknown} fraction Probability/fraction in [0, 1] rendered as %. */
export function formatPercent(fraction, decimals = 2) {
  if (!isFiniteNumber(fraction)) {
    return "—";
  }
  return `${(fraction * 100).toFixed(decimals)}%`;
}

/** @param {unknown} pct Percentage value already multiplied by 100. */
export function formatSignedPercent(pct, decimals = 2) {
  if (!isFiniteNumber(pct)) {
    return "—";
  }
  const normalized = pct === 0 ? 0 : pct;
  const sign = normalized > 0 ? "+" : "";
  return `${sign}${normalized.toFixed(decimals)}%`;
}

/** @param {unknown} pct Percentage value without forced plus sign. */
export function formatRawPercent(pct, decimals = 2) {
  if (!isFiniteNumber(pct)) {
    return "—";
  }
  return `${(pct === 0 ? 0 : pct).toFixed(decimals)}%`;
}

/** @param {unknown} odds */
export function formatOdds(odds) {
  if (!isFiniteNumber(odds)) {
    return "—";
  }
  return odds.toFixed(3);
}

/**
 * Format basketball half/integer/quarter lines cleanly.
 * @param {unknown} line
 * @param {unknown} market
 */
export function formatLine(line, market) {
  if (!isFiniteNumber(line)) {
    return "—";
  }
  const clean = line === 0 ? 0 : line;
  const absScaled = Math.round(Math.abs(clean) * 100);
  const decimals = absScaled % 25 === 0 && absScaled % 50 !== 0 ? 2 : 1;
  const formatted = clean.toFixed(decimals);
  if (market === "spread" && clean > 0) {
    return `+${formatted}`;
  }
  return formatted;
}

/** @param {unknown} raw */
export function formatUtcTimestamp(raw) {
  if (typeof raw !== "string" || raw.length === 0) {
    return "—";
  }
  return raw.replace("T", " ").replace(/\.000000Z$/, "Z");
}

/** @param {unknown} code */
export function formatBreaker(code) {
  if (typeof code === "string" && Object.hasOwn(BREAKER_LABELS, code)) {
    return BREAKER_LABELS[code];
  }
  return typeof code === "string" ? code : "—";
}

/** @param {unknown} outcome */
export function formatOutcomeLabel(outcome) {
  if (typeof outcome === "string" && Object.hasOwn(OUTCOME_LABELS, outcome)) {
    return OUTCOME_LABELS[outcome];
  }
  return outcome === null || outcome === undefined ? "Pendiente" : String(outcome);
}

/**
 * Safely pretty-print JSON strings for read-only snapshot inspection.
 * @param {unknown} rawJson
 * @returns {string}
 */
export function safePrettyJson(rawJson) {
  if (rawJson === null || rawJson === undefined || rawJson === "") {
    return "—";
  }
  if (typeof rawJson === "string") {
    try {
      return JSON.stringify(JSON.parse(rawJson), null, 2);
    } catch {
      return rawJson;
    }
  }
  try {
    return JSON.stringify(rawJson, null, 2);
  } catch {
    return String(rawJson);
  }
}
