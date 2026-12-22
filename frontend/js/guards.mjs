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

const ALLOWED_IMAGE_SET = new Set(ALLOWED_IMAGE_MIMES);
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
