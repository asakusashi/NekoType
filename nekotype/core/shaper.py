"""
uharfbuzz 真实 OpenType 排版引擎与自动对比图 SVG 生成器（shaper）
- 真实调用 HarfBuzz 执行 ss01 / dlig / vert / vpal / vhal / vkrn
- 支持竖排（ttb，多列自右向左，与日漫 / PS 竖排一致）和横排（ltr）
- 返回前端高精度矢量 SVG 渲染数据（每字轮廓、字身框、中线、使用的字形名）
- 生成可直接保存/打印的「修改前后自动测试对比图」SVG
"""

from __future__ import annotations

from html import escape
from typing import Any

import uharfbuzz as hb
from fontTools.pens.svgPathPen import SVGPathPen
from fontTools.ttLib import TTFont

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_VERSION


def _glyph_svg_d(hb_font: hb.Font, gid: int) -> str:
    """用 uharfbuzz draw_glyph 极速提取任意 GID 的 SVG path（Y 向上坐标）。"""
    cmds: list[str] = []

    def move_to(x: float, y: float, _state: Any) -> None:
        cmds.append(f"M{x:.1f} {y:.1f}")

    def line_to(x: float, y: float, _state: Any) -> None:
        cmds.append(f"L{x:.1f} {y:.1f}")

    def quad_to(cx: float, cy: float, x: float, y: float, _state: Any) -> None:
        cmds.append(f"Q{cx:.1f} {cy:.1f} {x:.1f} {y:.1f}")

    def cubic_to(c1x: float, c1y: float, c2x: float, c2y: float, x: float, y: float, _state: Any) -> None:
        cmds.append(f"C{c1x:.1f} {c1y:.1f} {c2x:.1f} {c2y:.1f} {x:.1f} {y:.1f}")

    def close_path(_state: Any) -> None:
        cmds.append("Z")

    funcs = hb.DrawFuncs()
    funcs.set_move_to_func(move_to)
    funcs.set_line_to_func(line_to)
    funcs.set_quadratic_to_func(quad_to)
    funcs.set_cubic_to_func(cubic_to)
    funcs.set_close_path_func(close_path)
    hb_font.draw_glyph(gid, funcs)
    return "".join(cmds)


def _fallback_svg_d(tt_font: TTFont, gname: str) -> str:
    gs = tt_font.getGlyphSet()
    if gname not in gs:
        return ""
    pen = SVGPathPen(gs)
    gs[gname].draw(pen)
    return pen.getCommands()


