#!/usr/bin/env python
"""control-glass CLI — live-debug control surface for browser-automation flows.

Controller layer only: parse args, dispatch to the procctl/cdp services,
print JSON. No business logic lives here.

Subcommands:
  map                       list running CDP chrome (label -> port/proxy/pid)
  pause  (--pid|--label|--flow)   suspend the Python flow (chrome untouched)
  resume (--pid|--label|--flow)   resume it
  status                    show what glass has paused
  cdp <label|port> <action> ...   talk to a live browser over CDP
"""
from __future__ import annotations

import argparse
import json
import os
import sys

for _s in (sys.stdout, sys.stderr):
    try:
        _s.reconfigure(encoding="utf-8")
    except Exception:
        pass

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cdp  # noqa: E402
import procctl  # noqa: E402

WRITE_ACTIONS = {"navigate", "click"}


def _out(obj) -> None:
    print(json.dumps(obj, indent=2, ensure_ascii=False, default=str))


def _work_dir() -> str:
    """Where glass artifacts (screenshots, dumps) default to. Set GLASS_WORK to
    the per-session dir (~/.glass-controls/<session_uuid>) to keep them together;
    otherwise falls back to ~/.glass-controls/adhoc so cwd is never littered."""
    base = os.environ.get("GLASS_WORK") or os.path.join(
        os.path.expanduser("~"), ".glass-controls", "adhoc")
    os.makedirs(base, exist_ok=True)
    return base


def _resolve_port(target: str) -> int:
    return int(target) if target.isdigit() else procctl.port_for_label(target)


def cmd_map(args) -> int:
    rows = procctl.scan_chrome_cdp()
    if args.label:
        rows = [r for r in rows if r["label"] == args.label]
    if args.ppid:
        rows = [r for r in rows if r["ppid"] == args.ppid]
    if args.check:
        for r in rows:
            v = procctl.cdp_version(r["port"])
            r["alive"] = bool(v)
            r["browser"] = v.get("Browser") if v else None
    _out({"count": len(rows), "flows": _group_by_owner(rows), "chromes": rows})
    return 0


def _group_by_owner(rows) -> dict:
    groups: dict[str, list] = {}
    for r in rows:
        groups.setdefault(str(r["ppid"]), []).append(r["label"])
    return groups


def cmd_pause(args) -> int:
    pid = procctl.resolve_owner_pid(args.pid, args.label, args.flow)
    _out({"action": "pause", **procctl.suspend(pid)})
    return 0


def cmd_resume(args) -> int:
    pid = procctl.resolve_owner_pid(args.pid, args.label, args.flow)
    _out({"action": "resume", **procctl.resume(pid)})
    return 0


def cmd_status(args) -> int:
    _out({"paused": procctl.paused_list()})
    return 0


def cmd_cdp(args) -> int:
    if args.action in WRITE_ACTIONS and not args.allow_write:
        _out({"ok": False, "error": f"'{args.action}' mutates the page; pass --allow-write to confirm"})
        return 2
    port = _resolve_port(args.target)
    a = args.action
    if a == "targets":
        _out(cdp.targets(port))
    elif a == "info":
        _out(cdp.info(port, args.target_id))
    elif a == "eval":
        _out(cdp.evaluate(port, args.expr, args.target_id))
    elif a == "dom":
        _out(cdp.dom(port, args.selector, args.target_id))
    elif a == "screenshot":
        out = args.out or os.path.join(_work_dir(), f"glass_{args.target}.png")
        _out(cdp.screenshot(port, out, args.target_id, args.full))
    elif a == "console":
        _out(cdp.console(port, args.n, args.duration, args.target_id))
    elif a == "network":
        _out(cdp.network(port, args.n, args.duration, args.target_id))
    elif a == "navigate":
        _out(cdp.navigate(port, args.url, args.target_id))
    elif a == "click":
        _out(cdp.click(port, args.selector, args.target_id))
    else:
        _out({"ok": False, "error": f"unknown action '{a}'"})
        return 2
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="glass", description=__doc__.splitlines()[0])
    sub = p.add_subparsers(dest="cmd", required=True)

    m = sub.add_parser("map", help="list running CDP chrome")
    m.add_argument("--label")
    m.add_argument("--ppid", type=int)
    m.add_argument("--check", action="store_true", help="probe /json/version")
    m.set_defaults(func=cmd_map)

    for name, fn in (("pause", cmd_pause), ("resume", cmd_resume)):
        s = sub.add_parser(name, help=f"{name} the python flow process")
        g = s.add_mutually_exclusive_group(required=True)
        g.add_argument("--pid", type=int)
        g.add_argument("--label")
        g.add_argument("--flow")
        s.set_defaults(func=fn)

    st = sub.add_parser("status", help="what glass has paused")
    st.set_defaults(func=cmd_status)

    c = sub.add_parser("cdp", help="talk to a live browser over CDP")
    c.add_argument("target", help="label or CDP port")
    c.add_argument("action", choices=["targets", "info", "eval", "dom", "screenshot",
                                       "console", "network", "navigate", "click"])
    c.add_argument("expr", nargs="?", help="js for eval")
    c.add_argument("url", nargs="?", help="url for navigate")
    c.add_argument("--selector", help="css selector for dom/click")
    c.add_argument("--target-id", dest="target_id", help="specific CDP target id")
    c.add_argument("--out", help="screenshot output path")
    c.add_argument("--full", action="store_true", help="full-page screenshot")
    c.add_argument("--n", type=int, default=20, help="max console/network events")
    c.add_argument("--duration", type=float, default=3.0, help="listen seconds")
    c.add_argument("--allow-write", dest="allow_write", action="store_true",
                   help="permit mutating actions (navigate/click)")
    c.set_defaults(func=cmd_cdp)
    return p


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    # positional aliasing: navigate takes url, click takes selector
    if getattr(args, "cmd", None) == "cdp":
        if args.action == "navigate" and not args.url:
            args.url = args.expr
        if args.action == "click" and not args.selector:
            args.selector = args.expr
    try:
        return args.func(args)
    except Exception as e:  # typed-ish error envelope for the agent
        _out({"ok": False, "error": type(e).__name__, "message": str(e)})
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
