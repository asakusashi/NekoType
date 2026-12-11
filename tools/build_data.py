#!/usr/bin/env python3
"""
NekoType 离线 IDS 拆字表构建脚本（仅需在更新拆字表时运行）
咲良田的野猫汉化组制作

产出文件（写入 nekotype/data/）：
- ids_compact.tsv — 精简版 cjkvi-ids 汉字拆字表（支持 ⿰ / ⿱ 及常见结构）
"""

from __future__ import annotations

import argparse
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "nekotype" / "data"


def _clean_ids_expr(expr: str) -> str:
    return re.sub(r"\[[A-Z]+\]", "", expr).strip()


def _parse_binary_ids(expr: str) -> tuple[str, str, str] | None:
    if not expr or expr[0] not in ("⿰", "⿱"):
        return None
    op = expr[0]
    idc_arity = {
        "⿰": 2, "⿱": 2, "⿲": 3, "⿳": 3,
        "⿴": 2, "⿵": 2, "⿶": 2, "⿷": 2,
        "⿸": 2, "⿹": 2, "⿺": 2, "⿻": 2,
    }

    def consume(idx: int) -> tuple[str, int] | None:
        if idx >= len(expr):
            return None
        ch = expr[idx]
        if ch == "&":
            end = expr.find(";", idx)
            if end == -1:
                return None
            return expr[idx : end + 1], end + 1
        if ch in idc_arity:
            need = idc_arity[ch]
            cur = idx + 1
            for _ in range(need):
                sub = consume(cur)
                if sub is None:
                    return None
                _, cur = sub
            return expr[idx:cur], cur
        return ch, idx + 1

    first = consume(1)
    if not first:
        return None
    part_a, nxt = first
    second = consume(nxt)
    if not second:
        return None
    part_b, end = second
    if end != len(expr):
        return None
    return op, part_a, part_b


def build_ids(ids_src: Path, out_path: Path) -> None:
    rows: list[str] = []
    kept = 0
    binary_count = 0
    with ids_src.open("r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) < 3:
                continue
            ch = parts[1]
            if len(ch) != 1:
                continue
            cp = ord(ch)
            if not (
                0x3400 <= cp <= 0x4DBF
                or 0x4E00 <= cp <= 0x9FFF
                or 0xF900 <= cp <= 0xFAFF
            ):
                continue
            raw_exprs = parts[2:]
            best_exprs: list[str] = []
            seen: set[str] = set()
            for raw in raw_exprs:
                clean = _clean_ids_expr(raw)
                if not clean or clean == ch or clean in seen:
                    continue
                seen.add(clean)
                best_exprs.append(clean)
            if not best_exprs:
                continue

            def score(e: str) -> tuple[int, int, int]:
                parsed = _parse_binary_ids(e)
                is_bin = 0 if parsed else 1
                has_ent = 1 if "&" in e else 0
                is_simple = 0 if (parsed and len(parsed[1]) == 1 and len(parsed[2]) == 1) else 1
                return (is_bin, has_ent, is_simple)

            best_exprs.sort(key=score)
            top = best_exprs[:2]
            if _parse_binary_ids(top[0]):
                binary_count += 1
            rows.append(f"{ch}\t{'|'.join(top)}")
            kept += 1

    header = "# Compact CJKVI/CHISE IDS table (BMP CJK + Ext-A + Compat)\n"
    out_path.write_text(header + "\n".join(rows) + "\n", encoding="utf-8")
    size_kb = out_path.stat().st_size / 1024
    print(f"Wrote IDS: {out_path} ({kept} chars, {binary_count} binary ⿰/⿱, {size_kb:.1f} KB)")


def main() -> None:
    parser = argparse.ArgumentParser(description="Build offline IDS table for NekoType")
    parser.add_argument(
        "--ids-src",
        required=True,
        help="Path to cjkvi-ids ids.txt",
    )
    args = parser.parse_args()
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    build_ids(Path(args.ids_src), DATA_DIR / "ids_compact.tsv")


if __name__ == "__main__":
    main()
