# 野猫字台（NekoType）

> 咲良田的野猫汉化组制作 · **拼字台 × 修字台** 最小侵入离线字体桌面工具（原生支持 `.ttf` 与静态 `.otf`）

📦 **安装包下载**：[前往 GitHub Releases 下载 macOS / Windows 免安装版](https://github.com/asakusashi/NekoType/releases)

---

## 双工作台介绍（同壳 · 分台 · 彻底隔离）

| 工作台 | 核心用途 | 独立工程与底线 |
|---|---|---|
| **拼字台（Stitch Studio）** | 用字体自己的偏旁拆拼补齐台词缺字 | 独立配方 `*.nekotype.json`；只在字库末尾追加新字形与对应 `cmap` 映射，原字形与原有 OpenType 规则一字不动 |
| **修字台（Repair Studio）** | 按需体检与增量修复竖排度量、标点、`GSUB`/`GPOS` 连字与命名 | 独立配方 `*.nekorepair.json`；**打开字体默认全部修改项关闭（零 diff）**；增量追加 `GSUB`/`GPOS` 不删原 Lookup；导出前强制执行动态 `Footprint` 范围核验，越界硬性拒绝导出 |

---

## 快速上手

### 拼字台三步补字
1. **打开字体**：把 `.ttf` 或 `.otf` 字体拖进窗口（或点「试一试示例字体」）。
2. **扫描台词缺字**：粘贴漫画台词列出缺字；支持「批量先用第 1 名候选」或针对已有字形打开参考叠影对照。
3. **4×4 候选、精调并导出**：挑选顺眼组合（数字键 `1`～`9`），精调位置/大小或手选两字拼接，导出前自动执行 `verify_untouched` 自检。

### 简易修字

打开字体后选择普通字体增强或手写竖排，点选需要的效果，再点一次可关闭。方向、连字和间距请用真实台词对照，在 PS 内试排副本。生成求助摘要仅在本机展示诊断信息，不会联网发送。使用旧配方或精细参数请点高级选项。

### 高级模式四步修字
1. **自动体检与风格识别**：加载字体后自动分析笔画粗细与起伏，给出「标准字体」或「手写字体」参数推荐与理由。
2. **透明按需开启**：5 大组 26 项修改（竖排度量 `vm.*`、竖排排版 `gp.*`、标点 `pu.*`、连字与替代集 `lg.*`、命名控制 `nm.*`）默认全关；标注「改原轮廓」高风险项；可一键「采用推荐设置」。
3. **实时对比预览**：内置 4 组经典测试句与自定义输入，提供横排/竖排修前 vs 修后 SVG 实时对比。
4. **范围核验后导出**：底部实时列出改动表、原封不动表与真话说明报告；确认改动完全落在声明范围内并满足 SFNT 全表校验和后安全导出。

---

## 导出后安装与清缓存指引

| 平台 | 步骤 |
|---|---|
| **Windows** | 1. 安装导出的 `.ttf` / `.otf` 文件。<br>2. 如果文件经 QQ / 微信传输，先复制到桌面，右键「属性」勾选**「解除锁定」**。<br>3. 右键字体选择**「为所有用户安装」**，核对导出弹窗给出的文件字节数与 `SHA-256`。<br>4. 如果 Photoshop 未刷新，完全退出 PS 并清理 `%AppData%\Adobe\Adobe Photoshop [版本]\CT Font Cache`。 |
| **macOS** | 1. 先在「字体册（Font Book）」中移除旧版本，再安装新版字体。<br>2. 如果 Photoshop 显示异常，在终端执行 `killall fontd`。<br>3. 完全退出 PS，删除 `~/Library/Application Support/Adobe/Adobe Photoshop [版本]/CT Font Cache` 后重启 PS。 |

> [!TIP]
> 发给组员或公开发布时建议开启「改名并递增版本号」，递增 `head.fontRevision` 并清理残留日语 `nameID (0x0411)` 是避开系统与 Photoshop 字体缓存最可靠的方式。

---

## 源码运行与开发验收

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

### 运行测试、生成图标与打包

```bash
pip install uharfbuzz pyinstaller
python -m unittest discover -s tests -v
python tools/generate_icons.py           # macOS 下生成 .icns 与 Windows .ico
pyinstaller --noconfirm --clean nekotype.spec
python tools/release_check.py 原字体.ttf 导出字体.ttf --renamed --stitched-chars "嗎姐"
```
