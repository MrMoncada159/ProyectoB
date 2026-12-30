/**
 * Pure security and anti-deception guards for the Basketball Value Engine UI.
 * Zero DOM dependencies and zero network access.
 */

export const ALLOWED_IMAGE_MIMES = Object.freeze([
  "image/png",
  "image/jpeg",
  "image/webp",
]);

export const MAX_IMAGE_BYTES = 4_194_304;

export const PRACTICE_CURRENCIES = Object.freeze(["$", "€", "u"]);
export const MAX_PRACTICE_BANKROLL = 1_000_000_000;

const ALLOWED_IMAGE_SET = new Set(ALLOWED_IMAGE_MIMES);
const PRACTICE_CURRENCY_SET = new Set(PRACTICE_CURRENCIES);
const DECIMAL_BANKROLL_RE = /^-?\d+(?:\.\d+)?$/;
const HTML_ESCAPE_MAP = Object.freeze({
  "&": "&amp;",
  "<": "&lt;",
  ">": "&gt;",
  '"': "&quot;",
  "'": "&#39;",
});
const ISO_UTC_RE = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d{1,6})?Z$/;
const CONTROL_CHAR_RE = /[\u0000-\u001F\u007F]/;

/**
 * Escape untrusted text for safe insertion into HTML text nodes and attributes.
 * @param {unknown} value
 * @returns {string}
 */
