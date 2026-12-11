"""
野猫字台（NekoType）自定义图标生成工具（tools/generate_icons.py）
生成：
- assets/icon_1024.png  (1024×1024 PNG)
- assets/NekoType.icns  (macOS 多分辨率 .icns)
- assets/NekoType.ico   (Windows 16~256px 多分辨率 .ico)

使用 macOS AppKit 原生矢量绘图 + sips + iconutil，无需 Pillow。
"""

from __future__ import annotations

import shutil
import struct
import subprocess
import tempfile
from pathlib import Path


def _draw_1024_png(out_png: Path) -> None:
    import AppKit
    import Foundation

    size = 1024
    rep = AppKit.NSBitmapImageRep.alloc().initWithBitmapDataPlanes_pixelsWide_pixelsHigh_bitsPerSample_samplesPerPixel_hasAlpha_isPlanar_colorSpaceName_bytesPerRow_bitsPerPixel_(
        None,
        size,
        size,
        8,
        4,
        True,
        False,
        AppKit.NSCalibratedRGBColorSpace,
        0,
        0,
    )
    ctx = AppKit.NSGraphicsContext.graphicsContextWithBitmapImageRep_(rep)
    AppKit.NSGraphicsContext.saveGraphicsState()
    AppKit.NSGraphicsContext.setCurrentContext_(ctx)

    def rgba(hex_str: str, alpha: float = 1.0):
        s = hex_str.lstrip("#")
        r = int(s[0:2], 16) / 255.0
        g = int(s[2:4], 16) / 255.0
        b = int(s[4:6], 16) / 255.0
        return AppKit.NSColor.colorWithCalibratedRed_green_blue_alpha_(r, g, b, alpha)

    # 清透明底
    AppKit.NSColor.clearColor().setFill()
    AppKit.NSRectFill(Foundation.NSMakeRect(0, 0, size, size))

    # macOS 标准留白与圆角背板（宣纸暖底）
    pad = 92.0
    box = size - pad * 2.0  # 840
    rect = Foundation.NSMakeRect(pad, pad, box, box)
    bg_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(rect, 188.0, 188.0)

    # 渐变背板
    grad = AppKit.NSGradient.alloc().initWithStartingColor_endingColor_(
        rgba("#FCF9F2"),
        rgba("#EDE5D5"),
    )
    grad.drawInBezierPath_angle_(bg_path, -90.0)

    # 外细边框
    rgba("#CFC3AE", 0.9).setStroke()
    bg_path.setLineWidth_(10.0)
    bg_path.stroke()

    # 字格十字虚线（底纹）
    grid_pad = pad + 110.0
    grid_sz = size - grid_pad * 2.0
    grid_rect = Foundation.NSMakeRect(grid_pad, grid_pad, grid_sz, grid_sz)
    grid_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(grid_rect, 28.0, 28.0)
    rgba("#C9BFA9", 0.55).setStroke()
    grid_path.setLineWidth_(6.0)
    grid_path.stroke()

    mid = size / 2.0
    cross = AppKit.NSBezierPath.bezierPath()
    cross.moveToPoint_(Foundation.NSMakePoint(grid_pad, mid))
    cross.lineToPoint_(Foundation.NSMakePoint(grid_pad + grid_sz, mid))
    cross.moveToPoint_(Foundation.NSMakePoint(mid, grid_pad))
    cross.lineToPoint_(Foundation.NSMakePoint(mid, grid_pad + grid_sz))
    cross.setLineDash_count_phase_([18.0, 14.0], 2, 0.0)
    cross.setLineWidth_(5.0)
    rgba("#C9BFA9", 0.50).setStroke()
    cross.stroke()

    # 中央朱红猫耳印章
    stamp_w = 500.0
    stamp_h = 470.0
    sx0 = (size - stamp_w) / 2.0
    sy0 = (size - stamp_h) / 2.0 - 24.0
    stamp_rect = Foundation.NSMakeRect(sx0, sy0, stamp_w, stamp_h)
    stamp_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(stamp_rect, 92.0, 92.0)

    # 猫耳（左右对称三角形圆润衔接印章顶边）
    ears = AppKit.NSBezierPath.bezierPath()
    # 左耳
    ears.moveToPoint_(Foundation.NSMakePoint(sx0 + 48.0, sy0 + stamp_h - 40.0))
    ears.lineToPoint_(Foundation.NSMakePoint(sx0 + 76.0, sy0 + stamp_h + 106.0))
    ears.lineToPoint_(Foundation.NSMakePoint(sx0 + 214.0, sy0 + stamp_h - 4.0))
    ears.closePath()
    # 右耳
    ears.moveToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 48.0, sy0 + stamp_h - 40.0))
    ears.lineToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 76.0, sy0 + stamp_h + 106.0))
    ears.lineToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 214.0, sy0 + stamp_h - 4.0))
    ears.closePath()
    ears.setLineJoinStyle_(AppKit.NSLineJoinStyleRound)
    ears.setLineWidth_(24.0)

    cinnabar = rgba("#C94A38")
    cinnabar_dark = rgba("#B33A29")
    cinnabar.setFill()
    cinnabar.setStroke()
    ears.fill()
    ears.stroke()

    stamp_grad = AppKit.NSGradient.alloc().initWithStartingColor_endingColor_(
        rgba("#D65542"),
        cinnabar_dark,
    )
    stamp_grad.drawInBezierPath_angle_(stamp_path, -90.0)

    # 内耳浅杏色三角点缀
    inner_ears = AppKit.NSBezierPath.bezierPath()
    inner_ears.moveToPoint_(Foundation.NSMakePoint(sx0 + 76.0, sy0 + stamp_h - 6.0))
    inner_ears.lineToPoint_(Foundation.NSMakePoint(sx0 + 92.0, sy0 + stamp_h + 62.0))
    inner_ears.lineToPoint_(Foundation.NSMakePoint(sx0 + 168.0, sy0 + stamp_h - 2.0))
    inner_ears.closePath()
    inner_ears.moveToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 76.0, sy0 + stamp_h - 6.0))
    inner_ears.lineToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 92.0, sy0 + stamp_h + 62.0))
    inner_ears.lineToPoint_(Foundation.NSMakePoint(sx0 + stamp_w - 168.0, sy0 + stamp_h - 2.0))
    inner_ears.closePath()
    rgba("#F7DFD5", 0.85).setFill()
    inner_ears.fill()

    # 印章内框淡细线
    in_rect = Foundation.NSMakeRect(sx0 + 28.0, sy0 + 28.0, stamp_w - 56.0, stamp_h - 56.0)
    in_path = AppKit.NSBezierPath.bezierPathWithRoundedRect_xRadius_yRadius_(in_rect, 68.0, 68.0)
    rgba("#FFFFFF", 0.30).setStroke()
    in_path.setLineWidth_(5.0)
    in_path.stroke()

    # 印章中央大「字」（暖宣纸白，居中醒目）
    font_candidates = ["PingFangSC-Semibold", "HiraginoSansGB-W6", "STHeitiSC-Medium", "Helvetica-Bold"]
    ns_font = None
    for fname in font_candidates:
        f = AppKit.NSFont.fontWithName_size_(fname, 300.0)
        if f is not None:
            ns_font = f
            break
    if ns_font is None:
        ns_font = AppKit.NSFont.boldSystemFontOfSize_(300.0)

    attrs = {
        AppKit.NSFontAttributeName: ns_font,
        AppKit.NSForegroundColorAttributeName: rgba("#FFFDF9"),
    }
    text = Foundation.NSString.stringWithString_("字")
    tsize = text.sizeWithAttributes_(attrs)
    tx = sx0 + (stamp_w - tsize.width) / 2.0
    ty = sy0 + (stamp_h - tsize.height) / 2.0 + 14.0
    text.drawAtPoint_withAttributes_(Foundation.NSMakePoint(tx, ty), attrs)

    # 右下角极小「猫」字角标徽记，突出“拼×修”双重工坊意象
    badge_sz = 132.0
    bx = sx0 + stamp_w - 52.0
    by = sy0 - 16.0
    badge_rect = Foundation.NSMakeRect(bx, by, badge_sz, badge_sz)
    badge_path = AppKit.NSBezierPath.bezierPathWithOvalInRect_(badge_rect)
    rgba("#1F1C18").setFill()
    badge_path.fill()
    rgba("#FCF9F2").setStroke()
    badge_path.setLineWidth_(10.0)
    badge_path.stroke()

    sm_font = AppKit.NSFont.fontWithName_size_(font_candidates[0], 68.0) or AppKit.NSFont.boldSystemFontOfSize_(68.0)
    sm_attrs = {
        AppKit.NSFontAttributeName: sm_font,
        AppKit.NSForegroundColorAttributeName: rgba("#F5F1E8"),
    }
    sm_text = Foundation.NSString.stringWithString_("修")
    sms = sm_text.sizeWithAttributes_(sm_attrs)
    sm_text.drawAtPoint_withAttributes_(
        Foundation.NSMakePoint(bx + (badge_sz - sms.width) / 2.0, by + (badge_sz - sms.height) / 2.0 + 4.0),
        sm_attrs,
    )

    AppKit.NSGraphicsContext.restoreGraphicsState()
    png_data = rep.representationUsingType_properties_(AppKit.NSBitmapImageFileTypePNG, {})
    out_png.parent.mkdir(parents=True, exist_ok=True)
    out_png.write_bytes(bytes(png_data))


