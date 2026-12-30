import assert from "node:assert/strict";
import { describe, it } from "node:test";

import {
  ALLOWED_IMAGE_MIMES,
  MAX_IMAGE_BYTES,
  MAX_PRACTICE_BANKROLL,
  PRACTICE_CURRENCIES,
  assertRelativeApiPath,
  escapeHtml,
  evaluateSafeReadiness,
  isValidIsoUtc,
  parsePracticeBankroll,
  sanitizeAlternateRegions,
  sanitizeAnalysisMode,
  sanitizeHighProbMaxEvents,
  sanitizePracticeCurrency,
  sanitizeSafeVerdict,
  sanitizeViewMode,
  validateImageFile,
} from "../../frontend/js/guards.mjs";

describe("T01 — guards.mjs (E04, E05, E07, E08)", () => {
  it("escapes HTML special characters and nullish values (anti-XSS)", () => {
    assert.equal(escapeHtml(null), "");
    assert.equal(escapeHtml(undefined), "");
    assert.equal(
      escapeHtml(`<script>alert("x")</script> & 'y'`),
      "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt; &amp; &#39;y&#39;"
    );
    assert.equal(escapeHtml(42), "42");
  });

  it("sanitizes verdicts fail-safely without ever inventing APROBAR (E04)", () => {
    assert.deepEqual(sanitizeSafeVerdict("APROBAR"), {
      verdict: "APROBAR",
      untrusted: false,
    });
    assert.deepEqual(sanitizeSafeVerdict("DESCARTAR"), {
      verdict: "DESCARTAR",
      untrusted: false,
    });
    assert.deepEqual(sanitizeSafeVerdict("REVISION_MANUAL"), {
      verdict: "REVISION_MANUAL",
      untrusted: false,
    });
    for (const bad of [null, undefined, "", "aprobar", "UNKNOWN", 123, {}]) {
      assert.deepEqual(sanitizeSafeVerdict(bad), {
        verdict: "REVISION_MANUAL",
        untrusted: true,
      });
    }
  });

  it("evaluates Go-Live Gate fail-closed requiring all 4 booleans (E05)", () => {
    const validLive = {
      readiness_status: "LISTA_PARA_OPERAR",
      min_signals_met: true,
      positive_clv_met: true,
      beats_market_logloss_met: true,
      calibration_reviewed: true,
    };
    assert.deepEqual(evaluateSafeReadiness(validLive), {
      status: "LISTA_PARA_OPERAR",
      inconsistent: false,
    });

    for (const field of [
      "min_signals_met",
      "positive_clv_met",
      "beats_market_logloss_met",
      "calibration_reviewed",
    ]) {
      assert.deepEqual(
        evaluateSafeReadiness({ ...validLive, [field]: false }),
        { status: "EN_PRUEBAS", inconsistent: true }
      );
    }

    assert.deepEqual(
      evaluateSafeReadiness({ ...validLive, readiness_status: "EN_PRUEBAS" }),
      { status: "EN_PRUEBAS", inconsistent: true }
    );
    assert.deepEqual(
      evaluateSafeReadiness({
        readiness_status: "EN_PRUEBAS",
        min_signals_met: false,
        positive_clv_met: false,
        beats_market_logloss_met: false,
        calibration_reviewed: false,
      }),
      { status: "EN_PRUEBAS", inconsistent: false }
    );
    assert.deepEqual(evaluateSafeReadiness(null), {
      status: "EN_PRUEBAS",
      inconsistent: true,
    });
    assert.deepEqual(evaluateSafeReadiness({ readiness_status: "OTHER" }), {
      status: "EN_PRUEBAS",
      inconsistent: true,
    });
  });

  it("validates optional Gemini image MIME type and size <= 4 MiB (E08)", () => {
    assert.equal(ALLOWED_IMAGE_MIMES.length, 3);
    assert.deepEqual(validateImageFile(null), { ok: true, reason: null });
    assert.deepEqual(validateImageFile(undefined), { ok: true, reason: null });
    for (const mime of ALLOWED_IMAGE_MIMES) {
      assert.equal(validateImageFile({ type: mime, size: 1 }).ok, true);
      assert.equal(validateImageFile({ type: mime, size: MAX_IMAGE_BYTES }).ok, true);
    }
    assert.equal(validateImageFile({ type: "image/gif", size: 100 }).ok, false);
    assert.equal(validateImageFile({ size: 100 }).ok, false);
    assert.equal(validateImageFile({ type: "image/png", size: 0 }).ok, false);
    assert.equal(validateImageFile({ type: "image/png" }).ok, false);
    assert.equal(
      validateImageFile({ type: "image/png", size: MAX_IMAGE_BYTES + 1 }).ok,
      false
    );
  });

  it("allows only safe relative /api/v1/ paths (E07)", () => {
    assert.equal(
      assertRelativeApiPath("/api/v1/system/status"),
      "/api/v1/system/status"
    );
    assert.equal(
      assertRelativeApiPath("/api/v1/leagues/nba/signals?limit=10"),
      "/api/v1/leagues/nba/signals?limit=10"
    );
    for (const bad of [
      null,
      "",
      "/other/path",
      "https:" + "//api.example.com/api/v1/system/status",
      "//evil.example/api/v1/x",
      "/api/v1/../secrets",
      "/api/v1/a\\b",
      "/api/v1/with space",
      "/api/v1/bad\nline",
    ]) {
      assert.throws(() => assertRelativeApiPath(bad));
    }
  });

  it("validates strict ISO-8601 UTC timestamps", () => {
    assert.equal(isValidIsoUtc("2027-07-17T16:00:00Z"), true);
    assert.equal(isValidIsoUtc("2027-07-17T16:00:00.000000Z"), true);
    assert.equal(isValidIsoUtc("2027-07-17T16:00:00"), false);
    assert.equal(isValidIsoUtc("2027-07-17T16:00:00+02:00"), false);
    assert.equal(isValidIsoUtc("2027-13-99T99:00:00Z"), false);
    assert.equal(isValidIsoUtc(null), false);
  });

  it("validates local practice bankroll, currency symbol, and view mode (Spec 09 E01-E02)", () => {
    assert.deepEqual(PRACTICE_CURRENCIES, ["$", "€", "u"]);
    assert.deepEqual(parsePracticeBankroll(""), { valid: true, amount: null, error: null });
    assert.deepEqual(parsePracticeBankroll("   "), { valid: true, amount: null, error: null });
    assert.deepEqual(parsePracticeBankroll(null), { valid: true, amount: null, error: null });
    assert.deepEqual(parsePracticeBankroll(undefined), { valid: true, amount: null, error: null });
    assert.deepEqual(parsePracticeBankroll("1000"), { valid: true, amount: 1000, error: null });
    assert.deepEqual(parsePracticeBankroll("500,50"), { valid: true, amount: 500.5, error: null });
    assert.deepEqual(parsePracticeBankroll(250.25), { valid: true, amount: 250.25, error: null });

    for (const bad of ["0", "-10", "abc", "NaN", "Infinity", 0, -5, NaN, Infinity, {}, String(MAX_PRACTICE_BANKROLL + 1), MAX_PRACTICE_BANKROLL + 1]) {
      const res = parsePracticeBankroll(bad);
      assert.equal(res.valid, false, `Expected invalid for ${String(bad)}`);
      assert.equal(res.amount, null);
      assert.equal(typeof res.error, "string");
    }
    assert.equal(parsePracticeBankroll("1e999").valid, false);

    assert.equal(sanitizePracticeCurrency("$"), "$");
    assert.equal(sanitizePracticeCurrency("€"), "€");
    assert.equal(sanitizePracticeCurrency("u"), "u");
    assert.equal(sanitizePracticeCurrency("GBP"), "$");
    assert.equal(sanitizePracticeCurrency(null), "$");

    assert.equal(sanitizeViewMode("advanced"), "advanced");
    assert.equal(sanitizeViewMode("simple"), "simple");
    assert.equal(sanitizeViewMode("bogus"), "simple");

    assert.equal(sanitizeAnalysisMode("high_prob_alternates"), "high_prob_alternates");
    assert.equal(sanitizeAnalysisMode("standard"), "standard");
    assert.equal(sanitizeAnalysisMode("other"), "standard");

    assert.equal(sanitizeAlternateRegions("eu"), "eu");
    assert.equal(sanitizeAlternateRegions("US"), "us");
    assert.equal(sanitizeAlternateRegions(" eu,us "), "eu,us");
    assert.equal(sanitizeAlternateRegions("uk"), "eu");
    assert.equal(sanitizeAlternateRegions(null), "eu");

    assert.equal(sanitizeHighProbMaxEvents(1), 1);
    assert.equal(sanitizeHighProbMaxEvents("3"), 3);
    assert.equal(sanitizeHighProbMaxEvents(4), 2);
    assert.equal(sanitizeHighProbMaxEvents(0), 2);
    assert.equal(sanitizeHighProbMaxEvents("bad"), 2);
  });
});