export function escapeHtml(value) {
  if (value === null || value === undefined) {
    return "";
  }
  return String(value).replace(/[&<>"']/g, (ch) => HTML_ESCAPE_MAP[ch]);
}

/**
 * Fail-safe verdict sanitizer: never emits APROBAR unless strictly "APROBAR".
 * @param {unknown} rawVerdict
 * @returns {{ verdict: "APROBAR" | "REVISION_MANUAL" | "DESCARTAR", untrusted: boolean }}
 */
export function sanitizeSafeVerdict(rawVerdict) {
  if (rawVerdict === "APROBAR") {
    return { verdict: "APROBAR", untrusted: false };
  }
  if (rawVerdict === "DESCARTAR") {
    return { verdict: "DESCARTAR", untrusted: false };
  }
  if (rawVerdict === "REVISION_MANUAL") {
    return { verdict: "REVISION_MANUAL", untrusted: false };
  }
  return { verdict: "REVISION_MANUAL", untrusted: true };
}

/**
 * Fail-closed Go-Live Gate evaluator requiring status literal AND all 4 booleans.
 * @param {Record<string, unknown> | null | undefined} gate
 * @returns {{ status: "EN_PRUEBAS" | "LISTA_PARA_OPERAR", inconsistent: boolean }}
 */
export function evaluateSafeReadiness(gate) {
  if (!gate || typeof gate !== "object") {
    return { status: "EN_PRUEBAS", inconsistent: true };
  }
  const allMet =
    gate.min_signals_met === true &&
    gate.positive_clv_met === true &&
    gate.beats_market_logloss_met === true &&
    gate.calibration_reviewed === true;
  if (gate.readiness_status === "LISTA_PARA_OPERAR") {
    if (allMet) {
      return { status: "LISTA_PARA_OPERAR", inconsistent: false };
    }
    return { status: "EN_PRUEBAS", inconsistent: true };
  }
  if (gate.readiness_status === "EN_PRUEBAS") {
    return { status: "EN_PRUEBAS", inconsistent: allMet };
  }
  return { status: "EN_PRUEBAS", inconsistent: true };
}

/**
 * Validate optional Gemini lineup image attachment before multipart upload.
 * @param {{ type?: string, size?: number } | null | undefined} file
 * @returns {{ ok: boolean, reason: string | null }}
 */
export function validateImageFile(file) {
  if (file === null || file === undefined) {
    return { ok: true, reason: null };
  }
  const mime = typeof file.type === "string" ? file.type : "";
  if (!ALLOWED_IMAGE_SET.has(mime)) {
    return {
      ok: false,
      reason: "Formato de imagen no permitido. Usa PNG, JPEG o WEBP.",
    };
  }
  const size = typeof file.size === "number" ? file.size : NaN;
  if (!Number.isFinite(size) || size < 1) {
    return {
      ok: false,
      reason: "La imagen adjunta esta vacia o tiene tamano invalido.",
    };
  }
  if (size > MAX_IMAGE_BYTES) {
    return {
      ok: false,
      reason: "La imagen supera el limite maximo permitido de 4 MiB.",
    };
  }
  return { ok: true, reason: null };
}

/**
 * Enforce relative same-origin API paths starting strictly with /api/v1/.
 * @param {unknown} path
 * @returns {string}
 */
export function assertRelativeApiPath(path) {
  if (typeof path !== "string" || !path.startsWith("/api/v1/")) {
    throw new Error("Solo se permiten rutas relativas bajo /api/v1/.");
  }
  if (
    path.includes("://") ||
    path.includes("..") ||
    path.includes("\\") ||
    /\s/.test(path) ||
    CONTROL_CHAR_RE.test(path)
  ) {
    throw new Error("Ruta de API insegura o mal formada.");
  }
  return path;
}

/**
 * Validate ISO-8601 UTC timestamp literal ending in Z.
 * @param {unknown} value
 * @returns {boolean}
 */
export function isValidIsoUtc(value) {
  if (typeof value !== "string" || !ISO_UTC_RE.test(value)) {
    return false;
  }
  const ms = Date.parse(value);
  return Number.isFinite(ms);
}

/**
 * Parse and strictly validate the optional local practice bankroll input.
 * @param {unknown} rawValue
 * @returns {{ valid: boolean, amount: number | null, error: string | null }}
 */
export function parsePracticeBankroll(rawValue) {
  if (rawValue === null || rawValue === undefined) {
    return { valid: true, amount: null, error: null };
  }
  if (typeof rawValue === "number") {
    if (!Number.isFinite(rawValue)) {
      return {
        valid: false,
        amount: null,
        error: "Ingresa un numero valido para la banca de practica.",
      };
    }
    if (rawValue <= 0) {
      return {
        valid: false,
        amount: null,
        error: "Ingresa una banca mayor a 0.",
      };
    }
    if (rawValue > MAX_PRACTICE_BANKROLL) {
      return {
        valid: false,
        amount: null,
        error: "El monto supera el limite permitido.",
      };
    }
    return { valid: true, amount: rawValue, error: null };
  }
  if (typeof rawValue !== "string") {
    return {
      valid: false,
      amount: null,
      error: "Ingresa un numero valido para la banca de practica.",
    };
  }
  const trimmed = rawValue.trim();
  if (trimmed === "") {
    return { valid: true, amount: null, error: null };
  }
  const normalized =
    trimmed.includes(",") && !trimmed.includes(".")
      ? trimmed.replace(",", ".")
      : trimmed;
  if (!DECIMAL_BANKROLL_RE.test(normalized)) {
    return {
      valid: false,
      amount: null,
      error: "Ingresa un numero valido para la banca de practica.",
    };
  }
  const num = Number(normalized);
  if (!Number.isFinite(num)) {
    return {
      valid: false,
      amount: null,
      error: "Ingresa un numero valido para la banca de practica.",
    };
  }
  if (num <= 0) {
    return {
      valid: false,
      amount: null,
      error: "Ingresa una banca mayor a 0.",
    };
  }
  if (num > MAX_PRACTICE_BANKROLL) {
    return {
      valid: false,
      amount: null,
      error: "El monto supera el limite permitido.",
    };
  }
  return { valid: true, amount: num, error: null };
}

/**
 * Normalize the local practice bankroll currency/unit symbol.
 * @param {unknown} rawCurrency
 * @returns {"$" | "€" | "u"}
 */
export function sanitizePracticeCurrency(rawCurrency) {
  if (typeof rawCurrency === "string" && PRACTICE_CURRENCY_SET.has(rawCurrency)) {
    return /** @type {"$" | "€" | "u"} */ (rawCurrency);
  }
  return "$";
}

/**
 * Normalize active UI view mode between "simple" and "advanced".
 * @param {unknown} rawMode
 * @returns {"simple" | "advanced"}
 */
export function sanitizeViewMode(rawMode) {
  return rawMode === "advanced" ? "advanced" : "simple";
}

export const ALTERNATE_REGION_OPTIONS = Object.freeze(["eu", "us", "eu,us"]);
const ALTERNATE_REGION_SET = new Set(ALTERNATE_REGION_OPTIONS);

/**
 * Normalize analysis mode between "standard" and "high_prob_alternates".
 * @param {unknown} rawMode
 * @returns {"standard" | "high_prob_alternates"}
 */
export function sanitizeAnalysisMode(rawMode) {
  return rawMode === "high_prob_alternates" ? "high_prob_alternates" : "standard";
}

/**
 * Normalize allowed alternate odds regions (defaults to "eu" per Spec 15 Q4).
 * @param {unknown} rawRegions
 * @returns {"eu" | "us" | "eu,us"}
 */
export function sanitizeAlternateRegions(rawRegions) {
  if (typeof rawRegions === "string") {
    const cleaned = rawRegions.trim().toLowerCase();
    if (ALTERNATE_REGION_SET.has(cleaned)) {
      return /** @type {"eu" | "us" | "eu,us"} */ (cleaned);
    }
  }
  return "eu";
}

/**
 * Clamp max alternate events per request strictly to [1, 3] (default 2).
 * @param {unknown} rawMax
 * @returns {1 | 2 | 3}
 */
export function sanitizeHighProbMaxEvents(rawMax) {
  const num = Number(rawMax);
  if (num === 1 || num === 2 || num === 3) {
    return /** @type {1 | 2 | 3} */ (num);
  }
  return 2;
}
