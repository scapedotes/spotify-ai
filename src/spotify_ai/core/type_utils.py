"""Shared type-coercion helpers used across the enrichment and DB layers."""

from typing import Any


def safe_float(val: Any, default: float = 0.0) -> float:
    """Safely convert value to float, returning default on invalid input."""
    if val is None:
        return default
    try:
        return float(val)
    except (ValueError, TypeError):
        return default


def safe_str(val: Any, default: str = "") -> str:
    """Safely convert value to string, returning default if val is None or empty/'none'."""
    if val is None:
        return default
    s = str(val).strip()
    return default if not s or s.lower() == "none" else s
