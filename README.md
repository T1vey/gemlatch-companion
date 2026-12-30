# GemLatch Companion

**零第三方依赖（纯 Python 标准库）的 Antigravity + 无头 Gemini 网页端配套插件集。**

配合开源网关 [DicSeek/gemlatch](https://github.com/DicSeek/gemlatch) 使用，把你已订阅的 Gemini 网页版（Google AI Pro / Ultra）能力完整接入本地 **Antigravity**：

- **设置用量页悬浮窗**（`usage_widget_daemon.py`）：点开 Antigravity 的 `Settings -> Models & Usage` 时，右下角自动弹出暗色浮窗显示网页端 **5 小时额度 / 周额度 / 重置时间 / 活跃委派数**，离开页面自动隐藏，**平时 0 网络请求**。
- **按需额度抓取器**（`web_quota.py`）：内置完整 RFC 6455 WebSocket（支持握手校验、粘包余量、FIN 分片、Ping/Pong 与全局超时），通过本机 Chrome CDP 临时开后台标签页读取 `gemini.google.com/usage` 后立刻关闭。
- **无头联网搜索 / Deep Research / 任意多文件分析**（`web_research.py`）：支持 `--mode search` / `--mode deep` / `--mode task`，全模式支持可重复 `--attach <文件>`（PDF/Office/TXT/代码/图片/音视频，带文档附件时自动切换 `Task` 模式避开新版 UI `ProcessFile` 报错）。
- **无头生图 / 图生图 & 音乐生成**（`web_media.py`）：复用网页端 Pro/Ultra 订阅，生图通过 `Network.getResponseBody` 100% 原图直抓，音乐通过 Browser 级 CDP 拦截直抓原生 ID3v2 MP3（`--out` 改 `.mp4` 则抓带封面视频），支持 `--attach` 垫图改图与歌词/参考文本自动内联。
- **全无头一键切换**（`scripts/toggle-chrome-ui.ps1`）：日常 `--headless=new` 后台隐身运行，换号时一条命令切出有头窗口，登完再切回无头。
- **可选自动授权守护**（`auto_approve_daemon.py`）：无头模式下自动点击 `Always allow` / `Allow`（仅建议在严格配置 `allowlist.toml` 沙箱时启用）。

---

## 工作原理（一看就懂）

```text
Antigravity 桌面端 (内置 CDP 9222)
   │
   ├── 点开“模型与用量”设置页 ──> usage_widget_daemon.py 自动在右下角渲染浮窗
   │                                  │ (按需读取)
   └── 重任务 / 搜索 / 生图 / 音乐 ──> 无头 Chrome (独立 CDP 9229, 已登录 Gemini)
                                      │
                                      └── 官方 Developer Mode MCP ──> 本地 gemlatch (3006)
```

> 为什么用 **`9229`** 端口？因为 Antigravity 自身会占用 `9222`，给 Gemini 独立 Chrome 分配 `9229` 可彻底避免端口冲突。

---

## 3 步快速上手

### 前提条件
- Python `3.10+`（无需 `pip install` 任何依赖包）
- Google Chrome
- 已配置好 [DicSeek/gemlatch](https://github.com/DicSeek/gemlatch) 并在 Gemini 网页端 Developer Mode 绑定了 Custom MCP App

### 第 1 步：克隆仓库
```powershell
git clone https://github.com/T1vey/gemlatch-companion.git
cd gemlatch-companion
```

### 第 2 步：首次有头登录，再切全无头
```powershell
# 1. 拉起独立 Chrome 窗口（端口 9229），在里面登录你的 Google 账号并确认语言为 English (US)
powershell -ExecutionPolicy Bypass -File .\scripts\toggle-chrome-ui.ps1 -Mode headed

# 2. 登录并绑定好 Developer Mode 后，切为全无头后台常驻（桌面无任何窗口）
powershell -ExecutionPolicy Bypass -File .\scripts\toggle-chrome-ui.ps1 -Mode headless
```

### 第 3 步：开箱即用各项功能

**1. 启动 Antigravity 用量页悬浮窗（后台无黑框）**
```powershell
pythonw .\usage_widget_daemon.py
```
点开 Antigravity 的 **Settings -> Models & Usage**，右下角即自动显示当前网页端 5 小时与周额度。

**2. 手动查一次网页端额度**
```powershell
python .\web_quota.py
```

**3. 无头联网搜索 / Deep Research / 任意多文件分析**
```powershell
python .\web_research.py --mode search --query "Rust 最新稳定版本有哪些新特性"
python .\web_research.py --mode search --attach .\spec.pdf --query "核查这份文档里的最新基准数据"
python .\web_research.py --mode task --attach .\paper.pdf --attach .\notes.txt --query "对比这两份材料的关键差异"
python .\web_research.py --mode deep --query "对比主流 Rust 异步运行时" --out .\report.md --timeout 300
```

**4. 无头生图 / 图生图 / 音乐生成**
```powershell
python .\web_media.py image --prompt "A minimalist dark cyberpunk developer desk, 16:9" --out .\desk.png
python .\web_media.py image --attach .\ref.png --prompt "将参考图重绘为水彩风格" --out .\watercolor.png
python .\web_media.py music --prompt "ambient synthwave coding loop, 110bpm" --out .\bgm.mp3
python .\web_media.py music --attach .\lyrics.txt --prompt "温暖木吉他民谣，90bpm" --out .\song.mp3
```

---

## 环境变量与命令行参数

所有脚本均无硬编码路径，支持以下环境变量（或同名 CLI 参数覆盖）：

| 环境变量 | 默认值 | 说明 |
| :--- | :--- | :--- |
| `GEMLATCH_CDP_PORT` | `9229` | 无头 Gemini 专用 Chrome 的 CDP 端口 |
| `AGY_CDP_PORT` | `9222` | Antigravity 主窗口的本地 CDP 端口 |
| `GEMLATCH_PORT` | `3006` | 本地 `gemlatch` 网关监听端口 |
| `GEMLATCH_BIN` | `gemlatch` | `gemlatch` 可执行文件路径（默认从 `PATH` 查找） |

---

## 开机静默自启 & Antigravity 规则模板

- Windows 无黑框开机自启模板见 [`templates/GemLatch-AutoStart.vbs.example`](templates/GemLatch-AutoStart.vbs.example)
- Antigravity `Helium` / `Neon` 分层委派规则模板见 [`templates/gemlatch-delegation.md`](templates/gemlatch-delegation.md)

---

## 安全与合规提示

- 所有 CDP 连接严格限定 `127.0.0.1` / `localhost` 回环地址，不提取也不上传任何 Cookie。
- 若启用可选的 `auto_approve_daemon.py`，请务必在 `gemlatch` 的 `allowlist.toml` 中保持 `allow_shell_exec = false`、`block_sensitive_files = true`。
- 仅限个人日常自用与效率辅助，请遵守各平台服务条款，切勿用于多号批量轮询或对外 API 转售。

## 致谢与协议

- 配套上游网关：[DicSeek/gemlatch](https://github.com/DicSeek/gemlatch)（GPL-3.0）
- 本仓库采用 [MIT License](LICENSE) 开源。
