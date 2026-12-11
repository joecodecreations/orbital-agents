"""Orbital Browser Toggle for Windows (and Linux): a tray icon that pauses and resumes browser automations.

    python -m orbital.browser.toggle            run the tray icon (the browser-toggle service does this)
    python -m orbital.browser.toggle --status   print this machine's switch and every other machine's, then exit
    python -m orbital.browser.toggle --icons D  write the four tray icons as PNGs into folder D (for docs/checks)

Left-click the icon to pause or resume this machine. Right-click for the menu: pause for a while, every
other joined machine (pause or resume each one, so a pause left on elsewhere can be cleared from here),
and pause or resume them all. macOS has the same switch in the menu bar (apps/browser-toggle).

Needs `pystray` and `Pillow` (pip install pystray pillow), which setup installs on Windows.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

POLL_S = 3.0
FLEET_S = 30.0
DURATIONS = (("15 minutes", 15), ("30 minutes", 30), ("1 hour", 60), ("2 hours", 120), ("Until tomorrow (12 hours)", 720))

# Colours for the icon.
GREEN = (46, 160, 103, 255)
ORANGE = (240, 140, 20, 255)
GREY = (130, 130, 130, 255)
WHITE = (255, 255, 255, 255)


def _when(stamp: str | None) -> str:
    if not stamp:
        return ""
    try:
        d = datetime.fromisoformat(stamp).astimezone()
    except ValueError:
        return stamp
    if d.date() == datetime.now().astimezone().date():
        return d.strftime("%I:%M %p").lstrip("0")
    return d.strftime("%b %d %I:%M %p").replace(" 0", " ")


def _ago(stamp: str | None) -> str:
    if not stamp:
        return ""
    try:
        s = max(0, int(time.time() - datetime.fromisoformat(stamp).timestamp()))
    except ValueError:
        return ""
    if s < 60:
        return "just now"
    if s < 3600:
        return f"{s // 60} min"
    if s < 86400:
        return f"{s // 3600} h {s % 3600 // 60} min"
    return f"{s // 86400} d"


def pause_line(info: dict | None) -> str:
    """'Paused 12 min by menu bar on studio-mac, resumes 3:40 PM' or 'Running'."""
    if not info or not info.get("paused"):
        return "Running"
    line = "Paused"
    ago = _ago(info.get("since"))
    if ago:
        line += " just now" if ago == "just now" else f" {ago}"
    if info.get("by"):
        line += f" by {info['by']}"
    if info.get("until"):
        line += f", resumes {_when(info['until'])}"
    return line


def draw_icon(state: str, others_paused: bool = False, size: int = 64):
    """state: running | paused | down | old. A small orange dot marks a pause on another machine."""
    from PIL import Image, ImageDraw

    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    pad = max(2, size // 16)
    box = (pad, pad, size - pad, size - pad)
    colour = {"running": GREEN, "paused": ORANGE}.get(state, GREY)
    d.ellipse(box, fill=colour)
    c = size / 2
    w = max(2, size // 14)
    if state == "paused":
        bar_w, bar_h, gap = size * 0.13, size * 0.42, size * 0.09
        for x in (c - gap - bar_w, c + gap):
            d.rounded_rectangle((x, c - bar_h / 2, x + bar_w, c + bar_h / 2), radius=size * 0.03, fill=WHITE)
    elif state == "running":
        r = (size - 2 * pad) / 2 - size * 0.14
        d.ellipse((c - r, c - r, c + r, c + r), outline=WHITE, width=w)            # the globe
        d.ellipse((c - r * 0.45, c - r, c + r * 0.45, c + r), outline=WHITE, width=w)
        d.line((c - r, c, c + r, c), fill=WHITE, width=w)
    else:
        r = size * 0.2
        d.line((c - r, c - r, c + r, c + r), fill=WHITE, width=w + 2)
        d.line((c - r, c + r, c + r, c - r), fill=WHITE, width=w + 2)
    if others_paused and state != "paused":
        dot = size * 0.34
        d.ellipse((size - dot - 1, size - dot - 1, size - 1, size - 1), fill=ORANGE, outline=WHITE, width=max(1, w // 2))
    return img


class Toggle:
    """State and actions, separate from pystray so they can be tested and reused."""

    def __init__(self, cfg=None):
        from orbital.core.config import load_config

        self.cfg = cfg or load_config()
        self.machine = self.cfg.machine_name or "this machine"
        self.by = f"tray on {self.machine}"
        self.lock = threading.RLock()
        self.local: dict | None = None          # this machine's switch, None until read
        self.local_error: str | None = None     # bridge down / too old
        self.fleet: dict | None = None
        self.fleet_at: float | None = None
        self.fleet_loading = False
        self.busy: set[str] = set()
        self.changed = threading.Event()
        self.notices: list[tuple[str, str]] = []

    # ── reading ──
    def _local_client(self):
        from orbital.browser.client import BrowserClient

        return BrowserClient("local", config=self.cfg, timeout=4, wait_if_paused=False)

    def poll_local(self) -> None:
        from orbital.browser.client import BrowserError

        try:
            info = self._local_client().pause_status()
            err = None
        except BrowserError as exc:
            info = None
            err = "old" if exc.status == 404 else "down"
        with self.lock:
            before = self.local
            if info is not None and before is not None and bool(info.get("paused")) != bool(before.get("paused")):
                if info.get("paused"):
                    self.notices.append(("Browser automations paused", pause_line(info)))
                else:
                    who = info.get("changed_by") or "someone"
                    self.notices.append(("Browser automations resumed", f"by {who}"))
            if info != self.local or err != self.local_error:
                self.local, self.local_error = info, err
                self.changed.set()

    def refresh_fleet(self, force: bool = False) -> None:
        from orbital.browser.pause import fleet_status

        with self.lock:
            if self.fleet_loading:
                return
            if not force and self.fleet_at and time.time() - self.fleet_at < 5:
                return
            self.fleet_loading = True
        try:
            data = fleet_status(self.cfg)
        except Exception as exc:  # noqa: BLE001 - keep the tray alive whatever the hub does
            data = {"nodes": [], "hub_error": str(exc)}
        with self.lock:
            self.fleet = data
            self.fleet_at = time.time()
            self.fleet_loading = False
            self.changed.set()

    @property
    def state(self) -> str:
        if self.local_error == "old":
            return "old"
        if self.local is None:
            return "down"
        return "paused" if self.local.get("paused") else "running"

    def others(self) -> list[dict]:
        return [n for n in (self.fleet or {}).get("nodes", []) if n.get("kind") != "local"]

    def others_paused(self) -> list[dict]:
        return [n for n in self.others() if n.get("paused")]

    def tooltip(self) -> str:
        st = self.state
        if st == "paused":
            text = "Browser automations PAUSED here. " + pause_line(self.local)
        elif st == "running":
            text = "Browser automations running here."
        elif st == "old":
            text = "This machine's Orbital Agents is too old for pause; update it."
        else:
            text = "The Orbital browser bridge is not running here."
        paused = self.others_paused()
        if paused:
            text += " Paused elsewhere: " + ", ".join(n["name"] for n in paused) + "."
        text += " Click to " + ("resume." if st == "paused" else "pause.")
        return text[:127]          # Windows tray tooltips stop at 127 characters

    # ── acting ──
    def set_local(self, paused: bool, minutes: float | None = None) -> str | None:
        from orbital.browser.client import BrowserError

        with self.lock:
            self.busy.add("local")
            self.changed.set()
        try:
            c = self._local_client()
            c.pause(minutes=minutes, by=self.by) if paused else c.resume(by=self.by)
            return None
        except BrowserError as exc:
            return str(exc)
        finally:
            with self.lock:
                self.busy.discard("local")
            self.poll_local()
            self.changed.set()

    def set_node(self, node: str, paused: bool, minutes: float | None = None) -> str | None:
        from orbital.browser.client import BrowserError
        from orbital.browser.pause import set_pause

        with self.lock:
            self.busy.add(node)
            self.changed.set()
        try:
            set_pause(node, paused, minutes=minutes, by=self.by, cfg=self.cfg)
            return None
        except BrowserError as exc:
            return str(exc)
        finally:
            with self.lock:
                self.busy.discard(node)
            self.refresh_fleet(force=True)

    def set_all(self, paused: bool) -> str | None:
        from orbital.browser.pause import set_all

        with self.lock:
            self.busy.add("*")
            self.changed.set()
        try:
            rows = set_all(paused, by=self.by, cfg=self.cfg)
            bad = [f"{r['name']}: {r.get('error')}" for r in rows if not r["ok"] and r.get("error") != "offline"]
            return "; ".join(bad) or None
        finally:
            with self.lock:
                self.busy.discard("*")
            self.poll_local()
            self.refresh_fleet(force=True)

    def status_text(self) -> str:
        lines = [f"{self.machine} (here): {pause_line(self.local) if self.local else self.state}"]
        for n in self.others():
            if not n.get("reachable"):
                state = "offline" if n.get("error") == "offline" else "not answering"
            elif n.get("supported") is False:
                state = "needs update"
            else:
                state = pause_line(n.get("pause"))
            lines.append(f"{n['name']}: {state}")
        return "\n".join(lines)


def run_tray(toggle: Toggle) -> int:
    try:
        import pystray
    except ImportError:
        print("The tray toggle needs pystray and Pillow: pip install pystray pillow", file=sys.stderr)
        return 2

    Item, Menu = pystray.MenuItem, pystray.Menu

    def in_thread(fn, *args):
        def work():
            err = fn(*args)
            if err:
                try:
                    icon.notify(str(err)[:250], "Orbital Browser Toggle")
                except Exception:  # noqa: BLE001
                    pass
            redraw()
        threading.Thread(target=work, daemon=True).start()

    def toggle_local(_icon=None, _item=None):
        in_thread(toggle.set_local, toggle.state != "paused")

    def durations(node: str):
        def make(minutes):
            if node == "local":
                return lambda *_: in_thread(toggle.set_local, True, minutes)
            return lambda *_: in_thread(toggle.set_node, node, True, minutes)
        return Menu(*[Item(label, make(m)) for label, m in DURATIONS])

    def node_menu(n: dict):
        name = n["name"]
        busy = name in toggle.busy
        if n.get("paused"):
            items = [Item("Resuming…" if busy else f"Resume {name}",
                          lambda *_: in_thread(toggle.set_node, name, False), enabled=not busy)]
            reason = (n.get("pause") or {}).get("reason")
            if reason:
                items.append(Item(f"“{reason}”", None, enabled=False))
        else:
            items = [Item("Pausing…" if busy else f"Pause {name}", lambda *_: in_thread(toggle.set_node, name, True),
                          enabled=not busy),
                     Item("Pause for", durations(name), enabled=not busy)]
        return Menu(*items)

    def items():
        st = toggle.state
        busy = "local" in toggle.busy
        out = [Item(f"Browser automations · {toggle.machine} (here)", None, enabled=False)]
        if st == "paused":
            out.append(Item("⏸ " + pause_line(toggle.local), None, enabled=False))
            reason = (toggle.local or {}).get("reason")
            if reason:
                out.append(Item(f"“{reason}”", None, enabled=False))
            out.append(Item("Resuming…" if busy else "Resume browser automations", toggle_local, default=True,
                            enabled=not busy))
        elif st == "running":
            out.append(Item("● Running: agents and feeds can drive Chrome", None, enabled=False))
            out.append(Item("Pausing…" if busy else "Pause browser automations", toggle_local, default=True,
                            enabled=not busy))
            out.append(Item("Pause for", durations("local"), enabled=not busy))
        elif st == "old":
            out.append(Item("This machine's Orbital Agents is too old for pause", None, enabled=False))
        else:
            out.append(Item("The browser bridge is not running here", None, enabled=False))
            out.append(Item("Start it: orbital services restart browser-bridge", None, enabled=False))
        out.append(Menu.SEPARATOR)
        out.append(Item("Other machines", None, enabled=False))
        others = toggle.others()
        if not others:
            if toggle.fleet_loading or toggle.fleet is None:
                out.append(Item("Checking…", None, enabled=False))
            elif (toggle.fleet or {}).get("hub_error"):
                out.append(Item(str(toggle.fleet["hub_error"])[:80], None, enabled=False))
            else:
                out.append(Item("No other machines with a browser", None, enabled=False))
        for n in others:
            if not n.get("reachable"):
                state = "offline" if n.get("error") == "offline" else "not answering"
                out.append(Item(f"○ {n['name']} — {state}", None, enabled=False))
            elif n.get("supported") is False:
                out.append(Item(f"△ {n['name']} — needs update", None, enabled=False))
            else:
                mark = "⏸" if n.get("paused") else "●"
                out.append(Item(f"{mark} {n['name']} — {pause_line(n.get('pause'))}", node_menu(n)))
        out.append(Menu.SEPARATOR)
        all_busy = "*" in toggle.busy
        out.append(Item("Working…" if all_busy else "Pause all machines", lambda *_: in_thread(toggle.set_all, True),
                        enabled=not all_busy))
        out.append(Item("Working…" if all_busy else "Resume all machines (unstick)",
                        lambda *_: in_thread(toggle.set_all, False), enabled=not all_busy))
        out.append(Menu.SEPARATOR)
        out.append(Item("Refresh", lambda *_: threading.Thread(
            target=lambda: (toggle.poll_local(), toggle.refresh_fleet(force=True)), daemon=True).start()))
        out.append(Item("Quit", lambda icn, _item: icn.stop()))
        return out

    icon = pystray.Icon("orbital-browser-toggle", draw_icon("down"), "Orbital Browser Toggle", Menu(items))
    stop = threading.Event()

    def redraw():
        with toggle.lock:
            icon.icon = draw_icon(toggle.state, bool(toggle.others_paused()))
            icon.title = toggle.tooltip()
            notices, toggle.notices = toggle.notices, []
        try:
            icon.update_menu()
        except Exception:  # noqa: BLE001 - some backends rebuild the menu on open anyway
            pass
        for title, body in notices:
            try:
                icon.notify(body, title)
            except Exception:  # noqa: BLE001
                pass

    def poller():
        last_fleet = 0.0
        while not stop.is_set():
            toggle.poll_local()
            if time.time() - last_fleet >= FLEET_S:
                last_fleet = time.time()
                threading.Thread(target=toggle.refresh_fleet, kwargs={"force": True}, daemon=True).start()
            if toggle.changed.is_set():
                toggle.changed.clear()
                redraw()
            stop.wait(POLL_S)

    def watcher():
        while not stop.is_set():
            if toggle.changed.wait(0.5):
                toggle.changed.clear()
                redraw()

    def setup(icn):
        icn.visible = True
        threading.Thread(target=poller, name="toggle-poll", daemon=True).start()
        threading.Thread(target=watcher, name="toggle-redraw", daemon=True).start()

    try:
        icon.run(setup=setup)
    finally:
        stop.set()
    return 0


def _single_instance(cfg) -> object | None:
    """A handle that stays alive while this copy runs; None when another copy already runs."""
    if os.name == "nt":
        import ctypes

        handle = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\OrbitalBrowserToggle")
        if ctypes.windll.kernel32.GetLastError() == 183:      # ERROR_ALREADY_EXISTS
            return None
        return handle
    import fcntl

    path = Path(cfg.paths.run) / "browser-toggle.lock"
    path.parent.mkdir(parents=True, exist_ok=True)
    fh = path.open("w")
    try:
        fcntl.flock(fh, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        fh.close()
        return None
    return fh


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="python -m orbital.browser.toggle", description=__doc__.split("\n\n")[0])
    ap.add_argument("--status", action="store_true", help="print every machine's switch and exit")
    ap.add_argument("--json", action="store_true", help="with --status: JSON")
    ap.add_argument("--icons", metavar="DIR", help="write the tray icons as PNGs into DIR and exit")
    ap.add_argument("--home", default=None, help="ORBITAL_HOME (default ~/.orbital-agents)")
    args = ap.parse_args(argv)
    if args.home:
        os.environ["ORBITAL_HOME"] = args.home
    if args.icons:
        out = Path(args.icons).expanduser()
        out.mkdir(parents=True, exist_ok=True)
        for name, state, others in (("running", "running", False), ("paused", "paused", False),
                                    ("running-others-paused", "running", True), ("bridge-down", "down", False)):
            draw_icon(state, others, size=256).save(out / f"tray-{name}.png")
        print(f"wrote 4 icons to {out}")
        return 0
    from orbital.core.config import load_config

    cfg = load_config(args.home)
    toggle = Toggle(cfg)
    if args.status:
        toggle.poll_local()
        toggle.refresh_fleet(force=True)
        if args.json:
            print(json.dumps({"state": toggle.state, "local": toggle.local, "fleet": toggle.fleet}, indent=2, default=str))
        else:
            print(toggle.status_text())
        return 0
    lock = _single_instance(cfg)
    if lock is None:
        print("Orbital Browser Toggle is already running", file=sys.stderr)
        return 0
    return run_tray(toggle)


if __name__ == "__main__":
    raise SystemExit(main())
