import assert from "node:assert/strict";
import { describe, it } from "node:test";

import { renderCalibrationSvg } from "../../frontend/js/calibration_svg.mjs";

describe("T04 — calibration_svg.mjs (E14)", () => {
  it("renders accessible empty state with diagonal and zero NaN when bins are empty", () => {
    const svgEmpty = renderCalibrationSvg([], null);
    assert.equal(svgEmpty.includes("<svg "), true);
    assert.equal(svgEmpty.includes("svg-diagonal"), true);
    assert.equal(svgEmpty.includes("Sin senales liquidadas para graficar"), true);
    assert.equal(svgEmpty.includes("ECE: —"), true);
    assert.equal(svgEmpty.includes("NaN"), false);
    assert.equal(svgEmpty.includes("style="), false);

    const svgNull = renderCalibrationSvg(null, undefined);
    assert.equal(svgNull.includes("Sin senales liquidadas"), true);
  });

  it("renders polyline and points for populated and partially empty bins", () => {
    const bins = Array.from({ length: 10 }, (_, idx) => {
      if (idx === 2) {
        return {
          bin_index: idx,
          bin_lower: 0.2,
          bin_upper: 0.3,
          count: 10,
          weight_sum: 9.5,
          mean_predicted_prob: 0.25,
          empirical_win_rate: 0.3,
          abs_gap: 0.05,
        };
      }
      if (idx === 6) {
        return {
          bin_index: idx,
          bin_lower: 0.6,
          bin_upper: 0.7,
          count: 25,
          weight_sum: 24.0,
          mean_predicted_prob: 0.64,
          empirical_win_rate: 0.6,
          abs_gap: 0.04,
        };
      }
      return {
        bin_index: idx,
        bin_lower: idx / 10,
        bin_upper: (idx + 1) / 10,
        count: 0,
        weight_sum: 0,
        mean_predicted_prob: null,
        empirical_win_rate: null,
        abs_gap: null,
      };
    });

    const svg = renderCalibrationSvg(bins, 0.04321);
    assert.equal(svg.includes("svg-curve"), true);
    assert.equal(svg.includes("svg-point"), true);
    assert.equal(svg.includes("ECE: 0.0432"), true);
    assert.equal(svg.includes("Bin 2: n=10"), true);
    assert.equal(svg.includes("Sin senales liquidadas"), false);
    assert.equal(svg.includes("NaN"), false);
  });

  it("omits polyline when only a single bin has data", () => {
    const svg = renderCalibrationSvg(
      [
        {
          bin_index: 5,
          count: 3,
          mean_predicted_prob: 0.55,
          empirical_win_rate: 0.66,
        },
      ],
      0.11
    );
    assert.equal(svg.includes("svg-point"), true);
    assert.equal(svg.includes("svg-curve"), false);
  });
});
