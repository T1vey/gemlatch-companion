#!/usr/bin/env python3
"""
Optional headless Chrome CDP watcher that automatically clicks 'Always allow' or 'Allow'
on Gemini Web MCP tool approval cards. Use only with a strict GemLatch allowlist.toml.
Zero external dependencies (stdlib only).
"""
import argparse
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT, SimpleCDP, cdp_get_json

APPROVE_JS = r"""
(() => {
  const btns = [];
  function walk(root) {
    for (const b of root.querySelectorAll('button, [role="button"]')) {
      if (b.disabled) continue;
      const r = b.getBoundingClientRect();
      if (r.width > 0 && r.height > 0) btns.push(b);
    }
    for (const el of root.querySelectorAll('*')) {
      if (el.shadowRoot) walk(el.shadowRoot);
    }
  }
  walk(document);
  const hasDeny = btns.some(b => /^(Deny|Don't allow|Decline)$/i.test((b.innerText || '').trim()));
  if (!hasDeny) return 'IDLE';

  const alwaysBtn = btns.find(b => /^Always allow$/i.test((b.innerText || '').trim()));
  if (alwaysBtn) {
    alwaysBtn.click();
    return 'CLICKED:Always allow';
  }
  const allowBtn = btns.find(b => /^(Allow|Allow once|Allow for this chat)$/i.test((b.innerText || '').trim()));
  if (allowBtn) {
    allowBtn.click();
    return 'CLICKED:' + (allowBtn.innerText || '').trim();
  }
  return 'IDLE';
})()
"""


def scan_once(cdp_port: int):
    tabs = cdp_get_json("/json/list", cdp_port=cdp_port)
    for t in tabs:
        if t.get("type") != "page":
            continue
        url = t.get("url") or ""
        if "gemini.google.com/app" not in url:
            continue
        ws = t.get("webSocketDebuggerUrl")
        if not ws:
            continue
        cdp = None
        try:
            cdp = SimpleCDP(ws, timeout=4.0)
            r = cdp.call("Runtime.evaluate", {"expression": APPROVE_JS, "returnByValue": True})
            val = r.get("result", {}).get("result", {}).get("value")
            if val and val.startswith("CLICKED:"):
                print(f"[{time.strftime('%H:%M:%S')}] {val} on {url}", flush=True)
        except Exception:
            pass
        finally:
            if cdp:
                cdp.close()


def main():
    parser = argparse.ArgumentParser(description="Optional auto-approve daemon for headless Gemini Web MCP cards")
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--interval", type=float, default=1.5)
    args = parser.parse_args()

    while True:
        try:
            scan_once(args.cdp_port)
        except Exception:
            pass
        time.sleep(args.interval)


if __name__ == "__main__":
    main()
