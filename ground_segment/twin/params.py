"""The ascent PARAMS contract (research/05 §3): keys, defaults, bounds, and rendering a program from them."""
from __future__ import annotations

import ast
import hashlib
import re
from pathlib import Path

BASE_ASCENT = Path(__file__).resolve().parents[2] / "flight_sw" / "ascent_param.py"

# key: (default, min, max)
ASCENT_PARAM_BOUNDS: dict[str, tuple[float, float, float]] = {
    "kick_alt": (1200.0, 300.0, 5000.0),
    "kick_pitch": (86.0, 80.0, 89.5),
    "turn_end_alt": (62000.0, 30000.0, 90000.0),
    "turn_exp": (0.75, 0.40, 1.20),
    "pitch_floor_s1": (18.0, 5.0, 35.0),
    "q_bucket_frac": (0.72, 0.50, 0.80),
    "q_bucket_throttle": (0.65, 0.32, 1.00),
    "s1_reserve_t": (0.0, 0.0, 30.0),
    "fairing_alt": (112000.0, 112000.0, 130000.0),
    "fairing_q_max": (50.0, 0.0, 100.0),
    "s2_vr_gain": (0.025, 0.005, 0.100),
    "s2_pitch_min": (-6.0, -15.0, 0.0),
    "s2_pitch_max": (35.0, 10.0, 60.0),
    "s2_target_alt": (220000.0, 160000.0, 400000.0),
    "seco_peri_m": (155000.0, 150000.0, 200000.0),
    "seco_ecc_max": (0.15, 0.02, 0.20),
}
DEFAULT_ASCENT_PARAMS = {k: v[0] for k, v in ASCENT_PARAM_BOUNDS.items()}

_PARAMS_BLOCK = re.compile(r"^PARAMS = \{.*?^\}\n", re.S | re.M)


class ParamError(ValueError):
    pass


def validate_params(params: dict) -> dict:
    """Full PARAMS dict (defaults filled) or ParamError naming the violated bound."""
    unknown = sorted(set(params) - set(ASCENT_PARAM_BOUNDS))
    if unknown:
        raise ParamError(f"unknown PARAMS keys: {unknown}")
    full = dict(DEFAULT_ASCENT_PARAMS)
    for k, v in params.items():
        _, lo, hi = ASCENT_PARAM_BOUNDS[k]
        if not isinstance(v, (int, float)) or isinstance(v, bool):
            raise ParamError(f"{k} must be a number")
        if not lo <= float(v) <= hi:
            raise ParamError(f"{k}={v} outside [{lo}, {hi}]")
        full[k] = float(v)
    return full


def read_params(source: str) -> dict:
    m = _PARAMS_BLOCK.search(source)
    if not m:
        raise ParamError("no top-level PARAMS = {...} block")
    return ast.literal_eval(m.group(0).split("=", 1)[1].strip())


def render_source(params: dict, base_source: str | None = None) -> str:
    """The base program with only its PARAMS block replaced (uploads differ only there)."""
    base = base_source if base_source is not None else BASE_ASCENT.read_text(encoding="utf-8")
    full = validate_params(params)
    block = "PARAMS = {\n" + "".join(f'    "{k}": {full[k]!r},\n' for k in ASCENT_PARAM_BOUNDS) + "}\n"
    if not _PARAMS_BLOCK.search(base):
        raise ParamError("base source has no PARAMS block")
    return _PARAMS_BLOCK.sub(lambda _: block, base, count=1)


def program_hash(source: str) -> str:
    return "sha256:" + hashlib.sha256(source.encode("utf-8")).hexdigest()
