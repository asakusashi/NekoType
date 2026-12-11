"""
内置演示用示例字体（demo_font）
完全在内存中通过 fontTools.fontBuilder 即时生成标准 TTF（不向仓库提交任何 .ttf 文件），
用于新手点击「试一试示例字体」时直接体验：扫描台词缺字 → 4×4 选候选 → 微调 → 导出自检。
"""

from __future__ import annotations

import io
from functools import lru_cache

from fontTools.fontBuilder import FontBuilder
from fontTools.pens.ttGlyphPen import TTGlyphPen


def _draw_rect(pen: TTGlyphPen, x0: int, y0: int, x1: int, y1: int) -> None:
    """绘制顺时针外框矩形（TrueType AreaPen < 0）。"""
    pen.moveTo((x0, y0))
    pen.lineTo((x0, y1))
    pen.lineTo((x1, y1))
    pen.lineTo((x1, y0))
    pen.closePath()


def _draw_hollow_rect(pen: TTGlyphPen, x0: int, y0: int, x1: int, y1: int, t: int = 58) -> None:
    """绘制顺时针外框 + 逆时针内孔。"""
    _draw_rect(pen, x0, y0, x1, y1)
    if x1 - x0 > t * 2 + 20 and y1 - y0 > t * 2 + 20:
        # 内孔逆时针
        ix0, iy0, ix1, iy1 = x0 + t, y0 + t, x1 - t, y1 - t
        pen.moveTo((ix0, iy0))
        pen.lineTo((ix1, iy0))
        pen.lineTo((ix1, iy1))
        pen.lineTo((ix0, iy1))
        pen.closePath()


def _draw_lr_glyph(
    left_style: str,
    right_style: str,
) -> tuple[object, int, int]:
    """用几何偏旁拼出左右结构示例字形，保证偏旁分离干净且具识别度。"""
    pen = TTGlyphPen(None)

    def draw_part(style: str, x0: int, y0: int, x1: int, y1: int) -> None:
        w = x1 - x0
        h = y1 - y0
        t = 52
        if style == "kou":
            _draw_hollow_rect(pen, x0, y0 + 140, x1, y1 - 140, t=54)
        elif style == "ri":
            _draw_hollow_rect(pen, x0, y0 + 40, x1, y1 - 40, t=52)
            ym = (y0 + y1) // 2
            _draw_rect(pen, x0 + t, ym - 24, x1 - t, ym + 24)
        elif style == "mu":
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 28, y0, cx + 28, y1)
            _draw_rect(pen, x0, y1 - 180, x1, y1 - 122)
            _draw_rect(pen, x0 + 20, y0 + 80, cx - 20, y0 + 240)
            _draw_rect(pen, cx + 20, y0 + 80, x1 - 20, y0 + 240)
        elif style == "nv":
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 28, y0 + 80, cx + 28, y1)
            _draw_rect(pen, x0, y1 - 260, x1, y1 - 204)
            _draw_rect(pen, x0 + 20, y0, x1 - 20, y0 + 58)
        elif style == "shui":
            for i, yy in enumerate((y1 - 90, y1 - 290, y0 + 60)):
                _draw_rect(pen, x0 + 20, yy, x0 + 130, yy + 74)
        elif style == "ren":
            _draw_rect(pen, x0 + 40, y0, x0 + 115, y1 - 180)
            _draw_rect(pen, x0 + 10, y1 - 220, x1 - 10, y1 - 140)
        elif style == "yan":
            _draw_rect(pen, x0 + 60, y1 - 110, x1 - 60, y1 - 40)
            _draw_rect(pen, x0, y1 - 230, x1, y1 - 175)
            _draw_hollow_rect(pen, x0 + 20, y0 + 10, x1 - 20, y0 + 250, t=46)
        elif style == "ma":
            _draw_rect(pen, x0 + 20, y1 - 60, x1 - 20, y1)
            _draw_rect(pen, x0 + 20, y0 + 220, x0 + 80, y1)
            _draw_rect(pen, x0 + 20, y0 + 220, x1 - 20, y0 + 280)
            _draw_rect(pen, x1 - 80, y0, x1 - 20, y0 + 280)
            _draw_rect(pen, x0, y0, x1 - 120, y0 + 58)
        elif style == "yue":
            _draw_rect(pen, x0 + 10, y0, x0 + 70, y1)
            _draw_rect(pen, x1 - 70, y0, x1 - 10, y1)
            _draw_rect(pen, x0 + 10, y1 - 60, x1 - 10, y1)
            _draw_rect(pen, x0 + 70, y0 + 360, x1 - 70, y0 + 415)
            _draw_rect(pen, x0 + 70, y0 + 190, x1 - 70, y0 + 245)
        elif style == "zi":
            _draw_rect(pen, x0 + 10, y1 - 62, x1 - 10, y1)
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 30, y0, cx + 30, y1 - 62)
            _draw_rect(pen, x0, y0 + 280, x1, y0 + 336)
        elif style == "ma_part":
            _draw_rect(pen, x0, y1 - 58, x1, y1)
            _draw_rect(pen, x0, y0 + 20, x0 + 58, y1)
            _draw_rect(pen, x1 - 58, y0 + 20, x1, y1)
            _draw_rect(pen, x0 + 58, y0 + 240, x1 - 58, y0 + 296)
            _draw_rect(pen, x0 + 58, y0 + 20, x1 - 58, y0 + 76)
        else:
            _draw_hollow_rect(pen, x0, y0, x1, y1, t=54)

    draw_part(left_style, 85, -20, 395, 760)
    draw_part(right_style, 465, -20, 915, 760)
    return pen.glyph(), 85, 760


