#!/usr/bin/env python3
"""
Gemini Web headless Google-grounded Search & Deep Research runner via Chrome CDP.
Zero external dependencies (Python 3.10+ stdlib only).

Usage:
  python web_research.py --mode search --query "Rust latest stable release features"
  python web_research.py --mode deep --query "Compare Rust async runtimes" --out "./report.md" --timeout 300
"""
import argparse
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT, SimpleCDP, cdp_get_json, close_cdp_tab
from web_media import send_prompt


def wait_for_response(cdp: SimpleCDP, timeout_sec: int = 180) -> dict:
    deadline = time.time() + timeout_sec
    last_text = ""
    stable_ticks = 0
    time.sleep(3.0)
    while time.time() < deadline:
        js = r"""
        (() => {
          const stopBtn = document.querySelector('button[aria-label*="Stop" i], button[mattooltip*="Stop" i], button.stop-button');
          const spinner = document.querySelector('mat-progress-spinner, .thinking-indicator');
          const responses = Array.from(document.querySelectorAll('model-response, message-content, .model-response-text, .response-content'));
          const last = responses.length ? responses[responses.length - 1] : null;
          let text = last ? (last.innerText || '').trim() : '';
          const stillThinking = /(^|\n)Thinking[…\.]{1,3}\s*$/i.test(text);
          const generating = !!(stopBtn && stopBtn.offsetParent !== null) || !!(spinner && spinner.offsetParent !== null) || stillThinking;
          if (!text) {
            const m = document.querySelector('main');
            const mt = m ? (m.innerText || '').trim() : '';
            const idx = mt.indexOf('Conversation with Gemini');
            if (idx >= 0) text = mt.slice(idx + 24).trim();
          }
          const links = last ? Array.from(last.querySelectorAll('a[href^="http"]')).map(a => ({
            text: (a.innerText || '').trim().slice(0, 60),
            href: a.href
          })).slice(0, 20) : [];
          const startResearch = Array.from(document.querySelectorAll('button')).find(b => /^Start research$/i.test((b.innerText || '').trim()) && !b.disabled);
          if (startResearch) startResearch.click();
          return JSON.stringify({ generating, len: text.length, text, links });
        })()
        """
        r = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
        val = r.get("result", {}).get("result", {}).get("value")
        if val:
            d = json.loads(val)
            txt = d.get("text", "")
            if not d.get("generating") and len(txt) > 30:
                if txt == last_text:
                    stable_ticks += 1
                    if stable_ticks >= 2:
                        return {"text": txt, "links": d.get("links", [])}
                else:
                    stable_ticks = 0
                    last_text = txt
            else:
                stable_ticks = 0
                last_text = txt
        time.sleep(2.0)
    return {"text": last_text, "links": [], "timed_out": True}


def activate_deep_research(cdp: SimpleCDP) -> bool:
    js = r"""
    (() => {
      const btn = Array.from(document.querySelectorAll('button, [role="button"], [role="menuitem"]')).find(
        el => /Deep Research/i.test((el.innerText || el.getAttribute('aria-label') || '').trim())
      );
      if (btn) { btn.click(); return 'DIRECT'; }
      const toolsBtn = Array.from(document.querySelectorAll('button')).find(
        el => /Tools|More/i.test((el.innerText || el.getAttribute('aria-label') || '').trim())
      );
      if (toolsBtn) { toolsBtn.click(); return 'OPENED_TOOLS'; }
      return 'NONE';
    })()
    """
    r = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
    if r == "OPENED_TOOLS":
        time.sleep(1.0)
        js2 = r"""
        (() => {
          const btn = Array.from(document.querySelectorAll('button, [role="menuitem"], [role="option"]')).find(
            el => /Deep Research/i.test((el.innerText || '').trim())
          );
          if (btn) { btn.click(); return 'CLICKED'; }
          return 'NOT_FOUND';
        })()
        """
        r2 = cdp.call("Runtime.evaluate", {"expression": js2, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
        return r2 == "CLICKED"
    return r == "DIRECT"


def main():
    parser = argparse.ArgumentParser(description="Run grounded Search or Deep Research on headless Gemini Web")
    parser.add_argument("--mode", choices=["search", "deep"], default="search")
    parser.add_argument("--query", required=True)
    parser.add_argument("--out", default="")
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    target_url = "https://gemini.google.com/app?hl=en"
    tab = cdp_get_json("/json/new?" + urllib.parse.quote(target_url, safe=""), method="PUT", cdp_port=args.cdp_port)
    tid = tab["id"]
    cdp = None
    t0 = time.time()
    try:
        cdp = SimpleCDP(tab["webSocketDebuggerUrl"], timeout=30.0)
        time.sleep(4.0)

        deep_activated = False
        if args.mode == "deep":
            deep_activated = activate_deep_research(cdp)
            time.sleep(0.8)
            prompt = args.query
        else:
            prompt = f"Use Google Search to verify up-to-date facts and include source URLs. Answer concisely: {args.query}"

        send_prompt(cdp, prompt)
        res = wait_for_response(cdp, timeout_sec=args.timeout)
        elapsed = round(time.time() - t0, 1)
        out_obj = {
            "ok": not res.get("timed_out", False) and bool(res.get("text")),
            "mode": args.mode,
            "deep_activated": deep_activated,
            "elapsed_sec": elapsed,
            "links_count": len(res.get("links", [])),
            "links": res.get("links", [])[:10],
            "text": res.get("text", ""),
        }
        if args.out:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(out_obj["text"])
            out_obj["saved_to"] = os.path.abspath(args.out)
        print(json.dumps(out_obj, ensure_ascii=False, indent=2))
    finally:
        if cdp:
            cdp.close()
        close_cdp_tab(tid, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
