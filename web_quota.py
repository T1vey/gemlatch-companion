#!/usr/bin/env python3
"""
On-demand Gemini Web quota (5-hour / weekly) + GemLatch local dispatch stats probe.
Zero external dependencies (Python 3.10+ stdlib only, RFC 6455 WebSocket over Chrome CDP).
"""
import argparse
import base64
import hashlib
import json
import os
import shutil
import socket
import struct
import subprocess
import time
import urllib.parse
import urllib.request

DEFAULT_CDP_PORT = int(os.environ.get("GEMLATCH_CDP_PORT", "9229"))
DEFAULT_GATEWAY_PORT = int(os.environ.get("GEMLATCH_PORT", "3006"))
DEFAULT_GEMLATCH_BIN = os.environ.get("GEMLATCH_BIN") or shutil.which("gemlatch") or "gemlatch"


class SimpleCDP:
    """Minimal RFC 6455 WebSocket client for local Chrome DevTools Protocol."""

    _WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"

    def __init__(self, ws_url: str, timeout: float = 10.0):
        u = urllib.parse.urlparse(ws_url)
        if u.hostname not in ("127.0.0.1", "localhost"):
            raise ValueError(f"Refusing non-loopback CDP host: {u.hostname}")
        self.sock = socket.create_connection((u.hostname, u.port), timeout=timeout)
        key = base64.b64encode(os.urandom(16)).decode()
        path = u.path + (f"?{u.query}" if u.query else "")
        req = (
            f"GET {path} HTTP/1.1\r\n"
            f"Host: {u.hostname}:{u.port}\r\n"
            f"Upgrade: websocket\r\n"
            f"Connection: Upgrade\r\n"
            f"Sec-WebSocket-Key: {key}\r\n"
            f"Sec-WebSocket-Version: 13\r\n\r\n"
        )
        self.sock.sendall(req.encode())
        buf = bytearray()
        while b"\r\n\r\n" not in buf:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise RuntimeError("CDP WebSocket handshake failed")
            buf.extend(chunk)
        head, rest = bytes(buf).split(b"\r\n\r\n", 1)
        head_text = head.decode("iso-8859-1")
        if not head_text.startswith("HTTP/1.1 101"):
            raise RuntimeError(f"WS upgrade rejected: {head_text.splitlines()[0]}")
        expected = base64.b64encode(hashlib.sha1((key + self._WS_GUID).encode()).digest()).decode()
        if f"sec-websocket-accept: {expected}".lower() not in head_text.lower():
            raise RuntimeError("Invalid Sec-WebSocket-Accept")
        self._rx_buf = bytearray(rest)
        self._default_timeout = timeout
        self._id = 0
        self.events: list[dict] = []

    def _send_raw_frame(self, opcode: int, data: bytes):
        mask = os.urandom(4)
        header = bytearray([0x80 | (opcode & 0x0F)])
        n = len(data)
        if n < 126:
            header.append(0x80 | n)
        elif n < 65536:
            header.append(0x80 | 126)
            header.extend(struct.pack("!H", n))
        else:
            header.append(0x80 | 127)
            header.extend(struct.pack("!Q", n))
        header.extend(mask)
        masked = bytes(b ^ mask[i % 4] for i, b in enumerate(data))
        self.sock.sendall(bytes(header) + masked)

    def _send_frame(self, text: str):
        self._send_raw_frame(0x1, text.encode("utf-8"))

    def _recv_exact(self, n: int) -> bytes:
        while len(self._rx_buf) < n:
            chunk = self.sock.recv(max(4096, n - len(self._rx_buf)))
            if not chunk:
                raise RuntimeError("CDP socket closed")
            self._rx_buf.extend(chunk)
        out = bytes(self._rx_buf[:n])
        del self._rx_buf[:n]
        return out

    def _recv_frame(self) -> str:
        fragments = None
        while True:
            b1, b2 = self._recv_exact(2)
            fin = (b1 & 0x80) != 0
            opcode = b1 & 0x0F
            masked = (b2 & 0x80) != 0
            length = b2 & 0x7F
            if length == 126:
                length = struct.unpack("!H", self._recv_exact(2))[0]
            elif length == 127:
                length = struct.unpack("!Q", self._recv_exact(8))[0]
            mask = self._recv_exact(4) if masked else b""
            payload = self._recv_exact(length)
            if masked:
                payload = bytes(b ^ mask[i % 4] for i, b in enumerate(payload))
            if opcode == 0x8:
                try:
                    self._send_raw_frame(0x8, payload[:2])
                except Exception:
                    pass
                raise RuntimeError("CDP closed")
            if opcode == 0x9:
                self._send_raw_frame(0xA, payload)
                continue
            if opcode == 0xA:
                continue
            if opcode == 0x1:
                if fin:
                    return payload.decode("utf-8", errors="replace")
                fragments = bytearray(payload)
            elif opcode == 0x0 and fragments is not None:
                fragments.extend(payload)
                if fin:
                    return bytes(fragments).decode("utf-8", errors="replace")

    def call(self, method: str, params: dict | None = None, timeout: float | None = None) -> dict:
        self._id += 1
        cid = self._id
        self._send_frame(json.dumps({"id": cid, "method": method, "params": params or {}}))
        deadline = time.monotonic() + (timeout if timeout is not None else self._default_timeout)
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError(f"CDP call {method} (id={cid}) timed out")
            self.sock.settimeout(remaining)
            msg = json.loads(self._recv_frame())
            if msg.get("id") == cid:
                if "error" in msg:
                    raise RuntimeError(f"CDP error in {method}: {msg['error']}")
                return msg
            if "method" in msg:
                self.events.append(msg)

    def drain_events(self, timeout: float = 0.25) -> list[dict]:
        """Collect any queued and newly arriving CDP events up to timeout seconds."""
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            self.sock.settimeout(remaining)
            try:
                msg = json.loads(self._recv_frame())
                if "method" in msg:
                    self.events.append(msg)
            except (TimeoutError, socket.timeout):
                break
        out = self.events
        self.events = []
        return out

    def close(self):
        try:
            self.sock.close()
        except Exception:
            pass


