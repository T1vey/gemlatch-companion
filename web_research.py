#!/usr/bin/env python3
"""
Gemini Web headless Google-grounded Search, Deep Research & Arbitrary-File Task runner via Chrome CDP.
- Supports arbitrary local reference files via repeatable --attach <FILE> (PDF, DOCX, PPTX, XLSX,
  TXT, code, PNG/JPG/WebP, MP3/WAV, MP4, etc.).
- Automatically switches to Gemini Web 'Task' mode when document attachments are present so
  non-image files upload & process reliably without Chat-mode ProcessFile errors.
Zero external dependencies (stdlib only).

Usage:
  python web_research.py --mode search --query "latest Python 3.14 release features"
  python web_research.py --mode search --attach "D:\spec.pdf" --query "verify the benchmarks in this doc"
  python web_research.py --mode task --attach "D:\paper.pdf" --attach "D:\notes.txt" --query "summarize key differences"
  python web_research.py --mode deep --query "compare Rust async runtimes 2026" --out "D:\out\report.md"
"""
import argparse
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT as CDP_PORT, SimpleCDP
from web_media import _cdp_get_json, attach_files, close_tab, send_prompt, switch_ui_mode

ERROR_MARKERS = (
    "i encountered an error doing what you asked",
    "something went wrong",
    "couldn't process your request",
)


def _extract_reply_from_main(main_text: str) -> str:
    """Extract only the assistant reply from Gemini Web's main innerText."""
    if not main_text:
        return ""
    text = main_text
    # User prompt block ends with copy/edit controls in Gemini Web UI
    marker = "\ncontent_copy\nedit\n"
    idx = text.rfind(marker)
    if idx >= 0:
        text = text[idx + len(marker):]
    else:
        cidx = text.find("Conversation with Gemini")
        if cidx >= 0:
            text = text[cidx + len("Conversation with Gemini"):]
    # Strip trailing composer/footer chrome
    for stop_tok in (
        "\nthumb_up\n",
        "\nplus\nAsk ",
        "\nAsk a follow-up",
        "\nGemini is AI and can make mistakes",
    ):
        sidx = text.find(stop_tok)
        if sidx >= 0:
            text = text[:sidx]
    return text.strip()


def wait_for_response(cdp: SimpleCDP, timeout_sec: int = 120) -> dict:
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
          const mainEl = document.querySelector('main');
          const mainText = mainEl ? (mainEl.innerText || '').trim() : '';
          const links = (last || mainEl) ? Array.from((last || mainEl).querySelectorAll('a[href^="http"]')).filter(a => !/accounts\.google\.com|myaccount\.google\.com|policies\.google\.com/i.test(a.href)).map(a => ({
            text: (a.innerText || '').trim().slice(0, 60),
            href: a.href
          })).slice(0, 20) : [];
          // If Deep Research asks for "Start research" confirmation button, click it automatically
          const startResearch = Array.from(document.querySelectorAll('button')).find(b => /^Start research$/i.test((b.innerText || '').trim()) && !b.disabled);
          if (startResearch) startResearch.click();
          const hasStop = !!(stopBtn && stopBtn.offsetParent !== null);
          const hasSpinner = !!(spinner && spinner.offsetParent !== null);
          return JSON.stringify({ hasStop, hasSpinner, text, mainText, links, clickedStart: !!startResearch });
        })()
        """
        r = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
        val = r.get("result", {}).get("result", {}).get("value")
        if val:
            d = json.loads(val)
            txt = d.get("text", "") or _extract_reply_from_main(d.get("mainText", ""))
            low = txt.lower()
            still_thinking = (not txt) or bool(low == "thinking…" or low == "thinking..." or low.endswith("\nthinking…") or low.endswith("\nthinking..."))
            if any(err in low for err in ERROR_MARKERS):
                return {"text": txt, "links": [], "error": txt}
            generating = d.get("hasStop") or d.get("hasSpinner") or still_thinking
            if not still_thinking and len(txt) >= 2:
                if txt == last_text:
                    stable_ticks += 1
                    # Return once not generating (2 ticks) or stable for 4 ticks (8s) if stop icon lingers in Task mode
                    if (not generating and stable_ticks >= 2) or stable_ticks >= 4:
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
    parser = argparse.ArgumentParser(description="Run grounded Search, Deep Research, or Task analysis on headless Gemini Web")
    parser.add_argument("--mode", choices=["search", "deep", "task"], default="search")
    parser.add_argument("--query", required=True)
    parser.add_argument("--attach", action="append", default=[], help="Local reference file to upload (repeatable)")
    parser.add_argument("--out", default="")
    parser.add_argument("--cdp-port", type=int, default=CDP_PORT)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    target_url = "https://gemini.google.com/app?hl=en"
    tab = _cdp_get_json("/json/new?" + urllib.parse.quote(target_url, safe=""), cdp_port=args.cdp_port, method="PUT")
    tid = tab["id"]
    cdp = None
    t0 = time.time()
    try:
        cdp = SimpleCDP(tab["webSocketDebuggerUrl"], timeout=30.0)
        cdp.call("Runtime.enable")
        time.sleep(4.0)

        # Gemini Web's new UI processes document attachments reliably in Task mode
        ui_mode_switched = False
        if args.mode == "task" or (args.attach and args.mode == "search"):
            ui_mode_switched = switch_ui_mode(cdp, "Task")

        attached = attach_files(cdp, args.attach) if args.attach else []

        deep_activated = False
        if args.mode == "deep":
            deep_activated = activate_deep_research(cdp)
            time.sleep(0.8)
            prompt = args.query
        elif args.mode == "task":
            prompt = args.query
        elif attached:
            prompt = f"Reference the attached file(s) and use Google Search to verify up-to-date facts with source URLs. Answer concisely in Chinese: {args.query}"
        else:
            prompt = f"Use Google Search to verify up-to-date facts and include source URLs. Answer concisely in Chinese: {args.query}"

        send_prompt(cdp, prompt)
        res = wait_for_response(cdp, timeout_sec=args.timeout)
        elapsed = round(time.time() - t0, 1)
        ok = (not res.get("timed_out", False)) and (not res.get("error")) and bool(res.get("text"))
        out_obj = {
            "ok": ok,
            "mode": args.mode,
            "ui_task_mode": ui_mode_switched,
            "deep_activated": deep_activated,
            "elapsed_sec": elapsed,
            "links_count": len(res.get("links", [])),
            "links": res.get("links", [])[:10],
            "text": res.get("text", ""),
        }
        if attached:
            out_obj["attached"] = attached
        if res.get("error"):
            out_obj["error"] = res["error"]
        if args.out and ok:
            os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
            with open(args.out, "w", encoding="utf-8") as f:
                f.write(out_obj["text"])
            out_obj["saved_to"] = os.path.abspath(args.out)
        print(json.dumps(out_obj, ensure_ascii=False, indent=2))
        if not ok:
            sys.exit(1)
    finally:
        if cdp:
            cdp.close()
        close_tab(tid, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
