import assert from "node:assert/strict";
import { describe, it } from "node:test";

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
} from "../../frontend/js/formatters.mjs";

describe("T02 — formatters.mjs (E15)", () => {
  it("formats leagues, numbers, percentages, and odds safely", () => {
    assert.equal(formatLeagueLabel("nba"), "NBA");
    assert.equal(formatLeagueLabel("euroleague"), "Euroliga");
    assert.equal(formatLeagueLabel("ncaab"), "NCAAB");
    assert.equal(formatLeagueLabel("other"), "other");
    assert.equal(formatLeagueLabel(null), "—");

    assert.equal(formatNumber(1.23456, 3), "1.235");
    assert.equal(formatNumber(NaN), "—");
    assert.equal(formatNumber(Infinity), "—");
    assert.equal(formatNumber(null), "—");

    assert.equal(formatPercent(0.625, 1), "62.5%");
    assert.equal(formatPercent(undefined), "—");

    assert.equal(formatSignedPercent(3.456, 2), "+3.46%");
    assert.equal(formatSignedPercent(-1.2, 2), "-1.20%");
    assert.equal(formatSignedPercent(-0, 2), "0.00%");
    assert.equal(formatSignedPercent(Infinity), "—");

    assert.equal(formatRawPercent(2.0, 2), "2.00%");
    assert.equal(formatRawPercent(-0, 1), "0.0%");
    assert.equal(formatRawPercent(null), "—");

    assert.equal(formatOdds(1.95), "1.950");
    assert.equal(formatOdds(NaN), "—");
  });

  it("formats half, integer, and quarter lines for spread and total", () => {
    assert.equal(formatLine(-4.5, "spread"), "-4.5");
    assert.equal(formatLine(4.5, "spread"), "+4.5");
    assert.equal(formatLine(-4.25, "spread"), "-4.25");
    assert.equal(formatLine(4.75, "spread"), "+4.75");
    assert.equal(formatLine(-0, "spread"), "0.0");
    assert.equal(formatLine(220.0, "total"), "220.0");
    assert.equal(formatLine(220.25, "total"), "220.25");
    assert.equal(formatLine(null, "total"), "—");
  });

  it("formats timestamps, circuit breakers, outcomes, and JSON payloads", () => {
    assert.equal(formatUtcTimestamp("2027-07-17T16:00:00.000000Z"), "2027-07-17 16:00:00Z");
    assert.equal(formatUtcTimestamp(""), "—");
    assert.equal(formatUtcTimestamp(null), "—");

    assert.equal(formatBreaker("ev_below_min"), "EV bajo minimo");
    assert.equal(formatBreaker("custom_breaker"), "custom_breaker");
    assert.equal(formatBreaker(42), "—");

    assert.equal(formatOutcomeLabel("half_win"), "Media ganada");
    assert.equal(formatOutcomeLabel(null), "Pendiente");
    assert.equal(formatOutcomeLabel("other_state"), "other_state");

    assert.equal(safePrettyJson(null), "—");
    assert.equal(safePrettyJson(""), "—");
    assert.equal(safePrettyJson('{"a":1}'), '{\n  "a": 1\n}');
    assert.equal(safePrettyJson("{not-json"), "{not-json");
    assert.equal(safePrettyJson({ b: 2 }), '{\n  "b": 2\n}');
    const circular = {};
    circular.self = circular;
    assert.equal(typeof safePrettyJson(circular), "string");
  });
});