def shape_text_svg_data(
    font_bytes: bytes,
    glyph_order: list[str],
    upem: int,
    vert_origin_y: float,
    text: str,
    direction: str = "ttb",
    features: dict[str, bool] | None = None,
    line_pitch_ratio: float = 1.48,
) -> dict[str, Any]:
    """
    使用 uharfbuzz 真实排版多行/多列文本，输出 SVG 坐标（Y 向下，原点在画布左上角）。
    """
    blob = hb.Blob(font_bytes)
    face = hb.Face(blob)
    hb_font = hb.Font(face)
    hb_font.scale = (upem, upem)
    has_vmtx = len(face.reference_table("vmtx")) > 0

    feat_dict: dict[str, bool] = {}
    if features:
        for k, v in features.items():
            feat_dict[str(k)] = bool(v)
    if direction == "ttb":
        feat_dict.setdefault("vert", True)

    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    if not lines:
        lines = [""]

    pitch = upem * line_pitch_ratio
    pad = upem * 0.45
    d_cache: dict[int, str] = {}
    glyphs_out: list[dict[str, Any]] = []
    boxes_out: list[dict[str, Any]] = []
    guides_out: list[dict[str, float]] = []
    collapsed_count = 0

    def get_d(gid: int) -> str:
        if gid not in d_cache:
            d_cache[gid] = _glyph_svg_d(hb_font, gid)
        return d_cache[gid]

    if direction == "ttb":
        # 竖排：第一行在最右侧，后续列依次向左排列
        num_cols = len(lines)
        total_w = pad * 2 + (num_cols - 1) * pitch + upem
        max_col_len = float(upem)

        for col_idx, line in enumerate(lines):
            # 当前列格子左上角 X，竖排中线在 col_left + upem/2
            col_left = pad + (num_cols - 1 - col_idx) * pitch
            col_mid_x = col_left + upem * 0.5
            cursor_y = pad  # SVG 向下坐标：当前格子的竖排原点 Y（即格顶）

            buf = hb.Buffer()
            buf.add_str(line)
            buf.direction = "ttb"
            buf.script = "Hani"
            buf.language = "ja"
            hb.shape(hb_font, buf, feat_dict)

            col_bottom = pad + float(upem)
            infos = buf.glyph_infos
            positions = buf.glyph_positions
            for info, pos in zip(infos, positions):
                gid = info.codepoint
                gname = glyph_order[gid] if gid < len(glyph_order) else f"gid{gid}"
                # HarfBuzz 竖排：
                # get_glyph_v_origin(gid) 返回 (ox, oy)，使字体坐标 (x, y) 映射到相对竖排原点的 (x - ox, y - oy)
                # 而 pos.x_offset / pos.y_offset 是字体 Y 向上偏移；pos.y_advance 为负值（向下前进）
                try:
                    ox, oy = hb_font.get_glyph_v_origin(gid)
                except Exception:
                    ox, oy = upem * 0.5, vert_origin_y

                raw_adv = abs(pos.y_advance)
                is_collapsed = bool(has_vmtx and raw_adv < upem * 0.15)
                if is_collapsed:
                    collapsed_count += 1
                # 若字体存在 vmtx 但该字形 advanceHeight 为 0，保留真实 0 步进以暴露竖排重叠问题
                adv_h = raw_adv if has_vmtx else (raw_adv if raw_adv != 0 else float(upem))
                box_h = adv_h if adv_h > upem * 0.05 else float(upem)

                # SVG 渲染变换：先把字体点 (fx, fy) 转到相对 (ox, oy)，加上 HarfBuzz offset，再翻转 Y 轴
                tx = col_mid_x + pos.x_offset - ox
                ty = cursor_y - pos.y_offset + oy

                d = get_d(gid)
                glyphs_out.append({
                    "gid": gid,
                    "name": gname,
                    "cluster": info.cluster,
                    "tx": round(tx, 1),
                    "ty": round(ty, 1),
                    "d": d,
                    "is_notdef": gid == 0,
                })
                boxes_out.append({
                    "x": round(col_left, 1),
                    "y": round(cursor_y, 1),
                    "w": round(float(upem), 1),
                    "h": round(float(box_h), 1),
                    "collapsed": is_collapsed,
                })
                col_bottom = max(col_bottom, cursor_y + box_h)
                cursor_y += adv_h

            col_len = max(float(upem), col_bottom - pad)
            if col_len > max_col_len:
                max_col_len = col_len
            guides_out.append({
                "x1": round(col_mid_x, 1),
                "y1": round(pad - upem * 0.12, 1),
                "x2": round(col_mid_x, 1),
                "y2": round(pad + col_len + upem * 0.12, 1),
            })

        total_h = pad * 2 + max_col_len
    else:
        # 横排：自上而下，自左向右
        num_rows = len(lines)
        total_h = pad * 2 + (num_rows - 1) * pitch + upem
        max_row_len = float(upem)
        em_top = vert_origin_y
        mid_offset = upem * 0.5

        for row_idx, line in enumerate(lines):
            row_top = pad + row_idx * pitch
            baseline_y = row_top + em_top
            cursor_x = pad

            buf = hb.Buffer()
            buf.add_str(line)
            buf.direction = "ltr"
            buf.script = "Hani"
            buf.language = "ja"
            hb.shape(hb_font, buf, feat_dict)

            for info, pos in zip(buf.glyph_infos, buf.glyph_positions):
                gid = info.codepoint
                gname = glyph_order[gid] if gid < len(glyph_order) else f"gid{gid}"
                adv_w = pos.x_advance if pos.x_advance > 0 else float(upem)
                tx = cursor_x + pos.x_offset
                ty = baseline_y - pos.y_offset
                glyphs_out.append({
                    "gid": gid,
                    "name": gname,
                    "cluster": info.cluster,
                    "tx": round(tx, 1),
                    "ty": round(ty, 1),
                    "d": get_d(gid),
                    "is_notdef": gid == 0,
                })
                boxes_out.append({
                    "x": round(cursor_x, 1),
                    "y": round(row_top, 1),
                    "w": round(float(adv_w), 1),
                    "h": round(float(upem), 1),
                })
                cursor_x += adv_w

            row_len = max(float(upem), cursor_x - pad)
            if row_len > max_row_len:
                max_row_len = row_len
            guides_out.append({
                "x1": round(pad - upem * 0.12, 1),
                "y1": round(row_top + mid_offset, 1),
                "x2": round(pad + row_len + upem * 0.12, 1),
                "y2": round(row_top + mid_offset, 1),
            })

        total_w = pad * 2 + max_row_len

    return {
        "direction": direction,
        "upem": upem,
        "width": round(total_w, 1),
        "height": round(total_h, 1),
        "glyphs": glyphs_out,
        "boxes": boxes_out,
        "guides": guides_out,
        "collapsed_count": collapsed_count,
    }


