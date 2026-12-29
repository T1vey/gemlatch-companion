#!/usr/bin/env python3
"""
Gemini Web headless media generator (Image & Music) via local Chrome CDP.
- Primary capture: Network.enable intercepts lh3.google.com/gg(-dl)/ and media responses
  and reads exact original bytes via Network.getResponseBody (100% original resolution,
  zero CORS, zero Referer/302 403, zero extra network requests).
- Secondary fallback: Shadow DOM traversal + in-page fetch for blob:/data: URLs.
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
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT as CDP_PORT, SimpleCDP, cdp_get_json


def close_tab(tab_id: str, cdp_port: int = CDP_PORT):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        opener.open(f"http://127.0.0.1:{cdp_port}/json/close/{tab_id}", timeout=3).read()
    except Exception:
        pass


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


def _is_target_media_response(kind: str, url: str, mime: str, status: int) -> bool:
    if status != 200 or not url:
        return False
    low_url = url.lower()
    low_mime = (mime or "").lower()
    if any(skip in low_url for skip in ("=s32", "=s64", "=w64", "photo.jpg", ".svg", "gstatic.com/lamda/images", "/ogw/", "/a/acg8")):
        return False
    if kind == "image":
        if "svg" in low_mime:
            return False
        if ("lh3.google.com/gg" in low_url or "googleusercontent.com/gg" in low_url or "/gg-dl/" in low_url) and low_mime.startswith("image/"):
            return True
        if low_mime in ("image/png", "image/jpeg", "image/webp") and any(h in low_url for h in ("lh3.google.com", "googleusercontent.com", "ggpht.com", "googleapis.com")):
            return True
        return False
    else:
        if low_mime.startswith("audio/") or "audio" in low_mime:
            return True
        if ("/gg-dl/" in low_url or "googleapis.com" in low_url or "googleusercontent.com" in low_url) and low_mime in ("application/octet-stream", "video/mp4", "audio/mpeg", "audio/wav", "audio/mp4"):
            return True
        return False


def _try_blob_fallback(cdp: SimpleCDP, kind: str) -> tuple[bytes, str] | None:
    if kind == "image":
        js = r"""
        (async () => {
          const found = [];
          function walk(root) {
            for (const img of root.querySelectorAll('img')) {
              const s = img.currentSrc || img.src || '';
              if (img.complete && img.naturalWidth >= 256 && (s.startsWith('blob:') || s.startsWith('data:image/'))) found.push(s);
            }
            for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
          }
          walk(document);
          if (!found.length) return '';
          const src = found[found.length - 1];
          if (src.startsWith('data:image/')) {
            const idx = src.indexOf(',');
            return JSON.stringify({ mime: src.slice(5, src.indexOf(';')) || 'image/png', b64: src.slice(idx + 1) });
          }
          const resp = await fetch(src);
          const blob = await resp.blob();
          const arr = new Uint8Array(await blob.arrayBuffer());
          let bin = '';
          for (let i = 0; i < arr.length; i += 8192) bin += String.fromCharCode(...arr.subarray(i, i + 8192));
          return JSON.stringify({ mime: blob.type || 'image/png', b64: btoa(bin) });
        })()
        """
    else:
        js = r"""
        (async () => {
          const found = [];
          function walk(root) {
            for (const el of root.querySelectorAll('audio, audio source, video, video source, a[download]')) {
              const s = el.currentSrc || el.src || el.getAttribute('href') || '';
              if (s && (s.startsWith('blob:') || s.startsWith('data:audio/'))) found.push(s);
            }
            for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
          }
          walk(document);
          if (!found.length) return '';
          const src = found[found.length - 1];
          if (src.startsWith('data:audio/')) {
            const idx = src.indexOf(',');
            return JSON.stringify({ mime: src.slice(5, src.indexOf(';')) || 'audio/mpeg', b64: src.slice(idx + 1) });
          }
          const resp = await fetch(src);
          const blob = await resp.blob();
          const arr = new Uint8Array(await blob.arrayBuffer());
          let bin = '';
          for (let i = 0; i < arr.length; i += 8192) bin += String.fromCharCode(...arr.subarray(i, i + 8192));
          return JSON.stringify({ mime: blob.type || 'audio/mpeg', b64: btoa(bin) });
        })()
        """
    r = cdp.call("Runtime.evaluate", {"expression": js, "awaitPromise": True, "returnByValue": True})
    val = r.get("result", {}).get("result", {}).get("value")
    if val:
        parsed = json.loads(val)
        if parsed.get("b64"):
            return base64.b64decode(parsed["b64"]), parsed.get("mime", "application/octet-stream")
    return None


def wait_and_capture_network(cdp: SimpleCDP, kind: str, timeout_sec: int = 180) -> tuple[bytes, str, str]:
    """Capture original media bytes directly from Chrome's network buffer via Network.getResponseBody."""
    deadline = time.time() + timeout_sec
    tracked: dict[str, tuple[str, str]] = {}
    min_bytes = 12000 if kind == "image" else 8192
    last_blob_check = 0.0

    while time.time() < deadline:
        events = cdp.drain_events(timeout=1.5)
        for ev in events:
            method = ev.get("method")
            params = ev.get("params") or {}
            if method == "Network.responseReceived":
                rid = params.get("requestId")
                resp = params.get("response") or {}
                url = resp.get("url", "")
                mime = resp.get("mimeType", "")
                status = int(resp.get("status", 0))
                if rid and _is_target_media_response(kind, url, mime, status):
                    tracked[rid] = (url, mime)
            elif method == "Network.loadingFinished":
                rid = params.get("requestId")
                if rid in tracked:
                    url, mime = tracked.pop(rid)
                    size = float(params.get("encodedDataLength") or 0)
                    if size > 0 and size < min_bytes:
                        continue
                    try:
                        body_res = cdp.call("Network.getResponseBody", {"requestId": rid}, timeout=30.0)
                        res_obj = body_res.get("result") or {}
                        raw_body = res_obj.get("body", "")
                        data = base64.b64decode(raw_body) if res_obj.get("base64Encoded") else raw_body.encode("latin-1")
                        if len(data) >= min_bytes:
                            return data, mime, "network_getResponseBody"
                    except Exception:
                        pass

        # Periodically check blob:/data: fallback (e.g., if audio/image is synthesized as a blob URL)
        now = time.time()
        if now - last_blob_check >= 5.0:
            last_blob_check = now
            try:
                fb = _try_blob_fallback(cdp, kind)
                if fb and len(fb[0]) >= min_bytes:
                    return fb[0], fb[1], "blob_fallback"
            except Exception:
                pass

    raise TimeoutError(f"Timed out after {timeout_sec}s waiting for Gemini Web {kind} output")


