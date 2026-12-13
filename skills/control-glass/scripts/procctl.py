"""Process discovery + suspend/resume for browser-automation flows.

Service layer (no CLI). The main automation process (the Python flow that
spawns Chrome with --remote-debugging-port) is the suspend target; Chrome is
NEVER suspended, so its CDP endpoint stays reachable while the flow is frozen.
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Optional

import psutil
import requests

# Glass bookkeeping (suspended PIDs) lives at a FIXED home path so pause/resume/
# status find the same file every invocation, regardless of GLASS_WORK. This is
# the glass's own state, not a per-session artifact.
STATE_DIR = Path(os.path.expanduser("~")) / ".glass-controls" / "state"
STATE_FILE = STATE_DIR / "paused.json"


def _is_browser(name: str) -> bool:
    n = (name or "").lower()
    return "chrome" in n or "chromium" in n or "msedge" in n or "brave" in n


def _arg_value(cmdline, prefix: str) -> Optional[str]:
    for tok in cmdline:
        if tok.startswith(prefix):
            return tok[len(prefix):]
    return None


def _has_flag(cmdline, prefix: str) -> bool:
    return any(tok.startswith(prefix) for tok in cmdline)


def _mask_proxy(url: Optional[str]) -> Optional[str]:
    if not url or "@" not in url:
        return url
    head, tail = url.rsplit("@", 1)
    scheme = head.split("://", 1)[0] + "://" if "://" in head else ""
    return f"{scheme}***@{tail}"


def scan_chrome_cdp() -> list[dict]:
    """Return MAIN (non --type) browser processes that expose a CDP port."""
    out: list[dict] = []
    for proc in psutil.process_iter(["pid", "ppid", "name", "cmdline"]):
        info = proc.info
        if not _is_browser(info.get("name") or ""):
            continue
        cmd = info.get("cmdline") or []
        if _has_flag(cmd, "--type="):
            continue  # renderer/gpu/utility child
        port = _arg_value(cmd, "--remote-debugging-port=")
        udd = _arg_value(cmd, "--user-data-dir=")
        if not port or not udd:
            continue
        out.append({
            "label": os.path.basename(udd.rstrip("\\/")),
            "port": int(port),
            "pid": info.get("pid"),
            "ppid": info.get("ppid"),
            "proxy": _mask_proxy(_arg_value(cmd, "--proxy-server=")),
            "ua": _arg_value(cmd, "--user-agent="),
            "user_data_dir": udd,
        })
    out.sort(key=lambda r: r["label"])
    return out


def cdp_version(port: int, timeout: float = 4.0) -> Optional[dict]:
    try:
        r = requests.get(f"http://127.0.0.1:{port}/json/version", timeout=timeout)
        r.raise_for_status()
        return r.json()
    except Exception:
        return None


def port_for_label(label: str) -> int:
    for row in scan_chrome_cdp():
        if row["label"] == label:
            return row["port"]
    raise LookupError(f"no running CDP chrome for label '{label}'")


def resolve_owner_pid(pid: Optional[int] = None, label: Optional[str] = None,
                      flow: Optional[str] = None) -> int:
    """Resolve the Python flow process to suspend/resume."""
    if pid:
        return int(pid)
    if label:
        for row in scan_chrome_cdp():
            if row["label"] == label:
                return int(row["ppid"])
        raise LookupError(f"no running CDP chrome for label '{label}'")
    if flow:
        for proc in psutil.process_iter(["pid", "name", "cmdline"]):
            name = (proc.info.get("name") or "").lower()
            if "python" not in name:
                continue
            if flow.lower() in " ".join(proc.info.get("cmdline") or []).lower():
                return int(proc.info["pid"])
        raise LookupError(f"no python process matching flow '{flow}'")
    raise ValueError("one of pid/label/flow is required")


def _load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text("utf-8"))
        except Exception:
            return {}
    return {}


def _save_state(state: dict) -> None:
    STATE_DIR.mkdir(parents=True, exist_ok=True)
    STATE_FILE.write_text(json.dumps(state, indent=2), "utf-8")


def suspend(pid: int) -> dict:
    proc = psutil.Process(pid)
    if _is_browser(proc.name()):
        raise RuntimeError(f"refusing to suspend a browser process pid={pid} name={proc.name()}")
    cmd = " ".join(proc.cmdline())
    proc.suspend()
    state = _load_state()
    state[str(pid)] = {"name": proc.name(), "cmdline": cmd, "ts": time.time()}
    _save_state(state)
    return {"pid": pid, "name": proc.name(), "status": proc.status()}


def resume(pid: int) -> dict:
    proc = psutil.Process(pid)
    proc.resume()
    state = _load_state()
    state.pop(str(pid), None)
    _save_state(state)
    return {"pid": pid, "name": proc.name(), "status": proc.status()}


def paused_list() -> dict:
    state = _load_state()
    alive = {}
    for spid, meta in state.items():
        try:
            p = psutil.Process(int(spid))
            meta = {**meta, "status": p.status(), "alive": True}
        except psutil.NoSuchProcess:
            meta = {**meta, "alive": False}
        alive[spid] = meta
    return alive
