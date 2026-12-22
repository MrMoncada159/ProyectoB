/**
 * Pure inline SVG builder for the 10-bin reliability / calibration curve.
 * Uses geometric attributes and CSS classes only (zero inline CSS strings).
 */

import { escapeHtml } from "./guards.mjs";
import { formatNumber } from "./formatters.mjs";

const WIDTH = 420;
const HEIGHT = 280;
const PAD_LEFT = 48;
const PAD_RIGHT = 20;
const PAD_TOP = 28;
const PAD_BOTTOM = 42;
const PLOT_W = WIDTH - PAD_LEFT - PAD_RIGHT;
const PLOT_H = HEIGHT - PAD_TOP - PAD_BOTTOM;

function toX(prob) {
  return PAD_LEFT + Math.max(0, Math.min(1, prob)) * PLOT_W;
}

function toY(prob) {
  return PAD_TOP + (1 - Math.max(0, Math.min(1, prob))) * PLOT_H;
}

function isValidProb(value) {
  return typeof value === "number" && Number.isFinite(value) && value >= 0 && value <= 1;
}

/**
 * Render an accessible inline SVG reliability diagram over 10 calibration bins.
 * @param {Array<Record<string, unknown>> | null | undefined} calibrationBins
 * @param {number | null | undefined} ece
 * @returns {string}
 */
export function renderCalibrationSvg(calibrationBins, ece) {
  const bins = Array.isArray(calibrationBins) ? calibrationBins : [];
  const points = [];
  for (const bin of bins) {
    if (
      bin &&
      typeof bin === "object" &&
      typeof bin.count === "number" &&
      bin.count > 0 &&
      isValidProb(bin.mean_predicted_prob) &&
      isValidProb(bin.empirical_win_rate)
    ) {
      points.push({
        x: toX(bin.mean_predicted_prob),
        y: toY(bin.empirical_win_rate),
        count: bin.count,
        pred: bin.mean_predicted_prob,
        emp: bin.empirical_win_rate,
        idx: typeof bin.bin_index === "number" ? bin.bin_index : 0,
      });
    }
  }

  const ticks = [0, 0.25, 0.5, 0.75, 1];
  const gridLines = ticks
    .map((t) => {
      const gx = toX(t).toFixed(1);
      const gy = toY(t).toFixed(1);
      const label = `${Math.round(t * 100)}%`;
      return [
        `<line class="svg-grid" x1="${PAD_LEFT}" y1="${gy}" x2="${WIDTH - PAD_RIGHT}" y2="${gy}" />`,
        `<line class="svg-grid" x1="${gx}" y1="${PAD_TOP}" x2="${gx}" y2="${HEIGHT - PAD_BOTTOM}" />`,
        `<text class="svg-axis-label" x="${PAD_LEFT - 8}" y="${(Number(gy) + 4).toFixed(1)}" text-anchor="end">${escapeHtml(label)}</text>`,
        `<text class="svg-axis-label" x="${gx}" y="${HEIGHT - PAD_BOTTOM + 16}" text-anchor="middle">${escapeHtml(label)}</text>`,
      ].join("");
    })
    .join("");

  const eceText =
    typeof ece === "number" && Number.isFinite(ece)
      ? `ECE: ${formatNumber(ece, 4)}`
      : "ECE: —";

  const polyline =
    points.length >= 2
      ? `<polyline class="svg-curve" fill="none" points="${points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ")}" />`
      : "";

  const circles = points
    .map((p) => {
      const radius = Math.min(8, 3.5 + Math.log2(p.count + 1) * 0.9).toFixed(1);
      const tip = `Bin ${p.idx}: n=${p.count}, pred=${formatNumber(p.pred * 100, 1)}%, real=${formatNumber(p.emp * 100, 1)}%`;
      return `<circle class="svg-point" cx="${p.x.toFixed(1)}" cy="${p.y.toFixed(1)}" r="${radius}"><title>${escapeHtml(tip)}</title></circle>`;
    })
    .join("");

  const emptyState =
    points.length === 0
      ? `<text class="svg-empty" x="${(PAD_LEFT + PLOT_W / 2).toFixed(1)}" y="${(PAD_TOP + PLOT_H / 2).toFixed(1)}" text-anchor="middle">Sin senales liquidadas para graficar</text>`
      : "";

  return [
    `<svg class="calibration-svg" viewBox="0 0 ${WIDTH} ${HEIGHT}" role="img" aria-label="Curva de calibracion de 10 bins">`,
    `<rect class="svg-bg" x="${PAD_LEFT}" y="${PAD_TOP}" width="${PLOT_W}" height="${PLOT_H}" />`,
    gridLines,
    `<line class="svg-diagonal" x1="${toX(0).toFixed(1)}" y1="${toY(0).toFixed(1)}" x2="${toX(1).toFixed(1)}" y2="${toY(1).toFixed(1)}" />`,
    polyline,
    circles,
    emptyState,
    `<text class="svg-title" x="${PAD_LEFT}" y="18">Calibracion (10 bins)</text>`,
    `<text class="svg-ece" x="${WIDTH - PAD_RIGHT}" y="18" text-anchor="end">${escapeHtml(eceText)}</text>`,
    `<text class="svg-axis-title" x="${(PAD_LEFT + PLOT_W / 2).toFixed(1)}" y="${HEIGHT - 6}" text-anchor="middle">Probabilidad estimada media</text>`,
    `<text class="svg-axis-title" x="14" y="${(PAD_TOP + PLOT_H / 2).toFixed(1)}" text-anchor="middle" transform="rotate(-90 14 ${(PAD_TOP + PLOT_H / 2).toFixed(1)})">Frecuencia real</text>`,
    `</svg>`,
  ].join("");
}
