---
trigger: always_on
description: "将重任务、多文件阅读、蜂群并发、联网搜索、生图与音乐生成卸载到无头 Gemini 网页端，节省 Antigravity 主力额度。"
---
# GemLatch 强制卸载规则模板（替换 <GEMLATCH_DIR> 为你的实际安装目录）

## 硬性路由规则

1. **多文件/大文件/复杂重构卸载给无头 Gemini 网页端**：
   - 轻量/快反/初稿（网页端 `Helium`）：
     ```powershell
     <GEMLATCH_DIR>\gemlatch.exe delegate --port 3006 --cdp-port 9229 --mention Gemlatch --ui-mode task --task-reasoning everyday --workspace "<目标目录>" --task-file "<任务md>" --new-chat --timeout-sec 180 --format json
     ```
   - 深度审计/硬核架构/复杂推导（网页端 `Neon`）：
     ```powershell
     <GEMLATCH_DIR>\gemlatch.exe delegate --port 3006 --cdp-port 9229 --mention Gemlatch --ui-mode task --task-reasoning deep --workspace "<目标目录>" --task-file "<任务md>" --new-chat --timeout-sec 240 --format json
     ```
   - 蜂群并发（2–4 路并行）：
     ```powershell
     <GEMLATCH_DIR>\gemlatch.exe delegate-batch --port 3006 --cdp-port 9229 --mention Gemlatch --ui-mode task --max-parallel 4 --batch-file "<batch.json>" --format json
     ```

2. **联网搜索 & 深度调研走网页端**：
   - 快速带引用搜索：`python <COMPANION_DIR>\web_research.py --mode search --query "<问题>"`
   - 深度研报：`python <COMPANION_DIR>\web_research.py --mode deep --query "<主题>" --out "<绝对路径.md>" --timeout 300`

3. **生图与音乐生成走网页端（0 额外 API 成本）**：
   - 生图：`python <COMPANION_DIR>\web_media.py image --prompt "<提示词>" --out "<绝对路径.png>"`
   - 音乐：`python <COMPANION_DIR>\web_media.py music --prompt "<提示词>" --out "<绝对路径.mp3>"`

4. **按需查看网页端 5h / 周额度**：
   - 仅当用户询问额度时执行：`python <COMPANION_DIR>\web_quota.py`（平时 0 轮询）。