def _render_shaped_group(shaped: dict[str, Any], offset_x: float, offset_y: float, scale: float, ink_color: str = "#1c1917") -> str:
    parts = [f'<g transform="translate({offset_x:.1f},{offset_y:.1f}) scale({scale:.5f})">']
    for b in shaped["boxes"]:
        stroke_col = "#c94a38" if b.get("collapsed") else "#d6d3d1"
        parts.append(
            f'<rect x="{b["x"]}" y="{b["y"]}" width="{b["w"]}" height="{b["h"]}" '
            f'fill="none" stroke="{stroke_col}" stroke-width="{1.0/scale:.1f}" stroke-dasharray="{3.0/scale:.1f} {2.0/scale:.1f}"/>'
        )
    for g in shaped["guides"]:
        parts.append(
            f'<line x1="{g["x1"]}" y1="{g["y1"]}" x2="{g["x2"]}" y2="{g["y2"]}" '
            f'stroke="#f59e0b" stroke-opacity="0.45" stroke-width="{1.0/scale:.1f}"/>'
        )
    for gl in shaped["glyphs"]:
        if not gl["d"]:
            continue
        col = "#dc2626" if gl["is_notdef"] else ink_color
        parts.append(f'<path d="{gl["d"]}" transform="translate({gl["tx"]},{gl["ty"]}) scale(1,-1)" fill="{col}"/>')
    parts.append("</g>")
    return "\n".join(parts)


