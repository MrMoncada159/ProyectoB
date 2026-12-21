"""Numeric exceptions for the pure core math library."""


class CoreMathError(Exception):
    """Base exception for numerical failures in core math."""


class DegenerateProbabilityError(CoreMathError):
    """Raised when effective win or loss probability is below numerical floor."""


class ConvergenceError(CoreMathError):
    """Raised when a numerical root-finding procedure fails to converge."""
