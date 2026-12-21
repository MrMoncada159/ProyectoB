"""Closed-form strictly proper scoring rules (NLL and CRPS) for Normal and Student-t."""

import math

from scipy.special import beta as beta_fn
from scipy.stats import norm, t as student_t

from backend.core_math import DistributionFamily
from backend.modeling.exceptions import ModelingError

_INV_SQRT_PI = 1.0 / math.sqrt(math.pi)


def _require_finite_number(value: object, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ModelingError(f"{name} must be a real number, got {type(value).__name__}")
    numeric = float(value)
    if not math.isfinite(numeric):
        raise ModelingError(f"{name} must be finite, got {value!r}")
    return numeric


def _validate_inputs(
    *,
    y: float,
    mu: float,
    sigma: float,
    distribution: DistributionFamily,
    df: float | None,
) -> tuple[float, float, float, float | None]:
    y_val = _require_finite_number(y, "y")
    mu_val = _require_finite_number(mu, "mu")
    sigma_val = _require_finite_number(sigma, "sigma")
    if sigma_val <= 0.0:
        raise ModelingError(f"sigma must be strictly positive, got {sigma_val!r}")

    if distribution is DistributionFamily.NORMAL:
        if df is not None:
            raise ModelingError("NORMAL distribution requires df=None")
        return y_val, mu_val, sigma_val, None

    if df is None:
        raise ModelingError("STUDENT_T distribution requires df > 2.0")
    df_val = _require_finite_number(df, "df")
    if df_val <= 2.0:
        raise ModelingError(f"STUDENT_T df must be > 2.0, got {df_val!r}")
    return y_val, mu_val, sigma_val, df_val


def nll(
    *,
    y: float,
    mu: float,
    sigma: float,
    distribution: DistributionFamily,
    df: float | None = None,
) -> float:
    """Compute continuous negative log-likelihood using sigma as scale (D2)."""
    y_val, mu_val, sigma_val, df_val = _validate_inputs(
        y=y,
        mu=mu,
        sigma=sigma,
        distribution=distribution,
        df=df,
    )
    if df_val is None:
        log_density = float(norm.logpdf(y_val, loc=mu_val, scale=sigma_val))
    else:
        log_density = float(
            student_t.logpdf(y_val, df=df_val, loc=mu_val, scale=sigma_val)
        )
    result = -log_density
    if not math.isfinite(result):
        raise ModelingError("Computed NLL is not finite")
    return result


def crps(
    *,
    y: float,
    mu: float,
    sigma: float,
    distribution: DistributionFamily,
    df: float | None = None,
) -> float:
    """Compute exact closed-form CRPS using sigma as scale parameter (D2)."""
    y_val, mu_val, sigma_val, df_val = _validate_inputs(
        y=y,
        mu=mu,
        sigma=sigma,
        distribution=distribution,
        df=df,
    )
    z = (y_val - mu_val) / sigma_val
    if df_val is None:
        cdf_val = float(norm.cdf(z))
        pdf_val = float(norm.pdf(z))
        term = z * (2.0 * cdf_val - 1.0) + 2.0 * pdf_val - _INV_SQRT_PI
    else:
        cdf_val = float(student_t.cdf(z, df=df_val))
        pdf_val = float(student_t.pdf(z, df=df_val))
        beta_half_df = float(beta_fn(0.5, df_val / 2.0))
        beta_tail = float(beta_fn(0.5, df_val - 0.5))
        constant = (2.0 * math.sqrt(df_val) * beta_tail) / (
            (df_val - 1.0) * (beta_half_df**2)
        )
        term = (
            z * (2.0 * cdf_val - 1.0)
            + 2.0 * pdf_val * (df_val + z * z) / (df_val - 1.0)
            - constant
        )
    result = sigma_val * term
    if not math.isfinite(result):
        raise ModelingError("Computed CRPS is not finite")
    return max(0.0, float(result))
