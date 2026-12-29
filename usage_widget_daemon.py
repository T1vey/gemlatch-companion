#!/usr/bin/env python3
"""
Antigravity Settings -> Models & Usage floating widget daemon (Dual-Mode).
- Mode A (Auto In-Page): Watches Antigravity's local Electron CDP (9222, auto-scanning 9210..9235)
  and automatically injects a sleek bottom-right floating card when you open Settings -> Models & Usage.
- Mode B (Zero-CDP Native Hotkey): Press Ctrl+Alt+G anywhere on Windows to toggle a borderless dark
  native floating card with live Gemini Web 5h/weekly quota + GemLatch stats (works even if Antigravity
  was launched without --remote-debugging-port=9222).
- Zero external Python dependencies (stdlib only).
"""
import argparse
import ctypes
import ctypes.wintypes
import json
import os
import sys
import threading
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import SimpleCDP, probe_web_usage, probe_gemlatch_local

AGY_CDP_PORT = int(os.environ.get("AGY_CDP_PORT", "9222"))
GEM_CDP_PORT = int(os.environ.get("GEMLATCH_CDP_PORT", "9229"))
GATEWAY_PORT = int(os.environ.get("GEMLATCH_PORT", "3006"))
POLL_INTERVAL = 1.2

DETECT_JS = r"""
(() => {
  const href = location.href || '';
  const refresh = !!window.__gemlatchWidgetRefresh;
  const dismissed = !!window.__gemlatchWidgetDismissed;
  if (refresh) window.__gemlatchWidgetRefresh = false;

  const panels = Array.from(document.querySelectorAll('[role="dialog"], [class*="settings" i], [class*="modal" i], main'));
  let onUsage = false;
  if (/\/settings/i.test(href) && /(usage|model|quota|billing)/i.test(href)) {
    onUsage = true;
  }
  if (!onUsage) {
    for (const el of panels) {
      if (el.id === 'gemlatch-web-quota-widget') continue;
      if (el.tagName === 'MAIN' && !/\/settings/i.test(href)) continue;
      const t = (el.innerText || '').slice(0, 2500);
      const hasSettingsHeader = /(Models\s*&\s*Usage|模型与用量|Models\s+and\s+Usage|Usage\s*&?\s*Quota|AI\s+credit\s+overages|Enable\s+AI\s+credit|View\s+Usage|用量限制|配额)/i.test(t);
      const hasQuotaCue = /(5-hour|Weekly|Quota|AI\s+Credits|Models\s*&\s*Usage|重置|额度|用量)/i.test(t);
      if (hasSettingsHeader && hasQuotaCue) {
        onUsage = true;
        break;
      }
    }
  }
  return JSON.stringify({ onUsage, refresh, dismissed, href });
})()
"""


