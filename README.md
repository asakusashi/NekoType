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

先贴入一行台词，确认没有缺字，再按以下流程试修。修改会影响副本里所有使用同一字形或规则的位置，原文件保留。

- **普通字体**可选叹问连字、破折号、省略号等。点“记住常用效果”保存效果种类及相关标点组合。桌面版只把这些选项存入用户目录下的 `.nekotype/effects.json`，不保存字体和台词。下次打开字体可试用并整体撤销。
- **手写竖排**先检查空格、异常字距和标点方向。看到“仅处理相关字形”时，试修限定于提示中的范围。补建整张竖排表和全字体上边距调整影响更广，建议先看一行正常台词作对照。缺字请转到拼字台。
- **对照与回退**可切换基础排版和含连字、间距的模拟，查看变动字符。检查未通过时可重试或恢复上次通过的方案。生成求助摘要只在本机展示，不会联网发送。高级参数和配方仍可使用。
- **确认导出**可先开启独立命名，另存副本。桌面版写入临时文件并读回成功后再替换目标。配方保存失败可单独导出。浏览器只能确认请求下载。文件核验与内部预览均无法代替 PS 验收，请在文档副本中按相同字号、行距、方向和功能设置试排。

### 高级模式四步修字
1. **自动体检与风格识别**：加载字体后自动分析笔画粗细与起伏，给出「标准字体」或「手写字体」参数推荐与理由。
2. **透明按需开启**：5 大组 26 项修改（竖排度量 `vm.*`、竖排排版 `gp.*`、标点 `pu.*`、连字与替代集 `lg.*`、命名控制 `nm.*`）默认全关；标注「改原轮廓」高风险项；可一键「采用推荐设置」。
3. **实时对比预览**：内置 4 组经典测试句与自定义输入，提供横排/竖排修前 vs 修后 SVG 实时对比。
4. **范围核验后导出**：底部实时列出改动表、原封不动表与真话说明报告；确认改动完全落在声明范围内并满足 SFNT 全表校验和后安全导出。

---

## 导出后在 Photoshop 中检查

先核对新字体名称、版本和安装位置，再按操作系统的常规方式安装副本。在 Photoshop 中选择新字体，检查横竖排、自由连字和标点间距设置。如果未出现新版本，保存工作后重新启动 Photoshop，再核对字体列表。请保留原版字体和原稿。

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
