"""Pause switch for the Orbital Agents Browser Controller.

Each machine's bridge owns its own switch. While it is on, the bridge refuses page commands with
HTTP 423 and nothing reaches Chrome; BrowserClient waits through it and retries, and the scheduler
holds browser jobs, so everything carries on once it is resumed.

    PauseSwitch                 the bridge's switch, saved in data/browser/pause.json (survives restarts)
    read_pause(path)            read a saved switch without the bridge (the scheduler does this)
    fleet_status(cfg)           every machine's switch, for the menu bar / tray apps and the CLI
    set_pause(node, paused)     flip one machine's switch, here or on another machine

Any machine with the fleet's browser token can flip any machine's switch (directly over Tailscale or
through the hub relay), so a pause left on by a machine you are not at can be cleared from another.
"""

from __future__ import annotations

import json
import os
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

PAUSE_FILE = "pause.json"
MAX_MINUTES = 7 * 24 * 60


def iso(ts: float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat(timespec="seconds")


def _clean(text: Any, limit: int = 120) -> str:
    return " ".join(str(text or "").split())[:limit]


def normalize(raw: dict | None, now: float | None = None) -> dict:
    """A saved switch as the API returns it. A timed pause whose time has passed reads as resumed."""
    raw = raw if isinstance(raw, dict) else {}
    now = time.time() if now is None else now
    paused = bool(raw.get("paused"))
    since = raw.get("since_ts")
    until = raw.get("until_ts")
    since = float(since) if isinstance(since, (int, float)) and not isinstance(since, bool) else None
    until = float(until) if isinstance(until, (int, float)) and not isinstance(until, bool) else None
    expired = paused and until is not None and until <= now
    if expired:
        paused = False
    out = {
        "paused": paused,
        "since": iso(since) if paused else None,
        "since_ts": since if paused else None,
        "until": iso(until) if paused else None,
        "until_ts": until if paused else None,
        "paused_for_s": round(now - since, 1) if paused and since else None,
        "by": _clean(raw.get("by")) if paused else "",
        "reason": _clean(raw.get("reason"), 200) if paused else "",
        "changed_at": iso(until) if expired else raw.get("changed_at"),
        "changed_by": "timer" if expired else _clean(raw.get("changed_by")),
    }
    return out


def read_pause(path: Path, now: float | None = None) -> dict:
    """The switch saved at `path` (data/browser/pause.json); not paused when there is none."""
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raw = {}
    return normalize(raw, now)


def local_pause_file(cfg) -> Path:
    return Path(cfg.paths.browser_data) / PAUSE_FILE


class PauseSwitch:
    """The bridge's switch. Thread-safe; every change is written to disk before it is reported."""

    def __init__(self, path: Path, log=None, machine: str = ""):
        self.path = Path(path)
        self.log = log
        self.machine = machine
        self.lock = threading.Lock()
        try:
            self.raw = json.loads(self.path.read_text(encoding="utf-8"))
            if not isinstance(self.raw, dict):
                self.raw = {}
        except (OSError, ValueError):
            self.raw = {}
        self._announced_expiry = False

    def info(self) -> dict:
        with self.lock:
            out = normalize(self.raw)
            if self.raw.get("paused") and not out["paused"] and not self._announced_expiry:
                # A timed pause ran out: record it once so the file and the logs agree.
                self._announced_expiry = True
                self.raw = {"paused": False, "changed_at": out["changed_at"], "changed_by": "timer"}
                self._save()
                if self.log is not None:
                    self.log.info("browser controller resumed", extra={"fields": {"by": "timer"}})
            out["machine"] = self.machine
            return out

    @property
    def paused(self) -> bool:
        return self.info()["paused"]

    def set(self, paused: bool, *, minutes: float | None = None, by: str = "", reason: str = "",
            caller: str = "") -> dict:
        now = time.time()
        by = _clean(by) or (f"a caller at {caller}" if caller else "unknown")
        with self.lock:
            if paused:
                until = None
                if minutes is not None:
                    minutes = float(minutes)
                    if not 0 < minutes <= MAX_MINUTES:
                        raise ValueError(f"minutes must be between 0 and {MAX_MINUTES}")
                    until = now + minutes * 60
                keep_since = self.raw.get("since_ts") if normalize(self.raw, now)["paused"] else None
                self.raw = {"paused": True, "since_ts": keep_since or now, "until_ts": until, "by": by,
                            "reason": _clean(reason, 200), "changed_at": iso(now), "changed_by": by}
            else:
                self.raw = {"paused": False, "changed_at": iso(now), "changed_by": by}
            self._announced_expiry = False
            self._save()
        if self.log is not None:
            fields = {"by": by, "caller": caller}
            if paused:
                fields["minutes"] = minutes
            self.log.info("browser controller paused" if paused else "browser controller resumed",
                          extra={"fields": fields})
        return self.info()

    def _save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(f".{self.path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(self.raw, indent=1) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)


def paused_message(info: dict, machine: str = "") -> str:
    where = machine or info.get("machine") or "this machine"
    parts = [f"the browser controller on {where} is paused"]
    if info.get("by"):
        parts.append(f"by {info['by']}")
    if info.get("until"):
        parts.append(f"until {info['until']}")
    node = "" if not machine else f" --node {machine}"
    return (" ".join(parts) + f"; nothing was sent to Chrome. Resume it from the menu bar or tray "
            f"(Orbital Browser Toggle), or run `orbital browser resume{node}`.")


# ── the fleet: every machine's switch ──────────────────────────────────────


def who(source: str = "cli", cfg=None) -> str:
    """'<source> on <this machine>': recorded as `by` so everyone can see who paused what."""
    machine = ""
    try:
        machine = (cfg.machine_name if cfg is not None else "") or ""
    except Exception:  # noqa: BLE001
        machine = ""
    if not machine:
        import socket

        machine = socket.gethostname().split(".")[0]
    return f"{source} on {machine}"


def _row_for(node, cfg, timeout: float) -> dict:
    from orbital.browser.client import BrowserClient, BrowserError

    row = {"name": node.name, "machine": node.machine or node.name, "kind": node.kind, "url": node.url,
           "hub_status": node.status or ("online" if node.kind == "local" else ""), "reachable": False,
           "paused": False, "pause": None, "supported": True, "error": None}
    if node.kind == "satellite" and node.status == "offline":
        row["error"] = "offline"
        return row
    try:
        client = BrowserClient(node, config=cfg, timeout=timeout, wait_if_paused=False)
        info = client.pause_status()
    except BrowserError as exc:
        text = str(exc)
        row["error"] = text
        if exc.status in (400, 404) or "unknown action" in text.lower() or "no route" in text.lower():
            row["reachable"] = True
            row["supported"] = False
            row["error"] = "this machine's Orbital Agents is too old for pause (update it)"
        return row
    row["reachable"] = True
    row["paused"] = bool(info.get("paused"))
    row["pause"] = info
    return row


def fleet_status(cfg=None, *, timeout: float = 4.0) -> dict:
    """{"machine": this machine, "nodes": [{name, machine, kind, hub_status, reachable, paused, pause, error}], "hub_error"}."""
    from orbital.browser.nodes import list_nodes
    from orbital.core.config import load_config

    cfg = cfg or load_config()
    nodes, err = list_nodes(cfg, timeout=timeout)
    with ThreadPoolExecutor(max_workers=max(1, min(8, len(nodes)))) as pool:
        rows = list(pool.map(lambda n: _row_for(n, cfg, timeout), nodes))
    for row in rows:
        if row["kind"] == "local":
            row["machine"] = cfg.machine_name or row["machine"]
    return {"machine": cfg.machine_name, "nodes": rows, "hub_error": err, "checked_at": iso(time.time())}


def set_pause(node: str = "local", paused: bool = True, *, minutes: float | None = None, by: str | None = None,
              reason: str = "", cfg=None, timeout: float = 8.0) -> dict:
    """Pause or resume one machine's browser controller. Returns its switch after the change."""
    from orbital.browser.client import BrowserClient
    from orbital.core.config import load_config

    cfg = cfg or load_config()
    client = BrowserClient(node, config=cfg, timeout=timeout, wait_if_paused=False)
    by = by or who("cli", cfg)
    if paused:
        return client.pause(minutes=minutes, by=by, reason=reason)
    return client.resume(by=by)


def set_all(paused: bool, *, minutes: float | None = None, by: str | None = None, reason: str = "",
            cfg=None, timeout: float = 8.0) -> list[dict]:
    """Every reachable machine at once. One row per machine: {name, ok, pause | error}."""
    from orbital.browser.client import BrowserError
    from orbital.browser.nodes import list_nodes
    from orbital.core.config import load_config

    cfg = cfg or load_config()
    by = by or who("cli", cfg)
    nodes, _ = list_nodes(cfg, timeout=timeout)

    def one(node) -> dict:
        name = cfg.machine_name if node.kind == "local" else node.name
        if node.kind == "satellite" and node.status == "offline":
            return {"name": name, "ok": False, "error": "offline"}
        try:
            info = set_pause(node, paused, minutes=minutes, by=by, reason=reason, cfg=cfg, timeout=timeout)
            return {"name": name, "ok": True, "pause": info}
        except BrowserError as exc:
            return {"name": name, "ok": False, "error": str(exc)}

    with ThreadPoolExecutor(max_workers=max(1, min(8, len(nodes)))) as pool:
        return list(pool.map(one, nodes))


def parse_duration(text: str | None) -> float | None:
    """'30m' / '2h' / '90' (minutes) / '1d' -> minutes; None or '' -> None (until resumed)."""
    if text is None:
        return None
    t = str(text).strip().lower()
    if not t or t in ("0", "forever", "until-resumed", "none"):
        return None
    mult = 1.0
    if t.endswith("min"):
        t = t[:-3]
    elif t[-1] in "smhd":
        mult = {"s": 1 / 60, "m": 1.0, "h": 60.0, "d": 1440.0}[t[-1]]
        t = t[:-1]
    try:
        value = float(t) * mult
    except ValueError:
        raise ValueError(f"not a duration: {text!r} (use 15m, 2h, 1d or minutes)") from None
    if value <= 0:
        return None
    return value