def build_render_js(state: str, data: dict | None = None, cdp_port: int = GEM_CDP_PORT) -> str:
    payload = json.dumps({"state": state, "data": data or {}, "cdp_port": cdp_port}, ensure_ascii=False)
    return f"""
(() => {{
  const payload = {payload};
  const ID = 'gemlatch-web-quota-widget';
  let el = document.getElementById(ID);

  if (payload.state === 'hide') {{
    if (el) el.remove();
    window.__gemlatchWidgetDismissed = false;
    return 'hidden';
  }}

  if (!el) {{
    el = document.createElement('div');
    el.id = ID;
    el.style.cssText = [
      'position:fixed',
      'right:20px',
      'bottom:20px',
      'width:316px',
      'z-index:2147483646',
      'background:rgba(22,22,26,0.95)',
      'backdrop-filter:blur(14px)',
      'border:1px solid rgba(255,255,255,0.14)',
      'border-radius:12px',
      'box-shadow:0 12px 36px rgba(0,0,0,0.5)',
      'color:#f3f4f6',
      'font-family:system-ui,-apple-system,"Segoe UI",sans-serif',
      'font-size:12px',
      'line-height:1.45',
      'padding:14px 16px',
      'user-select:text'
    ].join(';');
    document.body.appendChild(el);
  }}

  const esc = s => (s === null || s === undefined ? '' : String(s)).replace(/[&<>"]/g, c => ({{'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;'}}[c]));
  const pctNum = s => {{
    const m = String(s || '').match(/(\\d+(?:\\.\\d+)?)%/);
    return m ? Math.min(100, Math.max(0, parseFloat(m[1]))) : 0;
  }};

  const header = `
    <div style="display:flex;align-items:center;justify-content:space-between;margin-bottom:10px;">
      <div style="font-weight:600;font-size:13px;letter-spacing:0.2px;color:#fff;">
        Gemini 网页端额度 · GemLatch
      </div>
      <div style="display:flex;gap:6px;">
        <button id="gl-w-refresh" style="background:rgba(255,255,255,0.08);border:1px solid rgba(255,255,255,0.14);color:#e5e7eb;border-radius:6px;padding:2px 8px;font-size:11px;cursor:pointer;">刷新</button>
        <button id="gl-w-close" style="background:rgba(255,255,255,0.08);border:1px solid rgba(255,255,255,0.14);color:#e5e7eb;border-radius:6px;padding:2px 7px;font-size:11px;cursor:pointer;">×</button>
      </div>
    </div>
  `;

  if (payload.state === 'loading') {{
    el.innerHTML = header + `<div style="color:#9ca3af;padding:10px 0;">正在从 Chrome CDP (${{esc(payload.cdp_port)}}) 按需抓取网页端额度...</div>`;
  }} else if (payload.state === 'error') {{
    el.innerHTML = header + `<div style="color:#f87171;padding:6px 0;">抓取失败: ${{esc(payload.data.error)}}</div>`;
  }} else {{
    const d = payload.data;
    const w = d.web || {{}};
    const s = w.summary || {{}};
    const p5 = pctNum(s.five_hour_used);
    const pw = pctNum(s.weekly_used);
    const acc = (w.account || '').replace(/^Google Account:\s*/i, '');
    const l = d.local || {{}};

    el.innerHTML = header + `
      <div style="font-size:11px;color:#9ca3af;margin-bottom:10px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis;" title="${{esc(acc)}}">
        ${{esc(acc || '已连接 Gemini Web')}}
      </div>

      <div style="margin-bottom:10px;">
        <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span style="color:#d1d5db;">5 小时额度</span>
          <span style="font-weight:600;color:#60a5fa;">${{esc(s.five_hour_used || 'N/A')}}</span>
        </div>
        <div style="height:6px;background:rgba(255,255,255,0.1);border-radius:999px;overflow:hidden;">
          <div style="height:100%;width:${{p5}}%;background:linear-gradient(90deg,#3b82f6,#60a5fa);border-radius:999px;"></div>
        </div>
        <div style="font-size:11px;color:#9ca3af;margin-top:3px;">${{esc(s.five_hour_resets || '')}}</div>
      </div>

      <div style="margin-bottom:11px;">
        <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span style="color:#d1d5db;">周额度</span>
          <span style="font-weight:600;color:#34d399;">${{esc(s.weekly_used || 'N/A')}}</span>
        </div>
        <div style="height:6px;background:rgba(255,255,255,0.1);border-radius:999px;overflow:hidden;">
          <div style="height:100%;width:${{pw}}%;background:linear-gradient(90deg,#10b981,#34d399);border-radius:999px;"></div>
        </div>
        <div style="font-size:11px;color:#9ca3af;margin-top:3px;">${{esc(s.weekly_resets || '')}}</div>
      </div>

      <div style="border-top:1px solid rgba(255,255,255,0.1);padding-top:8px;display:flex;justify-content:space-between;font-size:11px;color:#9ca3af;">
        <span>活跃委派: <b style="color:#f3f4f6;">${{esc(l.active_tasks)}}</b></span>
        <span>批次数: <b style="color:#f3f4f6;">${{esc(l.batch_count)}}</b></span>
        <span>更新: ${{esc(d.updated_at)}}</span>
      </div>
    `;
  }}

  const btnR = el.querySelector('#gl-w-refresh');
  if (btnR) btnR.onclick = () => {{ window.__gemlatchWidgetRefresh = true; }};
  const btnC = el.querySelector('#gl-w-close');
  if (btnC) btnC.onclick = () => {{ window.__gemlatchWidgetDismissed = true; el.remove(); }};
  return 'rendered';
}})()
"""


