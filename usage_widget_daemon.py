#!/usr/bin/env python3
"""
Antigravity Settings -> Models & Usage floating widget daemon.
- Watches Antigravity's local Electron CDP (default 127.0.0.1:9222) with near-zero overhead.
- Edge-triggered: only fetches Gemini Web 5h/weekly quota via Chrome CDP (default 127.0.0.1:9229)
  when you open Antigravity's Usage settings view.
- Automatically hides when leaving the Usage view; re-checks UI state to prevent TOCTOU resurrection.
- Zero external Python dependencies (stdlib only).
"""
import argparse
import json
import os
import sys
import time
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import (
    DEFAULT_CDP_PORT,
    DEFAULT_GATEWAY_PORT,
    DEFAULT_GEMLATCH_BIN,
    SimpleCDP,
    probe_gemlatch_local,
    probe_web_usage,
)

DEFAULT_AGY_CDP_PORT = int(os.environ.get("AGY_CDP_PORT", "9222"))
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
      const hasSettingsHeader = /(Models\s*&\s*Usage|妯″瀷涓庣敤閲弢Models\s+and\s+Usage|Usage\s*&?\s*Quota|AI\s+credit\s+overages|Enable\s+AI\s+credit|View\s+Usage|鐢ㄩ噺闄愬埗|閰嶉)/i.test(t);
      const hasQuotaCue = /(5-hour|Weekly|Quota|AI\s+Credits|Models\s*&\s*Usage|閲嶇疆|棰濆害|鐢ㄩ噺)/i.test(t);
      if (hasSettingsHeader && hasQuotaCue) {
        onUsage = true;
        break;
      }
    }
  }
  return JSON.stringify({ onUsage, refresh, dismissed, href });
})()
"""


def build_render_js(state: str, data: dict | None = None, cdp_port: int = DEFAULT_CDP_PORT) -> str:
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
        Gemini Web Quota 路 GemLatch
      </div>
      <div style="display:flex;gap:6px;">
        <button id="gl-w-refresh" style="background:rgba(255,255,255,0.08);border:1px solid rgba(255,255,255,0.14);color:#e5e7eb;border-radius:6px;padding:2px 8px;font-size:11px;cursor:pointer;">鍒锋柊</button>
        <button id="gl-w-close" style="background:rgba(255,255,255,0.08);border:1px solid rgba(255,255,255,0.14);color:#e5e7eb;border-radius:6px;padding:2px 7px;font-size:11px;cursor:pointer;">脳</button>
      </div>
    </div>
  `;

  if (payload.state === 'loading') {{
    el.innerHTML = header + `<div style="color:#9ca3af;padding:10px 0;">姝ｅ湪浠?Chrome CDP (${{esc(payload.cdp_port)}}) 鎸夐渶鎶撳彇缃戦〉绔搴?..</div>`;
  }} else if (payload.state === 'error') {{
    el.innerHTML = header + `<div style="color:#f87171;padding:6px 0;">鎶撳彇澶辫触: ${{esc(payload.data.error)}}</div>`;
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
        ${{esc(acc || 'Connected to Gemini Web')}}
      </div>

      <div style="margin-bottom:10px;">
        <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span style="color:#d1d5db;">5 灏忔椂棰濆害</span>
          <span style="font-weight:600;color:#60a5fa;">${{esc(s.five_hour_used || 'N/A')}}</span>
        </div>
        <div style="height:6px;background:rgba(255,255,255,0.1);border-radius:999px;overflow:hidden;">
          <div style="height:100%;width:${{p5}}%;background:linear-gradient(90deg,#3b82f6,#60a5fa);border-radius:999px;"></div>
        </div>
        <div style="font-size:11px;color:#9ca3af;margin-top:3px;">${{esc(s.five_hour_resets || '')}}</div>
      </div>

      <div style="margin-bottom:11px;">
        <div style="display:flex;justify-content:space-between;margin-bottom:4px;">
          <span style="color:#d1d5db;">鍛ㄩ搴?/span>
          <span style="font-weight:600;color:#34d399;">${{esc(s.weekly_used || 'N/A')}}</span>
        </div>
        <div style="height:6px;background:rgba(255,255,255,0.1);border-radius:999px;overflow:hidden;">
          <div style="height:100%;width:${{pw}}%;background:linear-gradient(90deg,#10b981,#34d399);border-radius:999px;"></div>
        </div>
        <div style="font-size:11px;color:#9ca3af;margin-top:3px;">${{esc(s.weekly_resets || '')}}</div>
      </div>

      <div style="border-top:1px solid rgba(255,255,255,0.1);padding-top:8px;display:flex;justify-content:space-between;font-size:11px;color:#9ca3af;">
        <span>娲昏穬濮旀淳: <b style="color:#f3f4f6;">${{esc(l.active_tasks)}}</b></span>
        <span>鎵规鏁? <b style="color:#f3f4f6;">${{esc(l.batch_count)}}</b></span>
        <span>鏇存柊: ${{esc(d.updated_at)}}</span>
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


def find_antigravity_ws(agy_cdp_port: int, gem_cdp_port: int = DEFAULT_CDP_PORT) -> str | None:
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


def fetch_snapshot(cdp_port: int, gateway_port: int, gemlatch_bin: str) -> dict:
    web = probe_web_usage(cdp_port=cdp_port)
    local_raw = probe_gemlatch_local(gateway_port=gateway_port, gemlatch_bin=gemlatch_bin)
    return {
        "web": web,
        "local": parse_local_stats(local_raw),
        "updated_at": time.strftime("%H:%M:%S"),
    }


def main():
    parser = argparse.ArgumentParser(description="Antigravity Usage page floating Gemini Web quota widget daemon")
    parser.add_argument("--agy-cdp-port", type=int, default=DEFAULT_AGY_CDP_PORT)
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--gateway-port", type=int, default=DEFAULT_GATEWAY_PORT)
    parser.add_argument("--gemlatch-bin", default=DEFAULT_GEMLATCH_BIN)
    args = parser.parse_args()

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
                    snap = fetch_snapshot(args.cdp_port, args.gateway_port, args.gemlatch_bin)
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
