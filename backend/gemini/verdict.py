"""Pure fail-safe verdict resolver separating math filtering from Gemini auditing."""

from backend.gemini.contracts import (
    GeminiAuditResult,
    QualitativeFlag,
    SignalVerdict,
)


def resolve_signal_verdict(
    *,
    math_passed: bool,
    audit_result: GeminiAuditResult | None,
) -> SignalVerdict:
    """Resolve final signal verdict; APROBAR is possible only on fresh CLEAR audits."""
    if not math_passed:
        return SignalVerdict.DESCARTAR
    if audit_result is None:
        return SignalVerdict.REVISION_MANUAL
    if not audit_result.audit_succeeded or audit_result.report is None:
        return SignalVerdict.REVISION_MANUAL
    if audit_result.is_stale or audit_result.hard_cap_blocked:
        return SignalVerdict.REVISION_MANUAL
    if audit_result.report.qualitative_flag is QualitativeFlag.BLOCK:
        return SignalVerdict.DESCARTAR
    if audit_result.report.qualitative_flag is QualitativeFlag.CAUTION:
        return SignalVerdict.REVISION_MANUAL
    return SignalVerdict.APROBAR


__all__ = ["resolve_signal_verdict"]