def build_comparison_sheet_svg(
    orig_bytes: bytes,
    orig_order: list[str],
    mod_bytes: bytes,
    mod_order: list[str],
    upem: int,
    vert_origin_y: float,
    font_title: str,
    profile_label: str,
    direction: str = "ttb",
    stitched_chars: list[str] | None = None,
    features: dict[str, bool] | None = None,
) -> str:
    """
    生成一张可直接下载/归档的修改前后对比图 SVG（含全部标点、！？连字、长线波浪与拼字结果）。
    """
    stitched_str = "".join(stitched_chars or [])
    if direction == "ttb":
        lines = [
            "「等等！你是说真的吗！？」",
            "『啊、嗯……大概吧。』",
            "（不可能——绝对不行！！）",
            "真的假的！！！　不会吧！！？",
            "哇！！！！　住手！！！！！",
            "好困〜〜　一・二：三；四",
            "“引号测试”　ぁぃっゃゅょ",
        ]
        if stitched_str:
            lines.append(f"拼字补字：{stitched_str[:12]}")
    else:
        lines = [
            "「等等！你是说真的吗！？」『啊、嗯……大概吧。』",
            "（不可能——绝对不行！！）《书名》【注释】〔说明〕",
            "！！ ！？ ？！ ？？ ！！！ ！！？ ？！！ ！！！！ ！！！！！",
            "好困〜〜  一・二：三；四  “引号”  ぁぃっゃゅょ",
        ]
        if stitched_str:
            lines.append(f"拼字补字：{stitched_str[:24]}")

    sample = "\n".join(lines)
    orig_feats = dict(features or {})
    mod_feats = dict(features or {})

    s_orig = shape_text_svg_data(orig_bytes, orig_order, upem, 0.88 * upem, sample, direction, orig_feats, 1.38)
    s_mod = shape_text_svg_data(mod_bytes, mod_order, upem, vert_origin_y, sample, direction, mod_feats, 1.38)

    cell_px = 36.0 if direction == "ttb" else 30.0
    scale = cell_px / float(upem)
    w_orig = s_orig["width"] * scale
    h_orig = s_orig["height"] * scale
    w_mod = s_mod["width"] * scale
    h_mod = s_mod["height"] * scale

    header_h = 74.0
    footer_h = 38.0
    panel_pad = 24.0
    gap = 28.0

    if direction == "ttb":
        panel_w = max(w_orig, w_mod, 360.0) + panel_pad * 2
        panel_h = max(h_orig, h_mod, 360.0) + 46.0
        canvas_w = panel_pad * 2 + panel_w * 2 + gap
        canvas_h = header_h + panel_h + footer_h + 24.0
        p1_x, p1_y = panel_pad, header_h + 8.0
        p2_x, p2_y = panel_pad + panel_w + gap, header_h + 8.0
    else:
        panel_w = max(w_orig, w_mod, 680.0) + panel_pad * 2
        panel_h1 = h_orig + 46.0
        panel_h2 = h_mod + 46.0
        canvas_w = panel_pad * 2 + panel_w
        canvas_h = header_h + panel_h1 + gap + panel_h2 + footer_h + 24.0
        p1_x, p1_y = panel_pad, header_h + 8.0
        p2_x, p2_y = panel_pad, header_h + 8.0 + panel_h1 + gap

    dir_label = "竖排对比（Vertical）" if direction == "ttb" else "横排对比（Horizontal）"
    svg = [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{canvas_w:.0f}" height="{canvas_h:.0f}" viewBox="0 0 {canvas_w:.0f} {canvas_h:.0f}">',
        '<rect width="100%" height="100%" fill="#f7f4ee"/>',
        f'<text x="{panel_pad}" y="36" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="20" font-weight="700" fill="#1c1917">{escape(font_title)} · {dir_label}</text>',
        f'<text x="{panel_pad}" y="58" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="12" fill="#57534e">规则：{escape(profile_label)}　|　橙线：字身中线　|　虚框：真实 HarfBuzz 排版步进</text>',
        # 原字体面板
        f'<rect x="{p1_x}" y="{p1_y}" width="{panel_w}" height="{(panel_h if direction=="ttb" else panel_h1):.1f}" rx="12" fill="#ffffff" stroke="#e7e5e4"/>',
        f'<text x="{p1_x + 18}" y="{p1_y + 26}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="13" font-weight="600" fill="#78716c">修改前 · 原字体</text>',
        _render_shaped_group(s_orig, p1_x + 12, p1_y + 34, scale, "#292524"),
        # 修改后面板
        f'<rect x="{p2_x}" y="{p2_y}" width="{panel_w}" height="{(panel_h if direction=="ttb" else panel_h2):.1f}" rx="12" fill="#ffffff" stroke="#c2410c" stroke-width="1.5"/>',
        f'<text x="{p2_x + 18}" y="{p2_y + 26}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="13" font-weight="600" fill="#c2410c">修改后 · 整修结果（vert / dlig / vpal / vkrn）</text>',
        _render_shaped_group(s_mod, p2_x + 12, p2_y + 34, scale, "#1c1917"),
        # 页脚署名
        f'<text x="{panel_pad}" y="{canvas_h - 14}" font-family="PingFang SC, Microsoft YaHei, sans-serif" font-size="11" fill="#78716c">{APP_NAME}（{APP_EN_NAME} v{APP_VERSION}）· {APP_CREDIT}</text>',
        "</svg>",
    ]
    return "\n".join(svg)