def _draw_tb_glyph(top_style: str, bottom_style: str) -> tuple[object, int, int]:
    """用几何偏旁拼出上下结构示例字形。"""
    pen = TTGlyphPen(None)

    def draw_band(style: str, x0: int, y0: int, x1: int, y1: int) -> None:
        if style == "cao":
            _draw_rect(pen, x0, y0 + 60, x1, y0 + 120)
            _draw_rect(pen, x0 + 140, y0, x0 + 205, y1)
            _draw_rect(pen, x1 - 205, y0, x1 - 140, y1)
        elif style == "ri":
            _draw_hollow_rect(pen, x0 + 80, y0, x1 - 80, y1, t=48)
            ym = (y0 + y1) // 2
            _draw_rect(pen, x0 + 128, ym - 22, x1 - 128, ym + 22)
        elif style == "bao":
            _draw_rect(pen, (x0 + x1) // 2 - 35, y1 - 65, (x0 + x1) // 2 + 35, y1)
            _draw_rect(pen, x0, y1 - 130, x1, y1 - 70)
            _draw_rect(pen, x0, y0 + 10, x0 + 62, y1 - 70)
            _draw_rect(pen, x1 - 62, y0 + 10, x1, y1 - 70)
        elif style == "ming":
            _draw_hollow_rect(pen, x0 + 30, y0, (x0 + x1) // 2 - 30, y1, t=48)
            _draw_hollow_rect(pen, (x0 + x1) // 2 + 30, y0, x1 - 30, y1, t=48)
        elif style == "hua":
            _draw_rect(pen, x0 + 40, y0, x0 + 110, y1)
            _draw_rect(pen, x1 - 180, y0, x1 - 110, y1)
            _draw_rect(pen, x1 - 180, y0, x1 - 20, y0 + 60)
        elif style == "shi":
            _draw_rect(pen, x0 + 20, y0 + 140, x1 - 20, y0 + 200)
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 32, y0, cx + 32, y1)
        elif style == "zi":
            _draw_rect(pen, x0 + 90, y1 - 60, x1 - 90, y1)
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 32, y0, cx + 32, y1 - 60)
            _draw_rect(pen, x0 + 30, y0 + 140, x1 - 30, y0 + 195)
        elif style == "sheng":
            _draw_rect(pen, x0 + 40, y1 - 60, x1 - 40, y1)
            _draw_rect(pen, x0 + 60, (y0 + y1) // 2 - 25, x1 - 60, (y0 + y1) // 2 + 25)
            _draw_rect(pen, x0, y0, x1, y0 + 58)
            cx = (x0 + x1) // 2
            _draw_rect(pen, cx - 32, y0, cx + 32, y1 + 20)
        else:
            _draw_hollow_rect(pen, x0 + 40, y0, x1 - 40, y1, t=50)

    draw_band(top_style, 110, 440, 890, 760)
    draw_band(bottom_style, 110, -20, 890, 360)
    return pen.glyph(), 110, 760


def _draw_simple_box(style: str) -> tuple[object, int, int]:
    pen = TTGlyphPen(None)
    if style == "space":
        return pen.glyph(), 0, 0
    if style == "notdef":
        _draw_hollow_rect(pen, 100, 0, 600, 750, t=50)
        return pen.glyph(), 100, 750
    if style == "exclam":
        _draw_rect(pen, 455, 190, 545, 760)
        _draw_rect(pen, 455, 10, 545, 110)
        return pen.glyph(), 455, 760
    if style == "question":
        _draw_rect(pen, 340, 640, 660, 740)
        _draw_rect(pen, 580, 390, 660, 740)
        _draw_rect(pen, 455, 190, 545, 450)
        _draw_rect(pen, 455, 10, 545, 110)
        return pen.glyph(), 340, 740
    if style == "period":
        _draw_hollow_rect(pen, 140, 10, 320, 190, t=44)
        return pen.glyph(), 140, 190
    if style == "comma":
        _draw_rect(pen, 150, 20, 260, 220)
        return pen.glyph(), 150, 220
    if style == "quote_l":
        _draw_rect(pen, 500, 380, 860, 460)
        _draw_rect(pen, 500, 40, 580, 460)
        return pen.glyph(), 500, 460
    if style == "quote_r":
        _draw_rect(pen, 140, 280, 500, 360)
        _draw_rect(pen, 420, 280, 500, 700)
        return pen.glyph(), 420, 700
    _draw_hollow_rect(pen, 130, -10, 870, 750, t=56)
    _draw_rect(pen, 300, 340, 700, 410)
    return pen.glyph(), 130, 750


@lru_cache(maxsize=1)
def get_demo_font_bytes() -> bytes:
    """构建并返回内置示例 TTF 字节流（缺少 嘛/姐/妹/萌/森/晴 等字供演示拼字）。"""
    upem = 1000
    glyph_specs: list[tuple[str, int | None, object, int, int, int]] = [
        (".notdef", None, *_draw_simple_box("notdef"), 700),
        ("space", 0x0020, *_draw_simple_box("space"), 500),
        ("uniFF01", 0xFF01, *_draw_simple_box("exclam"), 1000),
        ("uniFF1F", 0xFF1F, *_draw_simple_box("question"), 1000),
        ("uni3002", 0x3002, *_draw_simple_box("period"), 1000),
        ("uniFF0C", 0xFF0C, *_draw_simple_box("comma"), 1000),
        ("uni300C", 0x300C, *_draw_simple_box("quote_l"), 1000),
        ("uni300D", 0x300D, *_draw_simple_box("quote_r"), 1000),
        # 常用台词底字与来源字（左右结构）
        ("uni5417", ord("吗"), *_draw_lr_glyph("kou", "ma"), 1000),
        ("uni5988", ord("妈"), *_draw_lr_glyph("nv", "ma"), 1000),
        ("uni597D", ord("好"), *_draw_lr_glyph("nv", "zi"), 1000),
        ("uni5403", ord("吃"), *_draw_lr_glyph("kou", "box"), 1000),
        ("uni54C8", ord("哈"), *_draw_lr_glyph("kou", "box"), 1000),
        ("uni660E", ord("明"), *_draw_lr_glyph("ri", "yue"), 1000),
        ("uni65F6", ord("时"), *_draw_lr_glyph("ri", "box"), 1000),
        ("uni6797", ord("林"), *_draw_lr_glyph("mu", "mu"), 1000),
        ("uni4F11", ord("休"), *_draw_lr_glyph("ren", "mu"), 1000),
        ("uni4ED6", ord("他"), *_draw_lr_glyph("ren", "box"), 1000),
        ("uni4F60", ord("你"), *_draw_lr_glyph("ren", "box"), 1000),
        ("uni6C34", ord("水"), *_draw_lr_glyph("shui", "box"), 1000),
        ("uni6CB3", ord("河"), *_draw_lr_glyph("shui", "kou"), 1000),
        ("uni8BDD", ord("话"), *_draw_lr_glyph("yan", "box"), 1000),
        ("uni8BF4", ord("说"), *_draw_lr_glyph("yan", "box"), 1000),
        ("uni9EBB", ord("麻"), *_draw_lr_glyph("box", "mu"), 1000),
        ("uni4E14", ord("且"), *_draw_simple_box("box"), 1000),
        ("uni672A", ord("未"), *_draw_simple_box("box"), 1000),
        ("uni6708", ord("月"), *_draw_lr_glyph("yue", "yue"), 1000),
        ("uni65E5", ord("日"), *_draw_lr_glyph("ri", "ri"), 1000),
        # 上下结构来源字
        ("uni82B1", ord("花"), *_draw_tb_glyph("cao", "hua"), 1000),
        ("uni8349", ord("草"), *_draw_tb_glyph("cao", "shi"), 1000),
        ("uni5B57", ord("字"), *_draw_tb_glyph("bao", "zi"), 1000),
        ("uni65E9", ord("早"), *_draw_tb_glyph("ri", "shi"), 1000),
        ("uni661F", ord("星"), *_draw_tb_glyph("ri", "sheng"), 1000),
        ("uni9752", ord("青"), *_draw_tb_glyph("sheng", "yue"), 1000),
        # 高频普通字
        ("uni6211", ord("我"), *_draw_simple_box("box"), 1000),
        ("uni662F", ord("是"), *_draw_tb_glyph("ri", "box"), 1000),
        ("uni4E86", ord("了"), *_draw_simple_box("box"), 1000),
        ("uni7684", ord("的"), *_draw_lr_glyph("ri", "box"), 1000),
        ("uni4E0D", ord("不"), *_draw_simple_box("box"), 1000),
        ("uni5728", ord("在"), *_draw_simple_box("box"), 1000),
    ]

    glyph_order = [g[0] for g in glyph_specs]
    glyf_map = {g[0]: g[2] for g in glyph_specs}
    hmtx_map = {g[0]: (g[5], g[3]) for g in glyph_specs}
    vmtx_map = {g[0]: (upem, max(0, int(round(0.88 * upem - g[4])))) for g in glyph_specs}
    cmap_map = {g[1]: g[0] for g in glyph_specs if g[1] is not None}

    fb = FontBuilder(upem, isTTF=True)
    fb.setupGlyphOrder(glyph_order)
    fb.setupCharacterMap(cmap_map)
    fb.setupGlyf(glyf_map)
    fb.setupHorizontalMetrics(hmtx_map)
    fb.setupHorizontalHeader(ascent=880, descent=-120)
    fb.setupVerticalMetrics(vmtx_map)
    fb.setupVerticalHeader()
    fb.setupNameTable({
        "familyName": "NekoType Demo",
        "styleName": "Regular",
    })
    fb.setupOS2()
    fb.setupPost()
    fb.setupHead(fontRevision=1.0, created=3800000000, modified=3800000000)
    fb.setupMaxp()

    buf = io.BytesIO()
    fb.font.save(buf)
    return buf.getvalue()
