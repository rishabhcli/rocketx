"""Regenerate ground_segment/common/schema.sql from research/13 section 3.4.

    python -m tools.extract_schema [path/to/13-contracts-and-schemas.md]
"""
from __future__ import annotations

import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parents[1]
DEFAULT_SRC = ROOT / "research" / "13-contracts-and-schemas.md"
OUT = ROOT / "ground_segment" / "common" / "schema.sql"
HEADER = """-- Bootstrap DDL: every CREATE TABLE / CREATE INDEX block of research/13 section 3.4, verbatim and in order.
-- Extracted by tools/extract_schema.py. Do not edit here: change research/13 and re-extract (log it in docs/CHANGES.md).
-- 59 tables. Portable across SQLite (WAL) and Postgres (research/13 section 3.1).

"""


def extract(src: pathlib.Path) -> str:
    text = src.read_text()
    start = text.index("### 3.4 DDL by owner")
    end = text.index("### 3.5 Single-writer map")
    blocks = re.findall(r"```sql\n(.*?)```", text[start:end], re.S)
    return HEADER + "\n\n".join(b.strip() for b in blocks) + "\n"


if __name__ == "__main__":
    src = pathlib.Path(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_SRC
    OUT.write_text(extract(src))
    print(f"wrote {OUT} ({len(re.findall(r'CREATE TABLE IF NOT EXISTS', OUT.read_text()))} tables)")
