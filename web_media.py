#!/usr/bin/env python3
"""
Gemini Web headless media generator (Image & Music) via local Chrome CDP.
- Supports arbitrary local reference files via repeatable --attach <FILE>
  (image-to-image, style transfer, reference image/audio/lyrics for music, etc.).
- Image capture: Network.enable intercepts lh3.google.com/gg(-dl)/ and reads exact
  original bytes via Network.getResponseBody (100% original resolution, zero CORS/403).
- Music capture: Browser-level CDP Browser.setDownloadBehavior(allowAndName) +
  real mouse click on Gemini's "Download music" -> "Audio only / MP3 track" (or Video
  when --out ends with .mp4) to capture the native MP3/MP4 download cleanly.
  Plain-text/lyrics files (.txt/.md/.lrc) are automatically inlined for Music mode
  to avoid Gemini Music tool's document-upload error, while images/audio are uploaded natively.
- Fallback: Shadow DOM traversal + in-page fetch for blob:/data: URLs.
Zero external dependencies (Python 3.10+ stdlib only).

Usage:
  python web_media.py image --prompt "a minimalist cyberpunk desk" --out "./out.png"
  python web_media.py image --attach "./ref.png" --prompt "turn this into watercolor style" --out "./out.png"
  python web_media.py music --prompt "ambient synthwave loop, 110bpm" --out "./out.mp3"
  python web_media.py music --attach "./lyrics.txt" --prompt "indie acoustic ballad, 90bpm" --out "./out.mp3"
"""
import argparse
import base64
import json
import os
import shutil
import sys
import tempfile
import time
import urllib.parse
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from web_quota import DEFAULT_CDP_PORT as CDP_PORT, SimpleCDP

TEXT_REF_EXTS = {".txt", ".md", ".lrc", ".srt", ".vtt", ".json", ".yaml", ".yml", ".csv"}


