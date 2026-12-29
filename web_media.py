#!/usr/bin/env python3
"""
Gemini Web headless media generator (Image & Music) via local Chrome CDP.
- Recursively traverses Shadow DOM to locate rendered <img> / <audio> / <video> elements.
- Supports lh3.google.com/gg/, lh3.google.com/gg-dl/, googleusercontent.com, ggpht.com,
  googleapis.com, blob:, and data: URLs.
- Bypasses browser CORS and 302 cross-host redirect 403s by opening the media URL in a
  temporary same-origin CDP tab and calling fetch(location.href, {credentials: 'include'}).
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


def fetch_via_same_origin_tab(url: str, cdp_port: int = DEFAULT_CDP_PORT) -> tuple[bytes, str]:
    """Open media URL in a temporary CDP tab so Chrome handles 302 redirects & cookies, then same-origin fetch."""
    mtab = cdp_get_json("/json/new?" + urllib.parse.quote(url, safe=""), method="PUT", cdp_port=cdp_port)
    mtid = mtab["id"]
    mcdp = SimpleCDP(mtab["webSocketDebuggerUrl"], timeout=45.0)
    try:
        time.sleep(3.0)
        fetch_js = r"""
        (async () => {
          const resp = await fetch(location.href, { credentials: 'include' });
          if (!resp.ok) return JSON.stringify({ ok: false, status: resp.status });
          const blob = await resp.blob();
          const arr = new Uint8Array(await blob.arrayBuffer());
          let bin = '';
          for (let i = 0; i < arr.length; i += 8192) {
            bin += String.fromCharCode(...arr.subarray(i, i + 8192));
          }
          return JSON.stringify({ ok: true, status: resp.status, mime: blob.type || 'application/octet-stream', b64: btoa(bin) });
        })()
        """
        r = mcdp.call("Runtime.evaluate", {"expression": fetch_js, "awaitPromise": True, "returnByValue": True}, timeout=40.0)
        val = r.get("result", {}).get("result", {}).get("value")
        if not val:
            raise RuntimeError("Empty response from same-origin fetch")
        parsed = json.loads(val)
        if not parsed.get("ok") or not parsed.get("b64"):
            raise RuntimeError(f"Same-origin fetch failed: status={parsed.get('status')}")
        return base64.b64decode(parsed["b64"]), parsed.get("mime", "application/octet-stream")
    finally:
        mcdp.close()
        close_cdp_tab(mtid, cdp_port=cdp_port)


def wait_and_fetch_media(cdp: SimpleCDP, kind: str, timeout_sec: int = 180, cdp_port: int = DEFAULT_CDP_PORT) -> tuple[bytes, str, str]:
    deadline = time.time() + timeout_sec
    failed_urls: set[str] = set()
    while time.time() < deadline:
        if kind == "image":
            js_find = r"""
            (async () => {
              const found = [];
              function walk(root) {
                for (const img of root.querySelectorAll('img')) {
                  if (!img.complete) continue;
                  const src = img.currentSrc || img.src || '';
                  const w = img.naturalWidth || 0;
                  const h = img.naturalHeight || 0;
                  if (w < 256 || h < 256) continue;
                  if (!src || src.includes('=s32') || src.includes('=s64') || src.includes('photo.jpg') || src.endsWith('.svg')) continue;
                  if (
                    src.includes('lh3.google.com') ||
                    src.includes('googleusercontent.com') ||
                    src.includes('ggpht.com') ||
                    src.includes('googleapis.com') ||
                    src.startsWith('blob:') ||
                    src.startsWith('data:image/')
                  ) {
                    found.push({ src, w, h });
                  }
                }
                for (const el of root.querySelectorAll('*')) {
                  if (el.shadowRoot) walk(el.shadowRoot);
                }
              }
              walk(document);
              if (!found.length) return JSON.stringify({ ready: false });
              const item = found[found.length - 1];
              const src = item.src;
              if (src.startsWith('data:image/')) {
                const idx = src.indexOf(',');
                const mime = src.slice(5, src.indexOf(';')) || 'image/png';
                return JSON.stringify({ ready: true, mode: 'inline', mime, b64: src.slice(idx + 1), src });
              }
              if (src.startsWith('blob:')) {
                try {
                  const resp = await fetch(src);
                  const blob = await resp.blob();
                  const arr = new Uint8Array(await blob.arrayBuffer());
                  let bin = '';
                  for (let i = 0; i < arr.length; i += 8192) {
                    bin += String.fromCharCode(...arr.subarray(i, i + 8192));
                  }
                  return JSON.stringify({ ready: true, mode: 'blob', mime: blob.type || 'image/png', b64: btoa(bin), src });
                } catch (e) {
                  return JSON.stringify({ ready: false, err: String(e) });
                }
              }
              return JSON.stringify({ ready: true, mode: 'same_origin_tab', src, w: item.w, h: item.h });
            })()
            """
        else:
            js_find = r"""
            (async () => {
              const found = [];
              function walk(root) {
                for (const el of root.querySelectorAll('audio, audio source, video, video source, a[download]')) {
                  const s = el.currentSrc || el.src || el.getAttribute('href') || '';
                  if (s && (
                    s.startsWith('blob:') ||
                    s.startsWith('data:audio/') ||
                    s.includes('lh3.google.com') ||
                    s.includes('googleusercontent.com') ||
                    s.includes('googleapis.com') ||
                    s.includes('audio')
                  )) {
                    found.push(s);
                  }
                }
                for (const el of root.querySelectorAll('*')) {
                  if (el.shadowRoot) walk(el.shadowRoot);
                }
              }
              walk(document);
              if (!found.length) return JSON.stringify({ ready: false });
              const src = found[found.length - 1];
              if (src.startsWith('data:audio/')) {
                const idx = src.indexOf(',');
                const mime = src.slice(5, src.indexOf(';')) || 'audio/mpeg';
                return JSON.stringify({ ready: true, mode: 'inline', mime, b64: src.slice(idx + 1), src });
              }
              if (src.startsWith('blob:')) {
                try {
                  const resp = await fetch(src);
                  const blob = await resp.blob();
                  const arr = new Uint8Array(await blob.arrayBuffer());
                  let bin = '';
                  for (let i = 0; i < arr.length; i += 8192) {
                    bin += String.fromCharCode(...arr.subarray(i, i + 8192));
                  }
                  return JSON.stringify({ ready: true, mode: 'blob', mime: blob.type || 'audio/mpeg', b64: btoa(bin), src });
                } catch (e) {
                  return JSON.stringify({ ready: false, err: String(e) });
                }
              }
              return JSON.stringify({ ready: true, mode: 'same_origin_tab', src });
            })()
            """
        r = cdp.call("Runtime.evaluate", {"expression": js_find, "awaitPromise": True, "returnByValue": True})
        val = r.get("result", {}).get("result", {}).get("value")
        if val:
            parsed = json.loads(val)
            if parsed.get("ready"):
                mode = parsed.get("mode")
                src = parsed.get("src", "")
                if mode in ("inline", "blob") and parsed.get("b64"):
                    return base64.b64decode(parsed["b64"]), parsed.get("mime", ""), mode
                if mode == "same_origin_tab" and src and src not in failed_urls:
                    try:
                        data, mime = fetch_via_same_origin_tab(src, cdp_port=cdp_port)
                        if len(data) > 1024:
                            return data, mime, "same_origin_tab"
                    except Exception:
                        failed_urls.add(src)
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
        data, mime, via = wait_and_fetch_media(cdp, args.kind, timeout_sec=args.timeout, cdp_port=args.cdp_port)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(data)
        print(json.dumps({"ok": True, "kind": args.kind, "out": os.path.abspath(args.out), "bytes": len(data), "mime": mime, "via": via}, ensure_ascii=False))
    finally:
        if cdp:
            cdp.close()
        close_cdp_tab(tab_id, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
