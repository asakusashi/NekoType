# 野猫修字台（NekoType）

> 咲良田的野猫汉化组制作 · 面向漫画嵌字的离线 TrueType（`.ttf`）字体整修与拼字补字工具

## 核心功能

- **体检报告**：自动识别字体风格（标准 / 手写宽松），检测 `vert` / `dlig`、`vhea` / `vmtx` 竖排度量（含 `advanceHeight = 0` 步进塌缩与 `tsb` 全 0 问题）、标点位置偏离与常用汉化字缺字，支持一键修复。
- **竖排预览 & 度量**：基于 `uharfbuzz` 真实 OpenType 排版，左右并排实时对比修改前后（竖排 / 横排），暴露原字体竖排重叠与字身框；支持统一 `tsb`、`vhea` 符号修正、`vpal` 竖排松紧和连续标点 `vhal`/`vkrn` 紧排。
- **日式标点九宫格**：以神龙标尺相对坐标为准，优先接入字体已有竖排形，缺失则旋转/平移生成；支持 3×3 九宫格点选与单字 `90°` 旋转微调。
- **自由连字 `dlig` & `ss01`**：支持 15 种 `！？` 并排组合（含标准笔画补偿与手写轻微随机抖动）、长波浪、不断开长破折号、均匀 6 点省略号及斜感叹号 `ss01`。
- **偏旁拼字补字**：基于 IDS 拆字表自动匹配左右（`⿰`）/ 上下（`⿱`）同结构来源字并切分偏旁，提供缩放/偏移微调、粘连轮廓手动分组与 `skia-pathops` 布尔并集，直接写入当前工程。
- **改名导出 & 配方重放**：自动递增版本号并改名（避开 Photoshop 字体缓存），导出 `.ttf`、`.nekotype.json` 配方（可跨字体重放并检测冲突）及修改前后测试对比图 SVG。

## 快速运行

### macOS
双击 `start_mac.command`，或在终端运行：

```bash
cd NekoType
./start_mac.command
```

### Windows
双击 `start_win.bat`，或在命令行运行：

```bat
cd NekoType
start_win.bat
```

### 手动运行（Python 3.11 ~ 3.13）

```bash
python -m venv .venv
source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python -m nekotype          # 独立桌面窗口（pywebview）
python -m nekotype --browser # 浏览器模式
```
