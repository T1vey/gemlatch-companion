#!/usr/bin/env python3
"""
Zero-dependency Stdio MCP Server exposing headless Gemini Web (GemLatch + web_research +
web_media + web_quota) as native first-class Agent tools inside Antigravity.

Tools exposed:
  - web_delegate : Offload heavy codebase/workspace tasks to Gemini Web (Helium / Neon) via GemLatch MCP
  - web_task     : Offload reading/analyzing arbitrary local files (PDF/PPTX/DOCX/XLSX/TXT/img/audio/video)
  - web_search   : Live Google-grounded search or Deep Research (with optional local --attach files)
  - web_image    : Text-to-image / image-to-image via Gemini Web Nano Banana 3 (original full-res)
  - web_music    : Music generation (MP3 / MP4 with cover art, optional lyrics reference) via Lyria 3
  - web_quota    : On-demand Gemini Web 5h / weekly quota & gateway status check
"""
import json
import os
import subprocess
import sys
import tempfile

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
PYTHON_EXE = sys.executable
GEMLATCH_EXE = os.environ.get("GEMLATCH_BIN", os.path.join(BASE_DIR, "gemlatch.exe"))
GEMLATCH_PORT = str(os.environ.get("GEMLATCH_PORT", "3006"))
CDP_PORT = str(os.environ.get("GEMLATCH_CDP_PORT", "9229"))
MENTION = os.environ.get("GEMLATCH_MENTION", "Gemlatch")

CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0

TOOLS = [
    {
        "name": "web_delegate",
        "description": (
            "Offload heavy workspace/codebase tasks (reading >=3 files, large refactors, codebase audits, "
            "multi-file analysis or edits) to headless Gemini Web Pro/Ultra via GemLatch MCP to save host quota. "
            "Use reasoning='everyday' (Helium, fast) for routine recon/drafts and reasoning='deep' (Neon) for complex audits/architecture. "
            "Note: workspace must NOT contain allowlist.toml."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "workspace": {"type": "string", "description": "Absolute path to the target project/material directory."},
                "prompt": {"type": "string", "description": "Detailed task instructions, scope, and expected output."},
                "reasoning": {
                    "type": "string",
                    "enum": ["everyday", "deep"],
                    "default": "everyday",
                    "description": "everyday=Helium (fast 20-40s), deep=Neon (deep analysis).",
                },
                "timeout_sec": {"type": "integer", "default": 240, "description": "Timeout in seconds."},
            },
            "required": ["workspace", "prompt"],
        },
    },
    {
        "name": "web_task",
        "description": (
            "Offload reading, summarizing, formula/note extraction, or comparison of ANY local files "
            "(PDF, PPTX, DOCX, XLSX, TXT, code, images, audio, video — even a single large courseware deck or paper) "
            "to headless Gemini Web Task mode via native file upload. Prefer this over reading large documents locally."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "What to extract, summarize, compare, or answer from the attached file(s)."},
                "attach": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "List of absolute local file paths to upload (up to 10 files, <=100MB each).",
                },
                "out": {"type": "string", "description": "Optional absolute path to save the markdown response."},
                "timeout_sec": {"type": "integer", "default": 180, "description": "Timeout in seconds."},
            },
            "required": ["query", "attach"],
        },
    },
    {
        "name": "web_search",
        "description": (
            "Run live Google-grounded web search (mode='search') or Deep Research report (mode='deep') "
            "on headless Gemini Web, optionally referencing local files via attach."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Search query or Deep Research topic."},
                "mode": {
                    "type": "string",
                    "enum": ["search", "deep"],
                    "default": "search",
                    "description": "search=fast cited Google search, deep=full Deep Research report.",
                },
                "attach": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional local reference file paths to upload alongside the query.",
                },
                "out": {"type": "string", "description": "Optional absolute path to save the output markdown."},
                "timeout_sec": {"type": "integer", "default": 180, "description": "Timeout in seconds (use 300 for deep)."},
            },
            "required": ["query"],
        },
    },
    {
        "name": "web_image",
        "description": (
            "Generate or edit an image (text-to-image or image-to-image with attach) via headless Gemini Web "
            "Nano Banana 3 at zero extra API cost and save the original full-resolution image to out."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Image generation or editing prompt."},
                "out": {"type": "string", "description": "Absolute output file path (e.g. D:\\out\\img.png)."},
                "attach": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional reference image path(s) for image-to-image / style guidance.",
                },
                "timeout_sec": {"type": "integer", "default": 180, "description": "Timeout in seconds."},
            },
            "required": ["prompt", "out"],
        },
    },
    {
        "name": "web_music",
        "description": (
            "Generate music via headless Gemini Web Lyria 3 at zero extra API cost. Saves native ID3v2 MP3 "
            "(or MP4 with cover art if out ends with .mp4). Plain-text/lyrics files in attach are auto-inlined."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Music style, mood, instruments, BPM, etc."},
                "out": {"type": "string", "description": "Absolute output path (.mp3 or .mp4)."},
                "attach": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "Optional reference lyrics/text file path(s).",
                },
                "timeout_sec": {"type": "integer", "default": 180, "description": "Timeout in seconds."},
            },
            "required": ["prompt", "out"],
        },
    },
    {
        "name": "web_quota",
        "description": "Check current Gemini Web 5-hour / weekly usage quota and local GemLatch gateway status on demand.",
        "inputSchema": {"type": "object", "properties": {}},
    },
]