def _sips_resize(src: Path, dst: Path, px: int) -> None:
    subprocess.run(
        ["/usr/bin/sips", "-z", str(px), str(px), str(src), "--out", str(dst)],
        check=True,
        capture_output=True,
    )


def _build_icns(png_1024: Path, out_icns: Path) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        iconset = Path(tmp) / "NekoType.iconset"
        iconset.mkdir(parents=True)
        specs = [
            (16, "icon_16x16.png"),
            (32, "icon_16x16@2x.png"),
            (32, "icon_32x32.png"),
            (64, "icon_32x32@2x.png"),
            (128, "icon_128x128.png"),
            (256, "icon_128x128@2x.png"),
            (256, "icon_256x256.png"),
            (512, "icon_256x256@2x.png"),
            (512, "icon_512x512.png"),
            (1024, "icon_512x512@2x.png"),
        ]
        for px, fname in specs:
            dst = iconset / fname
            if px == 1024:
                shutil.copy2(png_1024, dst)
            else:
                _sips_resize(png_1024, dst, px)
        subprocess.run(
            ["/usr/bin/iconutil", "-c", "icns", str(iconset), "-o", str(out_icns)],
            check=True,
        )


def _build_ico(png_1024: Path, out_ico: Path) -> None:
    """将多分辨率 PNG 直接打包成现代 Windows 支持的 PNG-in-ICO。"""
    sizes = [16, 32, 48, 64, 128, 256]
    entries: list[tuple[int, bytes]] = []
    with tempfile.TemporaryDirectory() as tmp:
        for sz in sizes:
            p = Path(tmp) / f"ico_{sz}.png"
            _sips_resize(png_1024, p, sz)
            entries.append((sz, p.read_bytes()))

    header = struct.pack("<HHH", 0, 1, len(entries))
    offset = 6 + 16 * len(entries)
    dir_bytes = bytearray()
    img_blobs = bytearray()
    for sz, blob in entries:
        dim = 0 if sz == 256 else sz
        dir_bytes.extend(struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(blob), offset))
        offset += len(blob)
        img_blobs.extend(blob)

    out_ico.write_bytes(header + bytes(dir_bytes) + bytes(img_blobs))


def main() -> None:
    root = Path(__file__).resolve().parent.parent
    assets = root / "assets"
    assets.mkdir(exist_ok=True)
    png_1024 = assets / "icon_1024.png"
    icns_path = assets / "NekoType.icns"
    ico_path = assets / "NekoType.ico"

    _draw_1024_png(png_1024)
    _build_icns(png_1024, icns_path)
    _build_ico(png_1024, ico_path)
    print(f"Generated: {png_1024} ({png_1024.stat().st_size} B)")
    print(f"Generated: {icns_path} ({icns_path.stat().st_size} B)")
    print(f"Generated: {ico_path} ({ico_path.stat().st_size} B)")


if __name__ == "__main__":
    main()
