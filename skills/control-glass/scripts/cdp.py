"""Raw Chrome DevTools Protocol client over websocket.

Service layer (no CLI). Connects directly to a page target's websocket so we
do NOT spin up a second DrissionPage client on top of the flow's own session.
"""
from __future__ import annotations

import base64
import json
import time
from typing import Any, Optional

import requests
from websocket import create_connection


def list_targets(port: int, timeout: float = 4.0) -> list[dict]:
    r = requests.get(f"http://127.0.0.1:{port}/json", timeout=timeout)
    r.raise_for_status()
    return r.json()


def pick_page(port: int, target_id: Optional[str] = None) -> dict:
    targets = list_targets(port)
    if target_id:
        for t in targets:
            if t.get("id") == target_id:
                return t
        raise LookupError(f"target '{target_id}' not found on port {port}")
    pages = [t for t in targets if t.get("type") == "page" and t.get("webSocketDebuggerUrl")]
    if not pages:
        raise LookupError(f"no page target on port {port}")
    return pages[0]


class CDPSession:
    """One websocket connection to a CDP target; request/response by id."""

    def __init__(self, ws_url: str, timeout: float = 20.0):
        # Chrome rejects CDP websockets that carry an Origin header unless it
        # was launched with --remote-allow-origins. CLI tools must omit Origin.
        self.ws = create_connection(ws_url, timeout=timeout, max_size=None,
                                    suppress_origin=True)
        self._id = 0

    def __enter__(self) -> "CDPSession":
        return self

    def __exit__(self, *exc) -> None:
        try:
            self.ws.close()
        except Exception:
            pass

    def call(self, method: str, params: Optional[dict] = None, timeout: float = 20.0) -> dict:
        self._id += 1
        mid = self._id
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        deadline = time.time() + timeout
        while time.time() < deadline:
            self.ws.settimeout(max(0.1, deadline - time.time()))
            try:
                msg = json.loads(self.ws.recv())
            except Exception:
                break
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError(msg["error"])
                return msg.get("result", {})
        raise TimeoutError(f"CDP call {method} timed out after {timeout}s")

    def collect(self, methods: set[str], duration: float) -> list[dict]:
        events: list[dict] = []
        end = time.time() + duration
        while time.time() < end:
            self.ws.settimeout(max(0.1, end - time.time()))
            try:
                msg = json.loads(self.ws.recv())
            except Exception:
                continue
            if msg.get("method") in methods:
                events.append(msg)
        return events


def _evaluate(ws_url: str, expr: str, timeout: float = 20.0) -> dict:
    with CDPSession(ws_url) as s:
        res = s.call("Runtime.evaluate",
                     {"expression": expr, "returnByValue": True, "awaitPromise": True},
                     timeout=timeout)
    if res.get("exceptionDetails"):
        return {"ok": False, "exception": res["exceptionDetails"].get("text", "eval error"),
                "detail": res["exceptionDetails"]}
    r = res.get("result", {})
    return {"ok": True, "type": r.get("type"), "value": r.get("value", r.get("description"))}


def targets(port: int) -> list[dict]:
    rows = []
    for t in list_targets(port):
        rows.append({"id": t.get("id"), "type": t.get("type"),
                     "title": t.get("title"), "url": t.get("url")})
    return rows


def info(port: int, target_id: Optional[str] = None) -> dict:
    t = pick_page(port, target_id)
    out = _evaluate(t["webSocketDebuggerUrl"],
                    "JSON.stringify({url:location.href,title:document.title,ready:document.readyState})")
    try:
        parsed = json.loads(out.get("value")) if out.get("ok") else {}
    except Exception:
        parsed = {}
    return {"target": t.get("id"), "listed_url": t.get("url"), "live": parsed}


def evaluate(port: int, expr: str, target_id: Optional[str] = None) -> dict:
    t = pick_page(port, target_id)
    out = _evaluate(t["webSocketDebuggerUrl"], expr)
    out["target"] = t.get("url")
    return out


def dom(port: int, selector: Optional[str] = None, target_id: Optional[str] = None) -> dict:
    if selector:
        expr = ("(function(){var e=document.querySelector(" + json.dumps(selector)
                + ");return e?e.outerHTML:null;})()")
    else:
        expr = "document.documentElement.outerHTML"
    return evaluate(port, expr, target_id)


def screenshot(port: int, path: str, target_id: Optional[str] = None, full: bool = False) -> dict:
    t = pick_page(port, target_id)
    with CDPSession(t["webSocketDebuggerUrl"]) as s:
        s.call("Page.enable")
        params: dict[str, Any] = {"format": "png"}
        if full:
            params["captureBeyondViewport"] = True
        res = s.call("Page.captureScreenshot", params, timeout=40)
    data = base64.b64decode(res["data"])
    with open(path, "wb") as f:
        f.write(data)
    return {"ok": True, "path": path, "bytes": len(data), "target": t.get("url")}


def console(port: int, n: int = 20, duration: float = 3.0, target_id: Optional[str] = None) -> dict:
    t = pick_page(port, target_id)
    with CDPSession(t["webSocketDebuggerUrl"]) as s:
        s.call("Runtime.enable")
        s.call("Log.enable")
        evs = s.collect({"Runtime.consoleAPICalled", "Log.entryAdded", "Runtime.exceptionThrown"}, duration)
    items = []
    for e in evs[-n:]:
        p = e.get("params", {})
        if e["method"] == "Runtime.consoleAPICalled":
            args = [a.get("value", a.get("description")) for a in p.get("args", [])]
            items.append({"kind": "console." + p.get("type", "log"), "text": args})
        elif e["method"] == "Log.entryAdded":
            entry = p.get("entry", {})
            items.append({"kind": "log." + entry.get("level", ""), "text": entry.get("text")})
        else:
            items.append({"kind": "exception", "text": p.get("exceptionDetails", {}).get("text")})
    return {"ok": True, "note": "only events emitted AFTER enable are captured", "events": items}


def network(port: int, n: int = 20, duration: float = 3.0, target_id: Optional[str] = None) -> dict:
    t = pick_page(port, target_id)
    with CDPSession(t["webSocketDebuggerUrl"]) as s:
        s.call("Network.enable")
        evs = s.collect({"Network.requestWillBeSent", "Network.responseReceived"}, duration)
    items = []
    for e in evs[-n:]:
        p = e.get("params", {})
        if e["method"] == "Network.requestWillBeSent":
            req = p.get("request", {})
            items.append({"kind": "request", "method": req.get("method"), "url": req.get("url")})
        else:
            resp = p.get("response", {})
            items.append({"kind": "response", "status": resp.get("status"), "url": resp.get("url")})
    return {"ok": True, "note": "only traffic AFTER enable is captured", "events": items}


# --- interactive (gated behind --allow-write at the CLI) ---

def navigate(port: int, url: str, target_id: Optional[str] = None) -> dict:
    t = pick_page(port, target_id)
    with CDPSession(t["webSocketDebuggerUrl"]) as s:
        s.call("Page.enable")
        res = s.call("Page.navigate", {"url": url}, timeout=30)
    return {"ok": True, "navigated": url, "frameId": res.get("frameId"), "target": t.get("id")}


def click(port: int, selector: str, target_id: Optional[str] = None) -> dict:
    expr = ("(function(){var e=document.querySelector(" + json.dumps(selector)
            + ");if(!e)return 'NOT_FOUND';e.click();return 'CLICKED';})()")
    return evaluate(port, expr, target_id)
