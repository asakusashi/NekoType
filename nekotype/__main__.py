"""
野猫字台（NekoType）启动入口
支持：
  python -m nekotype                  # 默认以独立桌面窗口（pywebview）启动
  python -m nekotype --browser        # 在系统默认浏览器中打开（便于调试或无 pywebview 环境）
  python -m nekotype --open-font X.ttf
"""

from __future__ import annotations

import argparse
import os
import sys
import webbrowser

from nekotype import APP_CREDIT, APP_EN_NAME, APP_NAME, APP_VERSION
from nekotype.repair.project import RepairProject
from nekotype.shell.server import create_server
from nekotype.stitch.project import StitchProject


def run_browser_mode(port: int, open_font: str | None, auto_open: bool) -> None:
    stitch_proj = StitchProject()
    repair_proj = RepairProject()
    if open_font:
        stitch_proj.load_font_file(open_font)
        repair_proj.load_font_file(open_font)
        print(f"[NekoType] 已预载字体：{open_font}")

    server = create_server(stitch_proj, repair_proj, host="127.0.0.1", port=port)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}/"
    print("==================================================")
    print(f" {APP_NAME}（{APP_EN_NAME} v{APP_VERSION}）")
    print(f" {APP_CREDIT}")
    print(f" 访问地址：{url}")
    print(" 按 Ctrl+C 停止服务")
    print("==================================================")
    if auto_open:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[NekoType] 已退出。")
    finally:
        server.server_close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="nekotype",
        description=f"{APP_NAME}（{APP_EN_NAME}）— {APP_CREDIT}",
    )
    parser.add_argument("--browser", action="store_true", help="使用本地浏览器打开而不是独立桌面窗口")
    parser.add_argument("--no-open", action="store_true", help="配合 --browser 使用，仅启动服务不自动弹浏览器")
    parser.add_argument("--port", type=int, default=0, help="指定本地服务端口（默认自动分配空闲端口）")
    parser.add_argument("--open-font", type=str, default=None, help="启动时自动载入指定的 TTF/OTF 字体")
    parser.add_argument("--debug", action="store_true", help="开启调试日志与开发者工具")
    parser.add_argument("--version", action="version", version=f"{APP_EN_NAME} {APP_VERSION}")
    args = parser.parse_args(argv)

    if args.debug:
        os.environ["NEKOTYPE_DEBUG"] = "1"

    if args.browser:
        run_browser_mode(port=args.port or 18765, open_font=args.open_font, auto_open=not args.no_open)
        return 0

    try:
        from nekotype.shell.desktop import launch_desktop
    except ImportError:
        print("[NekoType] 未检测到 pywebview，自动回退到浏览器模式……", file=sys.stderr)
        run_browser_mode(port=args.port or 18765, open_font=args.open_font, auto_open=not args.no_open)
        return 0

    try:
        launch_desktop(open_font=args.open_font, debug=args.debug)
    except Exception as exc:
        print(f"[NekoType] 桌面窗口启动失败（{exc}），回退到浏览器模式……", file=sys.stderr)
        run_browser_mode(port=args.port or 18765, open_font=args.open_font, auto_open=not args.no_open)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
