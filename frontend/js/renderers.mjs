/**
 * Pure HTML renderers for the 4 mandatory views of Basketball Value Engine.
 * Every dynamic value passes through escapeHtml (anti-XSS, INV-UI-04).
 */

import { renderCalibrationSvg } from "./calibration_svg.mjs";
import {
  formatBreaker,
  formatLeagueLabel,
  formatLine,
  formatNumber,
  formatOdds,
  formatOutcomeLabel,
  formatPercent,
  formatRawPercent,
  formatSignedPercent,
  formatUtcTimestamp,
  safePrettyJson,
} from "./formatters.mjs";
import {
  escapeHtml,
  evaluateSafeReadiness,
  sanitizeSafeVerdict,
} from "./guards.mjs";

const STALE_OR_BLOCK_RE = /(stale|hard cap|cap reached|cache|blocked|bloquead|expirad)/i;

function renderVerdictBadge(rawVerdict) {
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

function renderReadinessBadge(gate) {
  const safe = evaluateSafeReadiness(gate);
  const cssClass =
    safe.status === "LISTA_PARA_OPERAR" ? "badge-approve" : "badge-review";
  const inconsistencyTag = safe.inconsistent
    ? ` <span class="badge badge-danger">Inconsistencia en Gate</span>`
    : "";
  return `<span class="badge ${cssClass}">${escapeHtml(safe.status)}</span>${inconsistencyTag}`;
}

/**
 * Vista 1: Global status bar (MOCK_MODE banner, Hard Caps, stale/block warnings).
 */
export function renderSystemStatusBar(systemStatus, extraWarnings = []) {
  if (!systemStatus || typeof systemStatus !== "object") {
    return `<div class="banner banner-warn">Cargando estado operativo del sistema...</div>`;
  }
  const modeBanner = systemStatus.mock_mode
    ? `<div class="banner banner-mock" role="status"><strong>MOCK_MODE ACTIVO</strong> — Datos deterministas de fixtures (sin llamadas a APIs externas).</div>`
    : `<div class="banner banner-live" role="status"><strong>MODO REAL</strong> — APIs externas sujetas a Hard Cap diario UTC.</div>`;

  const providers = Array.isArray(systemStatus.providers) ? systemStatus.providers : [];
  const capCards = providers
    .map((p) => {
      const used = typeof p.used === "number" ? p.used : 0;
      const limit = typeof p.limit === "number" && p.limit > 0 ? p.limit : 1;
      const pct = Math.min(100, Math.round((used / limit) * 100));
      const capped = p.cap_reached === true;
      const capBadge = capped
        ? `<span class="badge badge-danger">HARD CAP ALCANZADO</span>`
        : `<span class="badge badge-ok">Disponible</span>`;
      return [
        `<article class="quota-card${capped ? " quota-capped" : ""}">`,
        `<div class="quota-head"><span class="quota-name">${escapeHtml(p.provider)}</span>${capBadge}</div>`,
        `<div class="quota-nums">${escapeHtml(used)} / ${escapeHtml(p.limit)} (restantes: ${escapeHtml(p.remaining)})</div>`,
        `<div class="progress-track" role="progressbar" aria-valuemin="0" aria-valuemax="${escapeHtml(p.limit)}" aria-valuenow="${escapeHtml(used)}">`,
        `<div class="progress-fill pct-${Math.round(pct / 10) * 10}"></div>`,
        `</div>`,
        `</article>`,
      ].join("");
    })
    .join("");

  const mergedWarnings = [
    ...(Array.isArray(systemStatus.warnings) ? systemStatus.warnings : []),
    ...(Array.isArray(extraWarnings) ? extraWarnings : []),
  ];
  const warningItems = mergedWarnings
    .filter((w) => typeof w === "string" && w.length > 0)
    .map((w) => {
      const isAlert = STALE_OR_BLOCK_RE.test(w);
      return `<li class="${isAlert ? "warn-strong" : ""}">${escapeHtml(w)}</li>`;
    })
    .join("");

  const warningsBlock = warningItems
    ? `<div class="banner banner-warn" role="alert"><strong>Advertencias operativas / cache / bloqueo:</strong><ul>${warningItems}</ul></div>`
    : "";

  const meta = `<div class="status-meta">Servidor UTC: <code>${escapeHtml(formatUtcTimestamp(systemStatus.server_time_utc))}</code> · Dia cuota UTC: <code>${escapeHtml(systemStatus.usage_date_utc)}</code> · API v${escapeHtml(systemStatus.api_version)}</div>`;

  return `${modeBanner}${meta}<div class="quota-grid">${capCards}</div>${warningsBlock}`;
}

/**
 * Vista 2a: Isolated league selector tabs.
 */
export function renderLeagueSelector(leagues, activeLeagueId) {
  const list = Array.isArray(leagues) ? leagues : [];
  if (list.length === 0) {
    return `<div class="muted">Sin ligas cargadas.</div>`;
  }
  return list
    .map((item) => {
      const cfg = item && typeof item.config === "object" ? item.config : {};
      const lid = typeof cfg.league_id === "string" ? cfg.league_id : "";
      const isActive = lid === activeLeagueId;
      const statusBadge =
        item.readiness_status === "LISTA_PARA_OPERAR"
          ? `<span class="badge badge-approve">LISTA_PARA_OPERAR</span>`
          : `<span class="badge badge-review">EN_PRUEBAS</span>`;
      return `<button type="button" class="league-tab${isActive ? " is-active" : ""}" data-league-id="${escapeHtml(lid)}" aria-pressed="${isActive ? "true" : "false"}">${escapeHtml(formatLeagueLabel(lid))} ${statusBadge}</button>`;
    })
    .join("");
}

/**
 * Vista 2b: League configuration summary and Go-Live Gate (4 exact conditions).
 */
export function renderLeagueBoardAndGate(leagueStatus) {
  if (!leagueStatus || typeof leagueStatus !== "object") {
    return `<div class="muted">Selecciona una liga para consultar su configuracion y Go-Live Gate.</div>`;
  }
  const cfg = leagueStatus.config || {};
  const gate = leagueStatus.go_live_gate || {};
  const stake = cfg.stake_limits || {};
  const condRow = (label, detail, met) =>
    `<tr><td>${escapeHtml(label)}</td><td>${escapeHtml(detail)}</td><td><span class="badge ${met === true ? "badge-approve" : "badge-discard"}">${met === true ? "CUMPLIDA" : "PENDIENTE"}</span></td></tr>`;

  const reasons = Array.isArray(gate.blocking_reasons) ? gate.blocking_reasons : [];
  const reasonsHtml = reasons.length
    ? `<div class="blocking-box"><strong>Motivos de bloqueo activos:</strong><ul>${reasons.map((r) => `<li>${escapeHtml(r)}</li>`).join("")}</ul></div>`
    : `<div class="ok-box">Sin motivos de bloqueo reportados por el backend.</div>`;

  const altInfo =
    cfg.alt_line_min_prob !== null && cfg.alt_line_min_prob !== undefined
      ? `Prob >= ${formatPercent(cfg.alt_line_min_prob, 0)} · EV >= ${formatRawPercent(cfg.alt_line_min_ev_pct, 1)}`
      : "Deshabilitado";

  return [
    `<div class="board-grid">`,
    `<section class="subcard">`,
    `<h3>Configuracion aislada — ${escapeHtml(formatLeagueLabel(leagueStatus.league_id))}</h3>`,
    `<dl class="kv-grid">`,
    `<dt>league_id</dt><dd><code>${escapeHtml(cfg.league_id)}</code></dd>`,
    `<dt>Minutos reg.</dt><dd>${escapeHtml(cfg.regulation_minutes)}</dd>`,
    `<dt>Distribucion</dt><dd><code>${escapeHtml(cfg.distribution)}</code>${cfg.df ? ` (df=${escapeHtml(cfg.df)})` : ""}</dd>`,
    `<dt>Max sigma (spread / total)</dt><dd>${escapeHtml(formatNumber(cfg.max_sigma_spread, 1))} / ${escapeHtml(formatNumber(cfg.max_sigma_total, 1))}</dd>`,
    `<dt>EV minimo</dt><dd>${escapeHtml(formatRawPercent(cfg.min_ev_pct, 1))}</dd>`,
    `<dt>Max drawdown</dt><dd>${escapeHtml(formatPercent(cfg.max_drawdown_fraction, 1))}</dd>`,
    `<dt>Kelly / Stake / Diario</dt><dd>${escapeHtml(formatNumber(stake.kelly_fraction, 2))}x · ${escapeHtml(formatPercent(stake.max_stake_fraction, 1))} · ${escapeHtml(formatPercent(stake.max_daily_exposure_fraction, 1))}</dd>`,
    `<dt>Filtro lineas alt.</dt><dd>${escapeHtml(altInfo)}</dd>`,
    `</dl></section>`,
    `<section class="subcard">`,
    `<div class="gate-head"><h3>Go-Live Gate constitucional</h3>${renderReadinessBadge(gate)}</div>`,
    `<div class="table-wrap"><table class="data-table"><thead><tr><th>Condicion</th><th>Valor backend</th><th>Estado</th></tr></thead><tbody>`,
    condRow(
      "1. Senales cerradas (>= 200)",
      `${gate.settled_signals ?? 0} / ${gate.min_signals_required ?? 200}`,
      gate.min_signals_met
    ),
    condRow(
      "2. CLV medio > 0%",
      formatSignedPercent(gate.mean_clv_pct, 2),
      gate.positive_clv_met
    ),
    condRow(
      "3. Log-Loss modelo < mercado de-vigged",
      `${formatNumber(gate.model_log_loss, 4)} vs ${formatNumber(gate.market_log_loss, 4)}`,
      gate.beats_market_logloss_met
    ),
    condRow(
      "4. Calibracion revisada",
      gate.calibration_reviewed === true ? "Revisada" : "Pendiente",
      gate.calibration_reviewed
    ),
    `</tbody></table></div>`,
    reasonsHtml,
    `</section></div>`,
  ].join("");
}

function extractAnalysisSignals(analysis) {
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

function renderAnalysisTable(signals, title, gamesById = {}) {
  if (signals.length === 0) {
    return `<h4>${escapeHtml(title)}</h4><p class="muted">Sin lineas emitidas para esta categoria.</p>`;
  }
  const map = gamesById && typeof gamesById === "object" ? gamesById : {};
  const rows = signals
    .map((s) => {
      const gameInfo = Object.hasOwn(map, s.game_id) ? map[s.game_id] : null;
      const gameCell =
        gameInfo &&
        typeof gameInfo.home_team_name === "string" &&
        typeof gameInfo.away_team_name === "string"
          ? `${escapeHtml(gameInfo.home_team_name)} vs ${escapeHtml(gameInfo.away_team_name)}<br><code>${escapeHtml(s.game_id)}</code>`
          : `<code>${escapeHtml(s.game_id)}</code>`;
      const breakers =
        Array.isArray(s.breakers) && s.breakers.length
          ? s.breakers.map((b) => `<span class="chip">${escapeHtml(formatBreaker(b))}</span>`).join(" ")
          : `<span class="muted">Ninguno</span>`;
      const stakeDiff =
        typeof s.recommended_stake_pct === "number" &&
        typeof s.stake_pct === "number" &&
        s.recommended_stake_pct !== s.stake_pct
          ? ` <span class="muted">(rec. ${escapeHtml(formatRawPercent(s.recommended_stake_pct, 2))})</span>`
          : "";
      const mathPassed =
        (!Array.isArray(s.breakers) || s.breakers.length === 0) &&
        typeof s.recommended_stake_pct === "number" &&
        s.recommended_stake_pct > 0;
      const sigIdAttr = s.signal_id !== null && s.signal_id !== undefined ? escapeHtml(s.signal_id) : "";
      return [
        `<tr>`,
        `<td>${gameCell}</td>`,
        `<td><code>${escapeHtml(s.market)}</code></td>`,
        `<td><code>${escapeHtml(s.selection)}</code> ${escapeHtml(formatLine(s.line, s.market))}</td>`,
        `<td>${escapeHtml(s.bookmaker_key)} · <strong>${escapeHtml(formatOdds(s.decimal_odds))}</strong></td>`,
        `<td>${escapeHtml(formatPercent(s.model_prob, 2))}</td>`,
        `<td>${escapeHtml(formatOdds(s.fair_odds))}</td>`,
        `<td>${escapeHtml(formatSignedPercent(s.ev_pct, 2))}</td>`,
        `<td>${escapeHtml(formatRawPercent(s.stake_pct, 2))}${stakeDiff}</td>`,
        `<td>${breakers}</td>`,
        `<td>${renderVerdictBadge(s.verdict)}</td>`,
        `<td class="actions-cell">`,
        sigIdAttr
          ? `<button type="button" class="btn-sm" data-action="inspect-signal" data-signal-id="${sigIdAttr}">Snapshot</button> `
          : "",
        `<button type="button" class="btn-sm btn-secondary" data-action="prefill-gemini" data-game-id="${escapeHtml(s.game_id)}" data-tipoff="${escapeHtml(s.tipoff_utc)}" data-signal-id="${sigIdAttr}" data-math-passed="${mathPassed ? "true" : "false"}">Gemini</button>`,
        `</td></tr>`,
      ].join("");
    })
    .join("");
  return [
    `<h4>${escapeHtml(title)}</h4>`,
    `<div class="table-wrap"><table class="data-table"><thead><tr>`,
    `<th>Partido</th><th>Mercado</th><th>Seleccion / Linea</th><th>Casa / Cuota</th>`,
    `<th>Prob. Est.</th><th>Cuota Justa</th><th>EV%</th><th>Stake%</th>`,
    `<th>Cortacircuitos</th><th>Veredicto</th><th>Acciones</th>`,
    `</tr></thead><tbody>${rows}</tbody></table></div>`,
  ].join("");
}

/**
 * Vista 3a: Analysis results separating main lines and alternate lines.
 * Optional options.gamesById enriches rows with real team names when available.
 */
export function renderAnalysisPanel(analysis, options = {}) {
  if (!analysis || typeof analysis !== "object") {
    return `<p class="muted">Ejecuta un analisis de partido o jornada para inspeccionar lineas y veredictos del backend.</p>`;
  }
  const signals = extractAnalysisSignals(analysis);
  const mainLines = signals.filter((s) => s.is_alternate !== true);
  const altLines = signals.filter((s) => s.is_alternate === true);
  const summary =
    typeof analysis.games_analyzed === "number"
      ? `Jornada analizada: ${analysis.games_analyzed} partidos · ${analysis.total_signals ?? signals.length} senales · ${analysis.approved_signals ?? 0} aprobadas · Exposicion diaria UTC: ${formatPercent(analysis.daily_exposure_used_fraction, 2)}`
      : `Partido ${analysis.game_id} · Modelo: ${analysis.model_version} · Datos criticos completos: ${analysis.critical_data_complete === true ? "Si" : "No"}`;
  const warnings = Array.isArray(analysis.warnings) ? analysis.warnings : [];
  const warnHtml = warnings.length
    ? `<div class="banner banner-warn"><ul>${warnings.map((w) => `<li>${escapeHtml(w)}</li>`).join("")}</ul></div>`
    : "";

  const gamesById = options && typeof options === "object" ? options.gamesById : {};
  return [
    `<div class="summary-line">${escapeHtml(summary)}</div>`,
    warnHtml,
    renderAnalysisTable(mainLines, "Lineas principales", gamesById),
    renderAnalysisTable(altLines, "Lineas alternativas", gamesById),
  ].join("");
}

/**
 * Vista 3b: Manual Gemini audit response panel.
 */
export function renderManualGeminiResult(auditResponse) {
  const audit =
    auditResponse && typeof auditResponse === "object"
      ? auditResponse.audit ?? auditResponse
      : null;
  if (!audit || typeof audit !== "object") {
    return `<p class="muted">La auditoria manual se guarda en <code>manual_gemini_audits</code> y no modifica senales historicas ni rescata descartes matematicos.</p>`;
  }
  return [
    `<div class="subcard audit-result">`,
    `<div class="gate-head"><h4>Ultima auditoria manual (ID ${escapeHtml(audit.audit_id ?? "—")})</h4>${renderVerdictBadge(audit.verdict)}</div>`,
    `<p class="muted">Partido: <code>${escapeHtml(audit.game_id)}</code> · math_passed: <code>${escapeHtml(audit.math_passed)}</code> · manual_override: <code>${escapeHtml(audit.manual_override)}</code> · Registrada: <code>${escapeHtml(formatUtcTimestamp(audit.created_at_utc))}</code></p>`,
    `<p class="note-box">La auditoria manual se guarda en <code>manual_gemini_audits</code> y no modifica senales historicas ni rescata descartes matematicos.</p>`,
    `<h5>Advertencias</h5><pre class="json-view">${escapeHtml(safePrettyJson(audit.warnings_json))}</pre>`,
    `<h5>Respuesta estructurada (gemini_json)</h5><pre class="json-view">${escapeHtml(safePrettyJson(audit.gemini_json))}</pre>`,
    `</div>`,
  ].join("");
}

/**
 * Vista 4a: Append-only Paper Trading history table (zero edit/remove controls).
 * Optional options.lineMovementsBySignalId enriches CLV% with linea_tomada -> linea_cierre.
 */
export function renderSignalsHistory(signalsResponse, options = {}) {
  const signals =
    signalsResponse && Array.isArray(signalsResponse.signals)
      ? signalsResponse.signals
      : [];
  if (signals.length === 0) {
    return `<p class="muted">No hay senales registradas para los filtros actuales.</p>`;
  }
  const movementsById =
    options &&
    typeof options === "object" &&
    options.lineMovementsBySignalId &&
    typeof options.lineMovementsBySignalId === "object"
      ? options.lineMovementsBySignalId
      : {};
  const rows = signals
    .map((s) => {
      const settled = s.settled_at_utc !== null && s.settled_at_utc !== undefined;
      const settleBtn = settled
        ? `<span class="muted">Liquidada</span>`
        : `<button type="button" class="btn-sm btn-secondary" data-action="prefill-settle" data-signal-id="${escapeHtml(s.signal_id)}" data-tipoff="${escapeHtml(s.tipoff_utc)}">Liquidar</button>`;
      const mv = movementsById[String(s.signal_id)] ?? null;
      const effectiveClv =
        typeof s.clv_pct === "number" && Number.isFinite(s.clv_pct)
          ? s.clv_pct
          : mv && typeof mv.clv_pct === "number" && Number.isFinite(mv.clv_pct)
            ? mv.clv_pct
            : null;
      let moveHtml = "";
      if (
        mv &&
        typeof mv === "object" &&
        mv.direction !== "unavailable" &&
        typeof mv.closing_line === "number" &&
        Number.isFinite(mv.closing_line) &&
        typeof mv.line_taken === "number" &&
        Number.isFinite(mv.line_taken)
      ) {
        const delta =
          typeof mv.line_move_favorable_pts === "number" &&
          Number.isFinite(mv.line_move_favorable_pts)
            ? mv.line_move_favorable_pts
            : 0;
        const deltaSign = delta > 0 ? "+" : "";
        const badgeClass =
          mv.direction === "favorable"
            ? "lm-badge-fav"
            : mv.direction === "unfavorable"
              ? "lm-badge-unfav"
              : "lm-badge-flat";
        const moveText = `${formatLine(mv.line_taken, s.market)} -> ${formatLine(mv.closing_line, s.market)} (${deltaSign}${formatNumber(delta, 2)} pts)`;
        moveHtml = `<div class="lm-line"><span class="lm-badge ${badgeClass}">${escapeHtml(moveText)}</span></div>`;
      }
      return [
        `<tr>`,
        `<td>${escapeHtml(s.signal_id)}</td>`,
        `<td><code>${escapeHtml(s.game_id)}</code></td>`,
        `<td><code>${escapeHtml(s.market)}</code> · <code>${escapeHtml(s.selection)}</code> ${escapeHtml(formatLine(s.line, s.market))}</td>`,
        `<td>${escapeHtml(formatOdds(s.decimal_odds))}</td>`,
        `<td>${escapeHtml(formatSignedPercent(s.ev_pct, 2))}</td>`,
        `<td>${escapeHtml(formatRawPercent(s.stake_pct, 2))}</td>`,
        `<td>${renderVerdictBadge(s.verdict)}</td>`,
        `<td>${escapeHtml(formatOutcomeLabel(s.settlement_outcome))}</td>`,
        `<td>${escapeHtml(formatNumber(s.pnl_units, 3))}</td>`,
        `<td>${escapeHtml(formatSignedPercent(effectiveClv, 2))}${moveHtml}</td>`,
        `<td class="actions-cell"><button type="button" class="btn-sm" data-action="inspect-signal" data-signal-id="${escapeHtml(s.signal_id)}">Ver snapshot</button> ${settleBtn}</td>`,
        `</tr>`,
      ].join("");
    })
    .join("");
  return [
    `<div class="summary-line">Mostrando ${escapeHtml(signals.length)} senal(es) · Corte causal: <code>${escapeHtml(formatUtcTimestamp(signalsResponse.as_of_utc))}</code></div>`,
    `<div class="table-wrap"><table class="data-table"><thead><tr>`,
    `<th>ID</th><th>Partido</th><th>Mercado / Linea</th><th>Cuota</th><th>EV%</th><th>Stake%</th>`,
    `<th>Veredicto</th><th>Resultado</th><th>PnL (u)</th><th>CLV%</th><th>Acciones</th>`,
    `</tr></thead><tbody>${rows}</tbody></table></div>`,
  ].join("");
}

/**
 * Vista 4b: Strictly read-only immutable snapshot viewer (INV-UI-06).
 */
export function renderImmutableSnapshot(signal) {
  if (!signal || typeof signal !== "object") {
    return `<p class="muted">Selecciona «Ver snapshot» en una senal para auditar su registro inmutable.</p>`;
  }
  const breakersText =
    Array.isArray(signal.breakers) && signal.breakers.length
      ? signal.breakers.map(formatBreaker).join(", ")
      : "Ninguno";
  const scoresText =
    signal.home_score !== null && signal.home_score !== undefined
      ? `${signal.home_score} - ${signal.away_score}`
      : "Pendiente";

  return [
    `<article class="snapshot-panel" aria-label="Snapshot inmutable de solo lectura">`,
    `<div class="gate-head"><h4>Snapshot inmutable #${escapeHtml(signal.signal_id)} — Solo lectura</h4>${renderVerdictBadge(signal.verdict)}</div>`,
    `<dl class="kv-grid">`,
    `<dt>league_id</dt><dd><code>${escapeHtml(signal.league_id)}</code></dd>`,
    `<dt>game_id</dt><dd><code>${escapeHtml(signal.game_id)}</code></dd>`,
    `<dt>odds_event_id</dt><dd><code>${escapeHtml(signal.odds_event_id)}</code></dd>`,
    `<dt>as_of_utc</dt><dd><code>${escapeHtml(formatUtcTimestamp(signal.as_of_utc))}</code></dd>`,
    `<dt>usage_date_utc</dt><dd><code>${escapeHtml(signal.usage_date_utc)}</code></dd>`,
    `<dt>tipoff_utc</dt><dd><code>${escapeHtml(formatUtcTimestamp(signal.tipoff_utc))}</code></dd>`,
    `<dt>Mercado / Alternativa</dt><dd><code>${escapeHtml(signal.market)}</code> · ${signal.is_alternate === true ? "Si" : "No"}</dd>`,
    `<dt>Seleccion / Linea</dt><dd><code>${escapeHtml(signal.selection)}</code> ${escapeHtml(formatLine(signal.line, signal.market))}</dd>`,
    `<dt>Casa / Cuota</dt><dd>${escapeHtml(signal.bookmaker_key)} · ${escapeHtml(formatOdds(signal.decimal_odds))}</dd>`,
    `<dt>model_version</dt><dd><code>${escapeHtml(signal.model_version)}</code></dd>`,
    `<dt>model_prob / fair_odds</dt><dd>${escapeHtml(formatPercent(signal.model_prob, 2))} / ${escapeHtml(formatOdds(signal.fair_odds))}</dd>`,
    `<dt>market_fair_prob</dt><dd>${escapeHtml(formatPercent(signal.market_fair_prob, 2))}</dd>`,
    `<dt>ev_pct</dt><dd>${escapeHtml(formatSignedPercent(signal.ev_pct, 2))}</dd>`,
    `<dt>recommended / effective stake</dt><dd>${escapeHtml(formatRawPercent(signal.recommended_stake_pct, 2))} / ${escapeHtml(formatRawPercent(signal.stake_pct, 2))}</dd>`,
    `<dt>breakers</dt><dd>${escapeHtml(breakersText)}</dd>`,
    `<dt>closing_odds / closing_fair_odds</dt><dd>${escapeHtml(formatOdds(signal.closing_odds))} / ${escapeHtml(formatOdds(signal.closing_fair_odds))}</dd>`,
    `<dt>clv_pct</dt><dd>${escapeHtml(formatSignedPercent(signal.clv_pct, 2))}</dd>`,
    `<dt>Marcador final / Resultado</dt><dd>${escapeHtml(scoresText)} · ${escapeHtml(formatOutcomeLabel(signal.settlement_outcome))}</dd>`,
    `<dt>pnl_units / settled_at_utc</dt><dd>${escapeHtml(formatNumber(signal.pnl_units, 4))} · <code>${escapeHtml(formatUtcTimestamp(signal.settled_at_utc))}</code></dd>`,
    `</dl>`,
    `<h5>features_json</h5><pre class="json-view">${escapeHtml(safePrettyJson(signal.features_json))}</pre>`,
    `<h5>raw_odds_json</h5><pre class="json-view">${escapeHtml(safePrettyJson(signal.raw_odds_json))}</pre>`,
    `<h5>gemini_json</h5><pre class="json-view">${escapeHtml(safePrettyJson(signal.gemini_json))}</pre>`,
    `</article>`,
  ].join("");
}

/**
 * Vista 4c: Isolated KPIs, 10-bin SVG calibration curve, and exact bin table.
 */
export function renderMetricsAndCalibration(metrics) {
  if (!metrics || typeof metrics !== "object") {
    return `<p class="muted">Sin metricas cargadas para esta liga.</p>`;
  }
  const bins = Array.isArray(metrics.calibration_bins) ? metrics.calibration_bins : [];
  const kpi = (label, value) =>
    `<div class="kpi-card"><div class="kpi-label">${escapeHtml(label)}</div><div class="kpi-value">${escapeHtml(value)}</div></div>`;

  const binRows = bins
    .map(
      (b) =>
        `<tr><td>${escapeHtml(b.bin_index)}</td><td>${escapeHtml(formatPercent(b.bin_lower, 0))}–${escapeHtml(formatPercent(b.bin_upper, 0))}</td><td>${escapeHtml(b.count)}</td><td>${escapeHtml(formatNumber(b.weight_sum, 2))}</td><td>${escapeHtml(formatPercent(b.mean_predicted_prob, 2))}</td><td>${escapeHtml(formatPercent(b.empirical_win_rate, 2))}</td><td>${escapeHtml(formatPercent(b.abs_gap, 2))}</td></tr>`
    )
    .join("");

  return [
    `<div class="kpi-grid">`,
    kpi("Senales totales / Abiertas / Liquidadas", `${metrics.total_signals ?? 0} / ${metrics.open_approved_signals ?? 0} / ${metrics.settled_approved_signals ?? 0}`),
    kpi("Balance (W / HW / P / HL / L)", `${metrics.wins ?? 0} / ${metrics.half_wins ?? 0} / ${metrics.pushes ?? 0} / ${metrics.half_losses ?? 0} / ${metrics.losses ?? 0}`),
    kpi("CLV medio (n)", `${formatSignedPercent(metrics.mean_clv_pct, 2)} (n=${metrics.clv_sample_size ?? 0})`),
    kpi("Yield / ROI", formatSignedPercent(metrics.yield_pct, 2)),
    kpi("PnL / Apostado (u)", `${formatNumber(metrics.total_pnl_units, 2)} / ${formatNumber(metrics.total_staked_units, 2)}`),
    kpi("Equity actual / Pico (u)", `${formatNumber(metrics.current_equity_units, 2)} / ${formatNumber(metrics.peak_equity_units, 2)}`),
    kpi("Drawdown actual / Maximo", `${formatPercent(metrics.current_drawdown_fraction, 2)} / ${formatPercent(metrics.max_drawdown_fraction, 2)}`),
    kpi("Exposicion diaria UTC", formatPercent(metrics.daily_exposure_used_fraction, 2)),
    kpi("Log-Loss Modelo vs Mercado", `${formatNumber(metrics.model_log_loss, 4)} vs ${formatNumber(metrics.market_log_loss, 4)}`),
    kpi("ECE (10 bins)", formatNumber(metrics.ece, 4)),
    `</div>`,
    `<div class="calibration-grid">`,
    `<div class="svg-wrap">${renderCalibrationSvg(bins, metrics.ece)}</div>`,
    `<div class="table-wrap"><table class="data-table"><thead><tr><th>Bin</th><th>Rango</th><th>n</th><th>Peso</th><th>Pred.</th><th>Real</th><th>|Gap|</th></tr></thead><tbody>${binRows}</tbody></table></div>`,
    `</div>`,
  ].join("");
}

/**
 * Sanitized global error banner.
 */
export function renderErrorBanner(error) {
  if (!error) {
    return "";
  }
  const code = typeof error.errorCode === "string" ? error.errorCode : "error";
  const message =
    typeof error.message === "string" ? error.message : String(error);
  const hintHtml =
    typeof error.hint === "string" && error.hint.trim()
      ? `<div class="error-hint">${escapeHtml(error.hint.trim())}</div>`
      : "";
  return `<div class="banner banner-error" role="alert"><strong>${escapeHtml(code)}</strong>: ${escapeHtml(message)}${hintHtml}</div>`;
}