def find_antigravity_ws(agy_cdp_port: int = AGY_CDP_PORT, gem_cdp_port: int = GEM_CDP_PORT) -> str | None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    candidates = [agy_cdp_port] + [p for p in range(9210, 9236) if p not in (agy_cdp_port, gem_cdp_port)]
    for port in candidates:
        try:
            with opener.open(f"http://127.0.0.1:{port}/json/list", timeout=0.35) as r:
                tabs = json.loads(r.read().decode("utf-8"))
            for t in tabs:
                if t.get("type") == "page" and "Antigravity" in (t.get("title") or "") and str(t.get("url") or "").startswith("http://127.0.0.1:"):
                    return t.get("webSocketDebuggerUrl")
        except Exception:
            continue
    return None


def parse_local_stats(raw: dict) -> dict:
    active_tasks = 0
    batch_count = 0
    try:
        st = json.loads(raw.get("status") or "{}")
        active_tasks = len(st.get("active_task_ids") or [])
    except Exception:
        pass
    try:
        bs = json.loads(raw.get("batch_summary") or "[]")
        batch_count = len(bs) if isinstance(bs, list) else 0
    except Exception:
        pass
    return {"active_tasks": active_tasks, "batch_count": batch_count}


def fetch_snapshot() -> dict:
    web = probe_web_usage()
    local_raw = probe_gemlatch_local()
    return {
        "web": web,
        "local": parse_local_stats(local_raw),
        "updated_at": time.strftime("%H:%M:%S"),
    }


def show_native_popup():
    """Zero-CDP borderless dark floating card triggered by Ctrl+Alt+G."""
    try:
        import tkinter as tk
    except Exception:
        return

    root = tk.Tk()
    root.overrideredirect(True)
    root.attributes("-topmost", True)
    root.configure(bg="#18181b")

    w, h = 320, 210
    sw = root.winfo_screenwidth()
    sh = root.winfo_screenheight()
    root.geometry(f"{w}x{h}+{sw - w - 24}+{sh - h - 64}")

    frame = tk.Frame(root, bg="#18181b", highlightbackground="#3f3f46", highlightthickness=1, padx=14, pady=12)
    frame.pack(fill="both", expand=True)

    top = tk.Frame(frame, bg="#18181b")
    top.pack(fill="x")
    tk.Label(top, text="Gemini 网页端额度 · GemLatch", fg="#fafafa", bg="#18181b", font=("Segoe UI", 10, "bold")).pack(side="left")
    tk.Button(top, text="×", command=root.destroy, fg="#e4e4e7", bg="#27272a", bd=0, padx=7, cursor="hand2").pack(side="right")

    body_var = tk.StringVar(value="正在从无头 Chrome (9229) 按需抓取额度...")
    lbl = tk.Label(frame, textvariable=body_var, fg="#d4d4d8", bg="#18181b", justify="left", anchor="nw", font=("Segoe UI", 9))
    lbl.pack(fill="both", expand=True, pady=(10, 0))

    def load():
        try:
            snap = fetch_snapshot()
            wdata = snap.get("web") or {}
            s = wdata.get("summary") or {}
            acc = (wdata.get("account") or "").replace("Google Account: ", "")
            loc = snap.get("local") or {}
            txt = (
                f"账号: {acc}\n\n"
                f"5 小时额度: {s.get('five_hour_used') or 'N/A'}  ({s.get('five_hour_resets') or ''})\n"
                f"周额度:     {s.get('weekly_used') or 'N/A'}  ({s.get('weekly_resets') or ''})\n\n"
                f"活跃委派: {loc.get('active_tasks', 0)}   批次数: {loc.get('batch_count', 0)}   更新: {snap.get('updated_at')}"
            )
        except Exception as e:
            txt = f"抓取失败: {e}"
        try:
            root.after(0, lambda: body_var.set(txt))
        except Exception:
            pass

    threading.Thread(target=load, daemon=True).start()
    root.bind("<Escape>", lambda _e: root.destroy())
    root.mainloop()