def cdp_get_json(path: str, method: str = "GET", cdp_port: int = DEFAULT_CDP_PORT):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    req = urllib.request.Request(f"http://127.0.0.1:{cdp_port}{path}", method=method)
    with opener.open(req, timeout=4) as r:
        return json.loads(r.read().decode("utf-8"))


def close_cdp_tab(tab_id: str, cdp_port: int = DEFAULT_CDP_PORT):
    try:
        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        opener.open(f"http://127.0.0.1:{cdp_port}/json/close/{tab_id}", timeout=3).read()
    except Exception:
        pass


def probe_web_usage(cdp_port: int = DEFAULT_CDP_PORT) -> dict:
    """Open a temporary background tab to read gemini.google.com/usage, then close it."""
    target_url = "https://gemini.google.com/usage?hl=en"
    encoded = urllib.parse.quote(target_url, safe="")
    tab = cdp_get_json(f"/json/new?{encoded}", method="PUT", cdp_port=cdp_port)
    tab_id = tab["id"]
    ws_url = tab["webSocketDebuggerUrl"]
    result = {"url": target_url, "account": "", "usage_lines": [], "summary": {}}
    cdp = None
    try:
        cdp = SimpleCDP(ws_url, timeout=12.0)
        time.sleep(3.5)
        js = r"""
        (() => {
          const accEl = document.querySelector('a[aria-label*="Google Account"]');
          const account = accEl ? accEl.getAttribute('aria-label').replace(/\s+/g, ' ').trim() : '';
          const mainEl = document.querySelector('main') || document.body;
          const text = (mainEl && mainEl.innerText) ? mainEl.innerText : '';
          const lines = text.split('\n').map(s => s.trim()).filter(Boolean);
          return JSON.stringify({ href: location.href, title: document.title, account, lines });
        })()
        """
        r = cdp.call("Runtime.evaluate", {"expression": js, "returnByValue": True})
        val = r.get("result", {}).get("result", {}).get("value")
        if val:
            parsed = json.loads(val)
            lines = parsed.get("lines", [])
            if "Usage limits" in lines:
                lines = lines[lines.index("Usage limits"):]
            result["final_url"] = parsed.get("href")
            result["title"] = parsed.get("title")
            result["account"] = parsed.get("account", "")
            result["usage_lines"] = lines
            summary = {}
            for i, line in enumerate(lines):
                if line == "Current usage":
                    window = lines[i + 1 : i + 5]
                    summary["five_hour_used"] = next((x for x in window if "% used" in x), "")
                    summary["five_hour_resets"] = next((x for x in window if x.startswith("Resets")), "")
                elif line == "Weekly limit":
                    window = lines[i + 1 : i + 5]
                    summary["weekly_used"] = next((x for x in window if "% used" in x), "")
                    summary["weekly_resets"] = next((x for x in window if x.startswith("Resets")), "")
            result["summary"] = summary
    finally:
        if cdp:
            cdp.close()
        close_cdp_tab(tab_id, cdp_port=cdp_port)
    return result


def probe_gemlatch_local(gateway_port: int = DEFAULT_GATEWAY_PORT, gemlatch_bin: str = DEFAULT_GEMLATCH_BIN) -> dict:
    out = {}
    for name, args in [
        ("status", [gemlatch_bin, "task", "status", "--port", str(gateway_port)]),
        ("batch_summary", [gemlatch_bin, "task", "batch-status", "--summary", "--port", str(gateway_port)]),
    ]:
        try:
            p = subprocess.run(args, capture_output=True, text=True, timeout=6)
            out[name] = (p.stdout or p.stderr).strip()
        except Exception as e:
            out[name] = f"error: {e}"
    return out


def main():
    parser = argparse.ArgumentParser(description="Fetch Gemini Web 5h/weekly quota and GemLatch status on-demand")
    parser.add_argument("--cdp-port", type=int, default=DEFAULT_CDP_PORT)
    parser.add_argument("--gateway-port", type=int, default=DEFAULT_GATEWAY_PORT)
    parser.add_argument("--gemlatch-bin", default=DEFAULT_GEMLATCH_BIN)
    args = parser.parse_args()

    report = {
        "cdp_port": args.cdp_port,
        "gateway_port": args.gateway_port,
        "web_usage": probe_web_usage(cdp_port=args.cdp_port),
        "gemlatch_local": probe_gemlatch_local(gateway_port=args.gateway_port, gemlatch_bin=args.gemlatch_bin),
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
