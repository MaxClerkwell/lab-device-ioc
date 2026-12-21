"""Unit parser: lets profiles use ``500 mV``, ``1 us``, ``10 kHz`` instead of plain numbers."""

from __future__ import annotations

import math
import re
from typing import Any

_PREFIX = {"": 1.0, "p": 1e-12, "n": 1e-9, "u": 1e-6, "µ": 1e-6, "μ": 1e-6, "m": 1e-3,
           "k": 1e3, "K": 1e3, "M": 1e6, "G": 1e9}
_NUM = r"[-+]?(?:\d+\.?\d*|\.\d+)(?:[eE][-+]?\d+)?"
_RE = re.compile(rf"^\s*({_NUM})\s*([a-zA-Zµμ]*)\s*$")


def parse_quantity(value: Any, unit: str, field: str = "value") -> float:
    """Convert a number or text with an SI prefix to the base unit ``unit``.

    ``parse_quantity("500 mV", "V") == 0.5``; ``parse_quantity("1 us", "s") == 1e-6``.
    A plain number is already taken to be in the base unit.
    """
    if isinstance(value, bool):
        raise ValueError(f"{field}: a boolean is not a number")
    if isinstance(value, (int, float)):
        out = float(value)
    elif isinstance(value, str):
        m = _RE.match(value)
        if not m:
            raise ValueError(f"{field}: {value!r} is not a number with unit (expected e.g. '500 mV')")
        num, suffix = float(m.group(1)), m.group(2)
        if suffix == "":
            out = num
        elif suffix.lower().endswith(unit.lower()) and len(suffix) >= len(unit):
            prefix = suffix[: len(suffix) - len(unit)]
            if prefix not in _PREFIX:
                raise ValueError(f"{field}: unknown prefix {prefix!r} in {value!r}")
            out = num * _PREFIX[prefix]
        else:
            raise ValueError(f"{field}: unit {suffix!r} does not fit, expected {unit!r}")
    else:
        raise ValueError(f"{field}: {value!r} is not a number")
    if not math.isfinite(out):
        raise ValueError(f"{field}: value must be finite")
    return out
