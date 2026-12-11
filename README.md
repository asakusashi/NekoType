# 野猫拼字台（NekoType）

> 咲良田的野猫汉化组制作 · **用字体自己的偏旁补缺字**的离线 TrueType（`.ttf`）拼字工具

📦 **安装包下载**：[前往 GitHub Releases 下载 macOS / Windows 免安装版](https://github.com/asakusashi/NekoType/releases)

---

## 三步上手

1. **打开字体**：把 `.ttf` 字体拖进窗口（或点击「试一试示例字体」直接体验），系统会按字体哈希自动保存进度、永不覆盖原文件。
2. **粘贴台词扫缺字**：把漫画台词贴入左侧文本框，点击「扫描缺字」列出所有缺字；支持「批量先用第 1 名候选」，再逐个 ✓ / ✗ 复核。
3. **选候选、微调并导出**：在 4×4 网格挑出最顺眼的偏旁组合（数字键 `1`～`9` 快选），切换微调左/上或右/下部件，查看同字体对比字与横竖排台词效果后，点击「自检并导出 TTF」。

---

## 最小侵入底线

NekoType 坚持**只拼字、不整库重导**。每次导出前都会自动执行 `verify_untouched` 自检，证明原字体除新增字形外**一字不动**：

| 类别 | 处理规则 |
|---|---|
| ✅ 必要新增 | `glyf` / `loca` 只追加新字形到 `glyphOrder` 末尾，绝不覆盖已有字形；`cmap` 只新增码位映射 |
| ✅ 度量继承 | 新字形继承来源字 A 的 `hmtx` / `vmtx` 步进，并按 `tsb = 来源 tsb + (来源 yMax - 新 yMax)` 计算竖排顶距；写入时自动实测回填 `lsb` |
| ✅ 辅助表补齐 | 若原字体含 `hdmx` / `LTSH`，为新字形按来源字补齐条目，绝不删表；保留 `post` 2.0 已有名字与 `post` 3.0 格式 |
| ⚙️ 可选改名 | 仅在开启「发版改名并升版本号」时更新 `name` 表与 `head.fontRevision`（清日文 `1041`、ASCII PS 名 ≤ 29 字符、RBIBI 不写 ID 16/17、版本号四处同步） |
| ❌ 严格禁止改动 | 原有字形的轮廓和度量、`GSUB`、`GPOS`（`vhal`/`vpal`/`liga`/`dlig`/`vert`）、`OS/2`、`vhea` 与 `hhea` 除 `numberOf*Metrics` 外的字段、`head.modified`、`fpgm`/`prep`/`cvt`/`gasp`/`kern`、IVS（`cmap` format 14） |

---

## 导出后安装与清缓存指引

| 平台 | 步骤 |
|---|---|
| **Windows** | 1. 安装导出的 `.ttf` 文件。<br>2. 如果文件经 QQ / 微信传输，先复制到桌面，右键「属性」勾选**「解除锁定」**。<br>3. 右键字体选择**「为所有用户安装」**，核对导出弹窗给出的文件字节数与 `SHA-256`。<br>4. 如果 Photoshop 未刷新，完全退出 PS 并清理 `%AppData%\Adobe\Adobe Photoshop [版本]\CT Font Cache`。 |
| **macOS** | 1. 先在「字体册（Font Book）」中移除旧版本，再安装新版 `.ttf`。<br>2. 如果 Photoshop 显示异常，在终端执行 `killall fontd`。<br>3. 完全退出 PS，删除 `~/Library/Application Support/Adobe/Adobe Photoshop [版本]/CT Font Cache` 后重启 PS。 |

> [!TIP]
> 发给组员或公开发布时建议打开**「发版改名并升版本号」**，递增 `fontRevision` 是避开系统与 Photoshop 字体缓存最可靠的方式。

---

## 常见问题

- **为什么只支持 `.ttf`，不支持 `.otf`？**
  `.otf` 内部是 CFF（三次贝塞尔）轮廓，若直接混用或重导容易造成轮廓转换失真和全局度量表变化；NekoType 只处理 TrueType（`.ttf` / `glyf`）轮廓以严格保证最小侵入。`.otf` 可先用 FontForge 或 `fonttools otf2ttf` 转为 `.ttf` 后再导入。
- **拼出来的字和原字粗细略有差异怎么办？**
  右侧「精调与预览」可切换调整「左/上部件」或「右/下部件」的缩放与位置偏移（支持滑块、数字输入框和方向键），尽量挑选「干净」标签且分界线接近的参考字组合。
- **为什么 Photoshop 里还是显示旧字或旧字形？**
  请按上方「安装与清缓存指引」清理 `CT Font Cache` 并重启 Photoshop，或开启改名开关并递增版本号后重新安装。

---

## 源码运行与发版验收

### 一键启动

- **macOS**：双击 `start_mac.command`（或终端执行 `./start_mac.command`）
- **Windows**：双击 `start_win.bat`

### 手动运行（Python 3.11 ~ 3.13）

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m nekotype          # 独立桌面窗口（pywebview）
python -m nekotype --browser # 浏览器模式
```

### 运行测试与发版验收脚本

```bash
pip install uharfbuzz       # 仅测试与排版回归验收需要
python -m unittest discover -s tests -v
python tools/release_check.py 原字体.ttf 导出字体.ttf --renamed --stitched-chars "嗎姐"
```