def main():
    parser = argparse.ArgumentParser(description="Generate image or music via headless Gemini Web CDP")
    parser.add_argument("kind", choices=["image", "music"])
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--cdp-port", type=int, default=CDP_PORT)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    full_prompt = args.prompt
    if args.kind == "image" and not any(k in full_prompt.lower() for k in ("generate an image", "draw", "create an image", "鐢?, "鐢熷浘", "鐢熸垚鍥剧墖")):
        full_prompt = f"Generate an image: {full_prompt}"
    elif args.kind == "music" and not any(k in full_prompt.lower() for k in ("generate music", "create a song", "create music", "鐢熸垚闊充箰", "浣滄洸", "閰嶄箰")):
        full_prompt = f"Generate music: {full_prompt}"

    target_url = "https://gemini.google.com/app?hl=en"
    tab = cdp_get_json("/json/new?" + urllib.parse.quote(target_url, safe=""), method="PUT")
    tab_id = tab["id"]
    cdp = None
    try:
        cdp = SimpleCDP(tab["webSocketDebuggerUrl"], timeout=30.0)
        time.sleep(4.0)
        # Enable Network interception right before sending prompt so we capture the exact response body
        cdp.call("Network.enable", {"maxTotalBufferSize": 100_000_000, "maxResourceBufferSize": 50_000_000})
        cdp.drain_events(timeout=0.2)
        send_prompt(cdp, full_prompt)
        data, mime, via = wait_and_capture_network(cdp, args.kind, timeout_sec=args.timeout)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(data)
        print(json.dumps({"ok": True, "kind": args.kind, "out": os.path.abspath(args.out), "bytes": len(data), "mime": mime, "via": via}, ensure_ascii=False))
    finally:
        if cdp:
            cdp.close()
        close_tab(tab_id, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
