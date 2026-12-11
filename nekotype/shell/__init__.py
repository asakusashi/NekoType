"""野猫字台共享桌面壳层（拼字台与修字台共用壳层，底层状态完全隔离）。"""

from __future__ import annotations

__all__ = ["create_server", "launch_desktop"]

from nekotype.shell.desktop import launch_desktop
from nekotype.shell.server import create_server
