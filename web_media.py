#!/usr/bin/env python3
"""
Gemini Web headless media generator (Image & Music) via local Chrome CDP.
Reuses your logged-in Gemini Web Pro/Ultra session with zero extra API cost.
Zero external dependencies (Python 3.10+ stdlib only).

Usage:
  python web_media.py image --prompt "a minimalist cyberpunk desk" --out "./out.png"
  python web_media.py music --prompt "ambient synthwave loop, 110bpm" --out "./out.mp3"
"""
import argparse
import base64
import json
import os
import sys
import time
import urllib.parse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT, SimpleCDP, cdp_get_json, close_cdp_tab


def click_xy(cdp: SimpleCDP, x: float, y: float):
    cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def send_prompt(cdp: SimpleCDP, prompt: str):
    box_js = r"""
    (() => {
      const ed = document.querySelector('div.ql-editor[contenteditable="true"], rich-textarea div[contenteditable="true"], [role="textbox"][contenteditable="true"]');
      if (!ed) return null;
      const r = ed.getBoundingClientRect();
      return JSON.stringify({ x: r.left + Math.min(40, r.width / 2), y: r.top + r.height / 2 });
    })()
    """
    raw_box = cdp.call("Runtime.evaluate", {"expression": box_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
    if not raw_box:
        raise RuntimeError("Gemini input editor not found")
    box = json.loads(raw_box)
    click_xy(cdp, box["x"], box["y"])
    time.sleep(0.3)
    cdp.call("Input.insertText", {"text": prompt})
    time.sleep(0.6)

    btn_js = r"""
    (() => {
      const btn = document.querySelector('button[aria-label*="Send" i], button.send-button, button[mattooltip*="Send" i]');
      if (!btn || btn.disabled) return null;
      const r = btn.getBoundingClientRect();
      return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
    })()
    """
    raw_btn = cdp.call("Runtime.evaluate", {"expression": btn_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
    if raw_btn:
        bb = json.loads(raw_btn)
        click_xy(cdp, bb["x"], bb["y"])
    else:
        cdp.call("Input.dispatchKeyEvent", {"type": "keyDown", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})
        cdp.call("Input.dispatchKeyEvent", {"type": "keyUp", "key": "Enter", "code": "Enter", "windowsVirtualKeyCode": 13, "nativeVirtualKeyCode": 13})


def wait_and_fetch_media(cdp: SimpleCDP, kind: str, timeout_sec: int = 180) -> tuple[bytes, str]:
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if kind == "image":
            js_find = r"""
            (async () => {
              const imgs = Array.from(document.querySelectorAll('img')).filter(img => {
                const src = img.currentSrc || img.src || '';
                const w = img.naturalWidth || 0;
                const h = img.naturalHeight || 0;
                return w >= 256 && h >= 256 && (
                  src.includes('googleusercontent.com') ||
                  src.startsWith('blob:') ||
                  src.startsWith('data:image/')
                ) && !src.includes('=s32') && !src.includes('=s64') && !src.includes('photo.jpg');
              });
              if (!imgs.length) return JSON.stringify({ ready: false });
              const img = imgs[imgs.length - 1];
              const src = img.currentSrc || img.src;
              try {
                const resp = await fetch(src);
                const blob = await resp.blob();
                const arr = new Uint8Array(await blob.arrayBuffer());
                let bin = '';
                for (let i = 0; i < arr.length; i += 8192) {
                  bin += String.fromCharCode(...arr.subarray(i, i + 8192));
                }
                return JSON.stringify({ ready: true, mime: blob.type || 'image/png', b64: btoa(bin) });
              } catch (e) {
                return JSON.stringify({ ready: false, err: String(e) });
              }
            })()
            """
        else:
            js_find = r"""
            (async () => {
              const els = Array.from(document.querySelectorAll('audio, audio source, video, a[download]'));
              let src = '';
              for (const el of els.reverse()) {
                const s = el.currentSrc || el.src || el.getAttribute('href') || '';
                if (s && (s.startsWith('blob:') || s.startsWith('data:audio/') || s.includes('audio') || s.includes('googleusercontent.com'))) {
                  src = s;
                  break;
                }
              }
              if (!src) return JSON.stringify({ ready: false });
              try {
                const resp = await fetch(src);
                const blob = await resp.blob();
                const arr = new Uint8Array(await blob.arrayBuffer());
                let bin = '';
                for (let i = 0; i < arr.length; i += 8192) {
                  bin += String.fromCharCode(...arr.subarray(i, i + 8192));
                }
                return JSON.stringify({ ready: true, mime: blob.type || 'audio/mpeg', b64: btoa(bin) });
              } catch (e) {
                return JSON.stringify({ ready: false, err: String(e) });
              }
            })()
            """
        r = cdp.call("Runtime.evaluate", {"expression": js_find, "awaitPromise": True, "returnByValue": True})
        val = r.get("result", {}).get("result", {}).get("value")
        if val:
            parsed = json.loads(val)
            if parsed.get("ready") and parsed.get("b64"):
                return base64.b64decode(parsed["b64"]), parsed.get("mime", "")
        time.sleep(2.5)
    raise TimeoutError(f"Timed out after {timeout_sec}s waiting for Gemini Web {kind} output")


def main():
    parser = argparse.ArgumentParser(description="Generate image or music via headless Gemini Web CDP")
    parser.add_argument("kind", choices=["image", "music"])
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    full_prompt = args.prompt
    if args.kind == "image" and not any(k in full_prompt.lower() for k in ("generate an image", "draw", "create an image", "画", "生图", "生成图片")):
        full_prompt = f"Generate an image: {full_prompt}"
    elif args.kind == "music" and not any(k in full_prompt.lower() for k in ("generate music", "create a song", "create music", "生成音乐", "作曲", "配乐")):
        full_prompt = f"Generate music: {full_prompt}"

    target_url = "https://gemini.google.com/app?hl=en"
    tab = cdp_get_json("/json/new?" + urllib.parse.quote(target_url, safe=""), method="PUT", cdp_port=args.cdp_port)
    tab_id = tab["id"]
    cdp = None
    try:
        cdp = SimpleCDP(tab["webSocketDebuggerUrl"], timeout=30.0)
        time.sleep(4.0)
        send_prompt(cdp, full_prompt)
        data, mime = wait_and_fetch_media(cdp, args.kind, timeout_sec=args.timeout)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(data)
        print(json.dumps({"ok": True, "kind": args.kind, "out": os.path.abspath(args.out), "bytes": len(data), "mime": mime}, ensure_ascii=False))
    finally:
        if cdp:
            cdp.close()
        close_cdp_tab(tab_id, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
