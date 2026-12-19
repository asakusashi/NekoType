"""Independent sample check. Only the requested string is shaped, entirely offline."""
from __future__ import annotations

from collections import defaultdict

import uharfbuzz as hb


def _shape(raw: bytes, text: str, direction: str, features: dict[str, bool]) -> dict:
    font = hb.Font(hb.Face(raw))
    buf = hb.Buffer()
    buf.add_codepoints([ord(ch) for ch in text])
    buf.guess_segment_properties()
    buf.direction = "ttb" if direction == "vertical" else "ltr"
    buf.language = "zh-Hans"
    hb.shape(font, buf, features)
    rows = defaultdict(list)
    for info, pos in zip(buf.glyph_infos or [], buf.glyph_positions or []):
        rows[info.cluster].append((info.codepoint, pos.x_advance, pos.y_advance, pos.x_offset, pos.y_offset))
    return rows


def compare_line(before: bytes, after: bytes, text: str, direction: str, features: dict) -> dict:
    flags = {k: bool(features.get(k)) for k in ("liga", "dlig", "vpal", "vhal", "vkrn", "salt", "ss01")}
    flags["vert"] = flags["vrt2"] = direction == "vertical" and features.get("vert", True)
    if direction != "vertical":
        flags.update(vpal=False, vhal=False, vkrn=False)
    basic = {k: v if k in ("vert", "vrt2") else False for k, v in flags.items()}
    result = {}
    for label, opts in (("basic", basic), ("selected", flags)):
        old = _shape(before, text, direction, opts)
        new = _shape(after, text, direction, opts) if before is not after else old
        result[label] = list(dict.fromkeys(ch for i, ch in enumerate(text) if old.get(i) != new.get(i)))
    return result
