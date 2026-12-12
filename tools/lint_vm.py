"""G0: Space Race Python-subset VM lint (portal cookbook `lint_vm_source`) plus an ops estimator.

Thresholds by mode (research/10 §3): flight <= 3,000 ops/step (75% of the VM's 4,000);
site <= 1,800 ops/tick (75% of 2,400). The estimate is a static worst-path count of AST nodes,
with loops multiplied by their range length (16 when the length is not a literal), so it is
conservative relative to the VM's own mean.
"""
from __future__ import annotations

import ast
import json
import sys
from pathlib import Path

MAX_SOURCE_BYTES = 24_576
OPS_LIMIT = {"flight": 3_000, "site": 1_800}
MEM_LIMIT = {"flight": 65_536, "site": 16_384}
UNKNOWN_LOOP_ITERS = 16

FORBIDDEN_NODES = (
    ast.Lambda, ast.ClassDef, ast.Try, ast.With, ast.Global,
    ast.Nonlocal, ast.Delete, ast.Assert, ast.Yield, ast.YieldFrom,
)
FORBIDDEN_OPS = (ast.Is, ast.IsNot)
FORBIDDEN_AUG = (ast.FloorDiv, ast.Mod, ast.Pow)


def lint_vm_text(src: str, expected_entry: str, filename: str = "<source>") -> list[str]:
    """The portal cookbook linter, unchanged in substance, taking text instead of a path."""
    errs = []
    if len(src.encode("utf-8")) > MAX_SOURCE_BYTES:
        errs.append(f"Source exceeds 24,576 bytes ({len(src.encode('utf-8'))} B)")
    try:
        tree = ast.parse(src, filename=filename)
    except SyntaxError as exc:
        return errs + [f"Line {exc.lineno}: syntax error: {exc.msg}"]
    if not any(isinstance(n, ast.FunctionDef) and n.name == expected_entry for n in tree.body):
        errs.append(f"Missing top-level entry point: def {expected_entry}(telem, mem):")
    for node in ast.walk(tree):
        if isinstance(node, FORBIDDEN_NODES):
            errs.append(f"Line {node.lineno}: unsupported VM syntax {type(node).__name__}")
        elif isinstance(node, ast.Compare) and any(isinstance(op, FORBIDDEN_OPS) for op in node.ops):
            errs.append(f"Line {node.lineno}: use == None / != None instead of is / is not")
        elif isinstance(node, ast.AugAssign) and isinstance(node.op, FORBIDDEN_AUG):
            errs.append(f"Line {node.lineno}: augmented {type(node.op).__name__} not supported")
        elif isinstance(node, ast.Import) and any(a.name != "math" for a in node.names):
            errs.append(f"Line {node.lineno}: only 'import math' is permitted")
        elif isinstance(node, ast.ImportFrom):
            errs.append(f"Line {node.lineno}: 'from ... import' not permitted; use 'import math'")
        elif isinstance(node, ast.JoinedStr):
            errs.append(f"Line {node.lineno}: f-strings are not in the VM grammar")
    return errs


def lint_vm_source(path: Path, expected_entry: str) -> list[str]:
    return lint_vm_text(path.read_text(encoding="utf-8"), expected_entry, str(path))


# ---------------------------------------------------------------------------
# ops estimator
# ---------------------------------------------------------------------------
class _Estimator:
    def __init__(self, tree: ast.Module):
        self.funcs = {n.name: n for n in tree.body if isinstance(n, ast.FunctionDef)}
        self.stack: list[str] = []

    def expr(self, node: ast.AST | None) -> int:
        if node is None:
            return 0
        n = 1
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in self.funcs \
                and node.func.id not in self.stack:
            n += self.func(node.func.id)
        if isinstance(node, ast.IfExp):
            return n + self.expr(node.test) + max(self.expr(node.body), self.expr(node.orelse))
        for child in ast.iter_child_nodes(node):
            if isinstance(child, (ast.expr_context, ast.operator, ast.cmpop, ast.boolop, ast.unaryop)):
                continue
            n += self.expr(child)
        return n

    def body(self, stmts: list[ast.stmt]) -> int:
        return sum(self.stmt(s) for s in stmts)

    def stmt(self, s: ast.stmt) -> int:
        if isinstance(s, ast.If):
            return 1 + self.expr(s.test) + max(self.body(s.body), self.body(s.orelse))
        if isinstance(s, ast.For):
            iters = UNKNOWN_LOOP_ITERS
            it = s.iter
            if isinstance(it, ast.Call) and isinstance(it.func, ast.Name) and it.func.id == "range":
                args = [a.value if isinstance(a, ast.Constant) and isinstance(a.value, int) else None for a in it.args]
                if args and all(a is not None for a in args):
                    iters = len(range(*args))
            elif isinstance(it, (ast.List, ast.Tuple)):
                iters = len(it.elts)
            return 1 + self.expr(s.iter) + iters * (1 + self.body(s.body)) + self.body(s.orelse)
        if isinstance(s, ast.While):
            return 1 + UNKNOWN_LOOP_ITERS * (1 + self.expr(s.test) + self.body(s.body))
        if isinstance(s, (ast.FunctionDef, ast.Import)):
            return 0
        return 1 + sum(self.expr(c) for c in ast.iter_child_nodes(s) if isinstance(c, ast.expr))

    def func(self, name: str) -> int:
        self.stack.append(name)
        try:
            return self.body(self.funcs[name].body)
        finally:
            self.stack.pop()


def estimate_ops(src: str, entry: str) -> int:
    tree = ast.parse(src)
    est = _Estimator(tree)
    if entry not in est.funcs:
        return 0
    return est.func(entry)


def mem_bytes(mem: dict) -> int:
    """Approximate persistent-mem footprint (JSON size) for twin-side checks."""
    return len(json.dumps(mem, separators=(",", ":"), default=str).encode("utf-8"))


def g0_check(src: str, mode: str = "flight") -> dict:
    """G0 gate result: {passed, errors, ops_estimate, ops_limit, bytes}."""
    entry = "step" if mode == "flight" else "step_site"
    errors = lint_vm_text(src, entry)
    ops = 0
    if not any("syntax error" in e for e in errors):
        ops = estimate_ops(src, entry)
        if ops > OPS_LIMIT[mode]:
            errors.append(f"ops estimate {ops} > {OPS_LIMIT[mode]} per {'step' if mode == 'flight' else 'tick'} ({mode})")
    return {"passed": not errors, "errors": errors, "ops_estimate": ops, "ops_limit": OPS_LIMIT[mode],
            "bytes": len(src.encode("utf-8"))}


if __name__ == "__main__":
    p = Path(sys.argv[1])
    entry = sys.argv[2] if len(sys.argv) > 2 else "step"
    result = g0_check(p.read_text(encoding="utf-8"), "flight" if entry == "step" else "site")
    if result["errors"]:
        for msg in result["errors"]:
            print("VM LINT ERROR:", msg)
        sys.exit(1)
    print(f"OK: {p.as_posix()} passes Space Race Python-subset VM checks "
          f"(ops estimate {result['ops_estimate']} <= {result['ops_limit']}, {result['bytes']} B)")