def _run(cmd: list[str], timeout: int) -> tuple[int, str]:
    try:
        p = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            creationflags=CREATE_NO_WINDOW,
        )
        out = (p.stdout or "").strip()
        err = (p.stderr or "").strip()
        if p.returncode != 0:
            combined = "\n".join(x for x in (out, f"[stderr] {err}" if err else "") if x)
            return p.returncode, combined or f"Command exited with code {p.returncode}"
        return 0, out or err or "OK"
    except subprocess.TimeoutExpired:
        return 124, f"Timed out after {timeout}s running: {' '.join(cmd[:4])}"
    except Exception as exc:
        return 1, f"Execution error: {exc}"


def _handle_tool_call(name: str, args: dict) -> tuple[bool, str]:
    if name == "web_delegate":
        workspace = args["workspace"]
        prompt = args["prompt"]
        reasoning = args.get("reasoning", "everyday")
        timeout = int(args.get("timeout_sec", 240))
        fd, task_path = tempfile.mkstemp(prefix="gemlatch_task_", suffix=".md")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(prompt)
            cmd = [
                GEMLATCH_EXE, "delegate",
                "--port", GEMLATCH_PORT,
                "--cdp-port", CDP_PORT,
                "--mention", MENTION,
                "--ui-mode", "task",
                "--task-reasoning", reasoning,
                "--workspace", workspace,
                "--task-file", task_path,
                "--new-chat",
                "--timeout-sec", str(timeout),
                "--format", "json",
            ]
            rc, out = _run(cmd, timeout=timeout + 20)
            return rc != 0, out
        finally:
            try:
                os.remove(task_path)
            except Exception:
                pass

    if name == "web_task":
        timeout = int(args.get("timeout_sec", 180))
        cmd = [PYTHON_EXE, os.path.join(BASE_DIR, "web_research.py"), "--mode", "task", "--query", args["query"], "--cdp-port", CDP_PORT, "--timeout", str(timeout)]
        for fp in args.get("attach") or []:
            cmd.extend(["--attach", fp])
        if args.get("out"):
            cmd.extend(["--out", args["out"]])
        rc, out = _run(cmd, timeout=timeout + 20)
        return rc != 0, out

    if name == "web_search":
        mode = args.get("mode", "search")
        default_to = 300 if mode == "deep" else 180
        timeout = int(args.get("timeout_sec", default_to))
        cmd = [PYTHON_EXE, os.path.join(BASE_DIR, "web_research.py"), "--mode", mode, "--query", args["query"], "--cdp-port", CDP_PORT, "--timeout", str(timeout)]
        for fp in args.get("attach") or []:
            cmd.extend(["--attach", fp])
        if args.get("out"):
            cmd.extend(["--out", args["out"]])
        rc, out = _run(cmd, timeout=timeout + 20)
        return rc != 0, out

    if name in ("web_image", "web_music"):
        kind = "image" if name == "web_image" else "music"
        timeout = int(args.get("timeout_sec", 180))
        cmd = [PYTHON_EXE, os.path.join(BASE_DIR, "web_media.py"), kind, "--prompt", args["prompt"], "--out", args["out"], "--cdp-port", CDP_PORT, "--timeout", str(timeout)]
        for fp in args.get("attach") or []:
            cmd.extend(["--attach", fp])
        rc, out = _run(cmd, timeout=timeout + 20)
        return rc != 0, out

    if name == "web_quota":
        rc, out = _run([PYTHON_EXE, os.path.join(BASE_DIR, "web_quota.py")], timeout=30)
        return rc != 0, out

    return True, f"Unknown tool: {name}"


def _send(obj: dict):
    sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
    sys.stdout.flush()


def main():
    for raw in sys.stdin:
        line = raw.strip()
        if not line:
            continue
        try:
            req = json.loads(line)
        except Exception:
            continue
        req_id = req.get("id")
        method = req.get("method", "")
        params = req.get("params") or {}

        # Notifications have no id and expect no reply
        if req_id is None:
            continue

        if method == "initialize":
            proto = params.get("protocolVersion") or "2024-11-05"
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "protocolVersion": proto,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "gemini-web", "version": "1.0.0"},
                },
            })
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {}})
        elif method == "tools/list":
            _send({"jsonrpc": "2.0", "id": req_id, "result": {"tools": TOOLS}})
        elif method == "tools/call":
            tname = params.get("name", "")
            targs = params.get("arguments") or {}
            is_err, text = _handle_tool_call(tname, targs)
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "result": {
                    "content": [{"type": "text", "text": text}],
                    "isError": is_err,
                },
            })
        else:
            _send({
                "jsonrpc": "2.0",
                "id": req_id,
                "error": {"code": -32601, "message": f"Method not found: {method}"},
            })


if __name__ == "__main__":
    main()
