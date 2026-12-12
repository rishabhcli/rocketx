"""Load a Python-subset flight program the way the onboard VM sees it (portal "Flight VM" §1).

The program gets only the VM builtins (abs, sqrt, sin, ..., clamp) and `import math`. Run model-written
source only inside a sandbox child (sweep.py uses spawned worker processes with an empty environment).
"""
from __future__ import annotations

import math

VM_MAX_COLLECTION = 256


def _clamp(x, lo, hi):
    return max(lo, min(hi, x))


def _vm_import(name, globals=None, locals=None, fromlist=(), level=0):
    if name != "math":
        raise ImportError(f"only 'import math' is permitted, not {name!r}")
    return math


VM_BUILTINS = {
    "abs": abs, "fabs": math.fabs, "sqrt": math.sqrt, "sin": math.sin, "cos": math.cos, "tan": math.tan,
    "asin": math.asin, "acos": math.acos, "atan": math.atan, "atan2": math.atan2, "hypot": math.hypot,
    "exp": math.exp, "log": math.log, "log10": math.log10, "pow": pow, "floor": math.floor, "ceil": math.ceil,
    "round": round, "radians": math.radians, "degrees": math.degrees, "clamp": _clamp, "min": min, "max": max,
    "sum": sum, "len": len, "int": int, "float": float, "bool": bool, "isnan": math.isnan, "isinf": math.isinf,
    "range": range, "True": True, "False": False, "None": None, "__import__": _vm_import,
}


class VmError(Exception):
    pass


def load_program(source: str, entry: str = "step"):
    """Compile `source` in a VM-only namespace and return its entry function."""
    namespace = {"__builtins__": dict(VM_BUILTINS), "__name__": "vm_program"}
    try:
        exec(compile(source, "<flight_program>", "exec"), namespace)
    except Exception as exc:  # compile or top-level error
        raise VmError(f"load: {type(exc).__name__}: {exc}") from exc
    fn = namespace.get(entry)
    if not callable(fn):
        raise VmError(f"missing entry point def {entry}(telem, mem)")
    return fn