def hotkey_loop():
    """Windows global hotkey Ctrl+Alt+G (0% CPU) for instant on-demand quota card."""
    if os.name != "nt":
        return
    user32 = ctypes.windll.user32
    MOD_ALT = 0x0001
    MOD_CONTROL = 0x0002
    VK_G = 0x47
    WM_HOTKEY = 0x0312
    HOTKEY_ID = 0x474C
    if not user32.RegisterHotKey(None, HOTKEY_ID, MOD_CONTROL | MOD_ALT, VK_G):
        return
    msg = ctypes.wintypes.MSG()
    try:
        while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) != 0:
            if msg.message == WM_HOTKEY and msg.wParam == HOTKEY_ID:
                threading.Thread(target=show_native_popup, daemon=True).start()
    finally:
        user32.UnregisterHotKey(None, HOTKEY_ID)


def main():
    parser = argparse.ArgumentParser(description="Antigravity Usage page floating Gemini Web quota widget daemon")
    parser.add_argument("--agy-cdp-port", type=int, default=AGY_CDP_PORT)
    parser.add_argument("--cdp-port", type=int, default=GEM_CDP_PORT)
    args = parser.parse_args()

    threading.Thread(target=hotkey_loop, daemon=True).start()

    cdp = None
    current_ws = None
    was_on_usage = False

    while True:
        try:
            ws = find_antigravity_ws(args.agy_cdp_port, args.cdp_port)
            if not ws:
                if cdp:
                    cdp.close()
                    cdp = None
                    current_ws = None
                was_on_usage = False
                time.sleep(2.5)
                continue

            if ws != current_ws or cdp is None:
                if cdp:
                    cdp.close()
                cdp = SimpleCDP(ws, timeout=5.0)
                current_ws = ws
                was_on_usage = False

            res = cdp.call("Runtime.evaluate", {"expression": DETECT_JS, "returnByValue": True})
            val = res.get("result", {}).get("result", {}).get("value")
            if not val:
                time.sleep(POLL_INTERVAL)
                continue
            st = json.loads(val)
            on_usage = bool(st.get("onUsage"))
            refresh = bool(st.get("refresh"))
            dismissed = bool(st.get("dismissed"))

            if on_usage and ((not was_on_usage and not dismissed) or refresh):
                cdp.call("Runtime.evaluate", {"expression": build_render_js("loading", cdp_port=args.cdp_port), "returnByValue": True})
                try:
                    snap = fetch_snapshot()
                    chk_res = cdp.call("Runtime.evaluate", {"expression": DETECT_JS, "returnByValue": True})
                    chk_val = chk_res.get("result", {}).get("result", {}).get("value")
                    chk = json.loads(chk_val) if chk_val else {}
                    if chk.get("onUsage") and not chk.get("dismissed"):
                        cdp.call("Runtime.evaluate", {"expression": build_render_js("ready", snap, cdp_port=args.cdp_port), "returnByValue": True})
                        was_on_usage = True
                    else:
                        cdp.call("Runtime.evaluate", {"expression": build_render_js("hide"), "returnByValue": True})
                        was_on_usage = False
                except Exception as e:
                    chk_res = cdp.call("Runtime.evaluate", {"expression": DETECT_JS, "returnByValue": True})
                    chk_val = chk_res.get("result", {}).get("result", {}).get("value")
                    chk = json.loads(chk_val) if chk_val else {}
                    if chk.get("onUsage") and not chk.get("dismissed"):
                        cdp.call("Runtime.evaluate", {"expression": build_render_js("error", {"error": str(e)}, cdp_port=args.cdp_port), "returnByValue": True})
                        was_on_usage = True
                    else:
                        was_on_usage = False
            elif not on_usage and was_on_usage:
                cdp.call("Runtime.evaluate", {"expression": build_render_js("hide"), "returnByValue": True})
                was_on_usage = False

        except Exception:
            if cdp:
                cdp.close()
                cdp = None
                current_ws = None
            was_on_usage = False
            time.sleep(2.5)
            continue

        time.sleep(POLL_INTERVAL)


if __name__ == "__main__":
    main()