def _cdp_get_json(path: str, cdp_port: int = CDP_PORT, method: str = "GET"):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{cdp_port}{path}", method=method)
    with opener.open(req, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


def close_tab(tab_id: str, cdp_port: int = CDP_PORT):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        opener.open(f"http://127.0.0.1:{cdp_port}/json/close/{tab_id}", timeout=3).read()
    except Exception:
        pass


def click_xy(cdp: SimpleCDP, x: float, y: float):
    cdp.call("Input.dispatchMouseEvent", {"type": "mousePressed", "x": x, "y": y, "button": "left", "clickCount": 1})
    cdp.call("Input.dispatchMouseEvent", {"type": "mouseReleased", "x": x, "y": y, "button": "left", "clickCount": 1})


def switch_ui_mode(cdp: SimpleCDP, mode: str) -> bool:
    """Switch Gemini Web composer tab between 'Chat' and 'Task' when present."""
    target = mode.strip().lower()
    js = f"""
    (() => {{
      for (const el of document.querySelectorAll('button, [role="tab"]')) {{
        const t = (el.innerText || '').trim().toLowerCase();
        if (t === {json.dumps(target)}) {{
          const r = el.getBoundingClientRect();
          if (r.width > 0 && r.height > 0) {{
            return JSON.stringify({{ x: r.left + r.width / 2, y: r.top + r.height / 2 }});
          }}
        }}
      }}
      return '';
    }})()
    """
    raw = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
    if not raw:
        return False
    pos = json.loads(raw)
    click_xy(cdp, pos["x"], pos["y"])
    time.sleep(0.8)
    return True


def attach_files(cdp: SimpleCDP, files: list[str], timeout_sec: float = 45.0) -> list[str]:
    """Attach one or more local files natively to Gemini Web via CDP file chooser interception."""
    if not files:
        return []
    abs_paths = []
    for p in files:
        ap = os.path.abspath(p)
        if not os.path.isfile(ap):
            raise FileNotFoundError(f"Attachment not found: {ap}")
        abs_paths.append(ap)

    cdp.call("Page.enable")
    cdp.call("DOM.enable")
    cdp.call("Page.setInterceptFileChooserDialog", {"enabled": True})
    cdp.drain_events(timeout=0.1)

    find_plus_js = r"""
    (() => {
      const btns = [];
      function walk(root) {
        for (const b of root.querySelectorAll('button')) {
          const aria = b.getAttribute('aria-label') || '';
          const tip = b.getAttribute('mattooltip') || '';
          if (/open input menu|upload|add file|attach/i.test(aria + ' ' + tip)) {
            const r = b.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) btns.push({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
          }
        }
        for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
      }
      walk(document);
      return btns.length ? JSON.stringify(btns[0]) : '';
    })()
    """

    find_upload_item_js = r"""
    (() => {
      const items = [];
      function walk(root) {
        for (const el of root.querySelectorAll('div, button, [role="menuitem"], li, label')) {
          const t = (el.innerText || '').trim();
          if (/upload file|upload from|add file|from computer/i.test(t) && t.length < 60) {
            const r = el.getBoundingClientRect();
            if (r.width > 10 && r.height > 10) {
              items.push({ len: t.length, x: r.left + r.width / 2, y: r.top + r.height / 2 });
            }
          }
        }
        for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
      }
      walk(document);
      items.sort((a, b) => a.len - b.len);
      return items.length ? JSON.stringify(items[0]) : '';
    })()
    """

    try:
        raw_plus = cdp.call("Runtime.evaluate", {"expression": find_plus_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
        if not raw_plus:
            raise RuntimeError("Gemini upload (+) button not found")
        plus_pos = json.loads(raw_plus)
        click_xy(cdp, plus_pos["x"], plus_pos["y"])
        time.sleep(1.0)

        raw_item = cdp.call("Runtime.evaluate", {"expression": find_upload_item_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
        if not raw_item:
            raise RuntimeError("Gemini 'Upload files' menu item not found")
        item_pos = json.loads(raw_item)
        click_xy(cdp, item_pos["x"], item_pos["y"])

        bnid = None
        chooser_deadline = time.time() + 10.0
        while time.time() < chooser_deadline and bnid is None:
            for ev in cdp.drain_events(timeout=0.4):
                if ev.get("method") == "Page.fileChooserOpened":
                    bnid = (ev.get("params") or {}).get("backendNodeId")
                    break
        if bnid is None:
            raise RuntimeError("File chooser dialog did not open on Gemini Web")

        cdp.call("DOM.setFileInputFiles", {"files": abs_paths, "backendNodeId": bnid})

        # Wait for upload + ProcessFile to settle
        time.sleep(2.5)
        wait_deadline = time.time() + timeout_sec
        check_js = r"""
        (() => {
          const busy = !!document.querySelector('input-area-v2 mat-progress-spinner, input-area-v2 mat-progress-bar, [aria-label*="Uploading" i], .upload-spinner, .file-upload-spinner');
          return JSON.stringify({ busy });
        })()
        """
        stable = 0
        while time.time() < wait_deadline:
            raw_chk = cdp.call("Runtime.evaluate", {"expression": check_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
            if raw_chk:
                st = json.loads(raw_chk)
                if not st.get("busy"):
                    stable += 1
                    if stable >= 2:
                        break
                else:
                    stable = 0
            time.sleep(0.8)
        return abs_paths
    finally:
        try:
            cdp.call("Page.setInterceptFileChooserDialog", {"enabled": False})
        except Exception:
            pass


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


def _is_target_image_response(url: str, mime: str, status: int) -> bool:
    if status != 200 or not url:
        return False
    low_url = url.lower()
    low_mime = (mime or "").lower()
    if any(skip in low_url for skip in ("=s32", "=s64", "=w64", "photo.jpg", ".svg", "gstatic.com/lamda/images", "/ogw/", "/a/acg8")):
        return False
    if "svg" in low_mime:
        return False
    if ("lh3.google.com/gg" in low_url or "googleusercontent.com/gg" in low_url or "/gg-dl/" in low_url) and low_mime.startswith("image/"):
        return True
    if low_mime in ("image/png", "image/jpeg", "image/webp") and any(h in low_url for h in ("lh3.google.com", "googleusercontent.com", "ggpht.com", "googleapis.com")):
        return True
    return False


def _try_blob_fallback(cdp: SimpleCDP, kind: str) -> tuple[bytes, str] | None:
    if kind == "image":
        js = r"""
        (async () => {
          const found = [];
          function walk(root) {
            for (const img of root.querySelectorAll('model-response img, response-container img')) {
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


def _check_generation_state(cdp: SimpleCDP) -> dict:
    """Return whether Gemini Web is still generating and any visible assistant error/text."""
    js = r"""
    (() => {
      const stopBtn = document.querySelector('button[aria-label*="Stop" i], button[mattooltip*="Stop" i], button.stop-button');
      const spinner = document.querySelector('mat-progress-spinner, .thinking-indicator');
      const mainEl = document.querySelector('main');
      const mt = mainEl ? (mainEl.innerText || '') : '';
      const activeText = /(Thinking[…\.]{1,3}|Creating your image|Generating|Making your track)/i.test(mt);
      const hasStop = !!(stopBtn && stopBtn.offsetParent !== null);
      const hasSpinner = !!(spinner && spinner.offsetParent !== null);
      let reply = '';
      const marker = '\ncontent_copy\nedit\n';
      const idx = mt.lastIndexOf(marker);
      if (idx >= 0) {
        reply = mt.slice(idx + marker.length);
        for (const s of ['\nthumb_up\n', '\nDescribe your image', '\nDescribe your track', '\nplus\n', '\nGemini is AI']) {
          const si = reply.indexOf(s);
          if (si >= 0) reply = reply.slice(0, si);
        }
        reply = reply.trim();
      }
      return JSON.stringify({ busy: hasStop || hasSpinner || activeText, reply: reply.slice(0, 300) });
    })()
    """
    raw = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
    return json.loads(raw) if raw else {"busy": True, "reply": ""}


def wait_and_capture_image(cdp: SimpleCDP, timeout_sec: int = 180, has_attach: bool = False) -> tuple[bytes, str, str, str]:
    """Capture original image bytes directly from Chrome's network buffer via Network.getResponseBody."""
    t_start = time.time()
    deadline = t_start + timeout_sec
    tracked: dict[str, tuple[str, str]] = {}
    min_bytes = 12000
    last_check = 0.0
    idle_ticks = 0

    while time.time() < deadline:
        events = cdp.drain_events(timeout=1.5)
        elapsed = time.time() - t_start
        for ev in events:
            method = ev.get("method")
            params = ev.get("params") or {}
            if method == "Network.responseReceived":
                rid = params.get("requestId")
                resp = params.get("response") or {}
                url = resp.get("url", "")
                mime = resp.get("mimeType", "")
                status = int(resp.get("status", 0))
                if rid and _is_target_image_response(url, mime, status):
                    # When --attach is used, skip early lh3.google.com/gg/ echoes of the user's own uploaded image
                    if has_attach and "/gg-dl/" not in url.lower() and elapsed < 6.0:
                        continue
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
                            return data, mime, "network_getResponseBody", ""
                    except Exception:
                        pass

        now = time.time()
        if now - last_check >= 4.0:
            last_check = now
            try:
                fb = _try_blob_fallback(cdp, "image")
                if fb and len(fb[0]) >= min_bytes:
                    return fb[0], fb[1], "blob_fallback", ""
            except Exception:
                pass
            # Fail fast if Gemini already stopped generating without producing any image (refusal / silent drop)
            if now - t_start >= 12.0:
                try:
                    st = _check_generation_state(cdp)
                    if not st.get("busy"):
                        idle_ticks += 1
                        if idle_ticks >= 3:
                            reason = st.get("reply") or "empty response (possible safety filter or silent backend drop)"
                            raise RuntimeError(f"Gemini Web stopped without generating an image: {reason}")
                    else:
                        idle_ticks = 0
                except RuntimeError:
                    raise
                except Exception:
                    pass

    raise TimeoutError(f"Timed out after {timeout_sec}s waiting for Gemini Web image output")


def wait_and_capture_music(cdp: SimpleCDP, cdp_port: int, want_video: bool = False, timeout_sec: int = 180) -> tuple[bytes, str, str, str]:
    """Capture generated music via Browser-level CDP download interception (native MP3 or MP4)."""
    ver = _cdp_get_json("/json/version", cdp_port=cdp_port)
    bcdp = SimpleCDP(ver["webSocketDebuggerUrl"], timeout=20.0)
    tmp_dir = tempfile.mkdtemp(prefix="gemlatch_music_")
    t_start = time.time()
    deadline = t_start + timeout_sec
    last_blob_check = 0.0
    idle_ticks = 0

    find_btn_js = r"""
    (() => {
      const btns = [];
      function walk(root) {
        for (const b of root.querySelectorAll('button')) {
          const aria = b.getAttribute('aria-label') || '';
          const tid = b.getAttribute('data-test-id') || '';
          if (/download\s*music/i.test(aria) || tid === 'download-button') {
            const r = b.getBoundingClientRect();
            if (r.width > 0 && r.height > 0) btns.push(b);
          }
        }
        for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
      }
      walk(document);
      if (!btns.length) return '';
      const b = btns[btns.length - 1];
      b.scrollIntoView({ block: 'center' });
      const r = b.getBoundingClientRect();
      return JSON.stringify({ x: r.left + r.width / 2, y: r.top + r.height / 2 });
    })()
    """

    find_menu_js = r"""
    (() => {
      const hits = [];
      function walk(root) {
        for (const el of root.querySelectorAll('a[role="menuitem"], button[role="menuitem"], [role="menuitem"], .cdk-overlay-pane button')) {
          const t = (el.innerText || '').trim();
          const r = el.getBoundingClientRect();
          if (t && r.width > 10 && r.height > 10) {
            hits.push({ text: t, x: r.left + r.width / 2, y: r.top + r.height / 2 });
          }
        }
        for (const el of root.querySelectorAll('*')) { if (el.shadowRoot) walk(el.shadowRoot); }
      }
      walk(document);
      return JSON.stringify(hits);
    })()
    """

    try:
        bcdp.call("Browser.setDownloadBehavior", {"behavior": "allowAndName", "downloadPath": tmp_dir, "eventsEnabled": True})
        bcdp.drain_events(timeout=0.1)

        while time.time() < deadline:
            raw_btn = cdp.call("Runtime.evaluate", {"expression": find_btn_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
            if raw_btn:
                btn_pos = json.loads(raw_btn)
                time.sleep(0.5)
                click_xy(cdp, btn_pos["x"], btn_pos["y"])
                time.sleep(1.2)

                raw_menu = cdp.call("Runtime.evaluate", {"expression": find_menu_js, "returnByValue": True}).get("result", {}).get("result", {}).get("value")
                items = json.loads(raw_menu) if raw_menu else []
                target = None
                for it in items:
                    low = it["text"].lower()
                    if want_video and ("video" in low or "cover art" in low or "mp4" in low):
                        target = it
                        break
                    if not want_video and ("mp3" in low or "audio only" in low):
                        target = it
                        break
                if not target and items:
                    target = items[-1]

                if target:
                    click_xy(cdp, target["x"], target["y"])
                    dl_deadline = min(deadline, time.time() + 60.0)
                    guid = None
                    suggested = ""
                    while time.time() < dl_deadline:
                        for ev in bcdp.drain_events(timeout=0.5):
                            m = ev.get("method", "")
                            p = ev.get("params") or {}
                            if m == "Browser.downloadWillBegin":
                                guid = p.get("guid")
                                suggested = p.get("suggestedFilename", "")
                            elif m == "Browser.downloadProgress":
                                state = p.get("state")
                                if state == "completed":
                                    fpath = p.get("filePath") or (os.path.join(tmp_dir, guid) if guid else "")
                                    if fpath and os.path.isfile(fpath) and os.path.getsize(fpath) >= 8192:
                                        with open(fpath, "rb") as fp:
                                            data = fp.read()
                                        mime = "video/mp4" if (want_video or suggested.lower().endswith(".mp4")) else "audio/mpeg"
                                        return data, mime, "browser_download", suggested
                                elif state == "canceled":
                                    break
                        files = [f for f in os.listdir(tmp_dir) if not f.endswith(".crdownload")]
                        if files:
                            fpath = os.path.join(tmp_dir, files[0])
                            if os.path.getsize(fpath) >= 8192:
                                time.sleep(0.3)
                                with open(fpath, "rb") as fp:
                                    data = fp.read()
                                mime = "video/mp4" if (want_video or suggested.lower().endswith(".mp4")) else "audio/mpeg"
                                return data, mime, "browser_download", suggested

            now = time.time()
            if now - last_blob_check >= 6.0:
                last_blob_check = now
                try:
                    fb = _try_blob_fallback(cdp, "music")
                    if fb and len(fb[0]) >= 8192:
                        return fb[0], fb[1], "blob_fallback", ""
                except Exception:
                    pass
                if now - t_start >= 18.0:
                    try:
                        st = _check_generation_state(cdp)
                        if not st.get("busy"):
                            idle_ticks += 1
                            if idle_ticks >= 3:
                                reason = st.get("reply") or "empty response (possible safety filter or silent backend drop)"
                                raise RuntimeError(f"Gemini Web stopped without generating music: {reason}")
                        else:
                            idle_ticks = 0
                    except RuntimeError:
                        raise
                    except Exception:
                        pass
            time.sleep(2.0)

        raise TimeoutError(f"Timed out after {timeout_sec}s waiting for Gemini Web music output")
    finally:
        try:
            bcdp.call("Browser.setDownloadBehavior", {"behavior": "default"})
        except Exception:
            pass
        bcdp.close()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def main():
    parser = argparse.ArgumentParser(description="Generate image or music via headless Gemini Web CDP")
    parser.add_argument("kind", choices=["image", "music"])
    parser.add_argument("--prompt", required=True)
    parser.add_argument("--out", required=True)
    parser.add_argument("--attach", action="append", default=[], help="Local reference file to upload (repeatable)")
    parser.add_argument("--cdp-port", type=int, default=CDP_PORT)
    parser.add_argument("--timeout", type=int, default=180)
    args = parser.parse_args()

    full_prompt = args.prompt
    if args.kind == "image" and not any(k in full_prompt.lower() for k in ("generate an image", "draw", "create an image", "画", "生图", "生成图片")):
        full_prompt = f"Generate an image: {full_prompt}"
    elif args.kind == "music" and not any(k in full_prompt.lower() for k in ("generate music", "create a song", "create music", "生成音乐", "作曲", "配乐")):
        full_prompt = f"Generate music: {full_prompt}"

    # For music mode, inline small plain-text/lyrics files into the prompt because Gemini's Music tool
    # only accepts image/audio binary attachments cleanly and errors on raw .txt document uploads.
    native_attach = []
    inlined_refs = []
    for p in args.attach:
        ap = os.path.abspath(p)
        if not os.path.isfile(ap):
            raise FileNotFoundError(f"Attachment not found: {ap}")
        ext = os.path.splitext(ap)[1].lower()
        if args.kind == "music" and ext in TEXT_REF_EXTS and os.path.getsize(ap) <= 16384:
            with open(ap, "r", encoding="utf-8", errors="replace") as fp:
                txt = fp.read().strip()
            inlined_refs.append((ap, txt))
        else:
            native_attach.append(ap)

    if inlined_refs:
        ref_blocks = "\n\n".join(f"[Reference {os.path.basename(ap)}]\n{txt}" for ap, txt in inlined_refs)
        full_prompt = f"{full_prompt}\n\n{ref_blocks}"

    target_url = "https://gemini.google.com/app?hl=en"
    tab = _cdp_get_json("/json/new?" + urllib.parse.quote(target_url, safe=""), cdp_port=args.cdp_port, method="PUT")
    tab_id = tab["id"]
    cdp = None
    try:
        cdp = SimpleCDP(tab["webSocketDebuggerUrl"], timeout=30.0)
        time.sleep(4.0)
        attached = attach_files(cdp, native_attach) if native_attach else []
        if args.kind == "image":
            # Enable Network interception AFTER attachments finish uploading so we only capture the generated output
            cdp.call("Network.enable", {"maxTotalBufferSize": 100_000_000, "maxResourceBufferSize": 50_000_000})
            cdp.drain_events(timeout=0.2)
        send_prompt(cdp, full_prompt)
        if args.kind == "image":
            data, mime, via, suggested = wait_and_capture_image(cdp, timeout_sec=args.timeout, has_attach=bool(attached))
        else:
            want_video = args.out.lower().endswith(".mp4")
            data, mime, via, suggested = wait_and_capture_music(cdp, cdp_port=args.cdp_port, want_video=want_video, timeout_sec=args.timeout)
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "wb") as f:
            f.write(data)
        res = {"ok": True, "kind": args.kind, "out": os.path.abspath(args.out), "bytes": len(data), "mime": mime, "via": via}
        if attached:
            res["attached"] = attached
        if inlined_refs:
            res["inlined_refs"] = [ap for ap, _ in inlined_refs]
        if suggested:
            res["suggestedFilename"] = suggested
        print(json.dumps(res, ensure_ascii=False))
    finally:
        if cdp:
            cdp.close()
        close_tab(tab_id, cdp_port=args.cdp_port)


if __name__ == "__main__":
    main()
