"""The Windows / Linux tray toggle's logic (no GUI): state, tooltip, actions, icons."""

from __future__ import annotations

import httpx
import pytest

from browser_helpers import write_config
from orbital.browser.toggle import Toggle, draw_icon, main as toggle_main, pause_line


@pytest.fixture
def toggle(orbital_home, bridge):
    write_config(orbital_home, f"[browser]\nbridge_port = {bridge.port}\n[system]\nmachine_name = \"test-pc\"\n")
    from orbital.core.config import load_config

    return Toggle(load_config())


def test_toggle_reads_and_flips_this_machine(toggle, bridge):
    toggle.poll_local()
    assert toggle.state == "running"
    assert "running here" in toggle.tooltip() and "Click to pause" in toggle.tooltip()
    assert toggle.set_local(True, minutes=30) is None
    assert toggle.state == "paused"
    info = httpx.get(bridge.url + "/pause_status").json()
    assert info["by"] == "tray on test-pc" and info["until"]
    assert "PAUSED" in toggle.tooltip() and len(toggle.tooltip()) <= 127
    assert toggle.notices and toggle.notices[-1][0] == "Browser automations paused"
    assert toggle.set_local(False) is None
    assert toggle.state == "running"
    assert toggle.notices[-1][0] == "Browser automations resumed"


def test_toggle_reports_a_bridge_that_is_down(orbital_home):
    write_config(orbital_home, "[browser]\nbridge_port = 9\n")
    from orbital.core.config import load_config

    t = Toggle(load_config())
    t.poll_local()
    assert t.state == "down" and "not running" in t.tooltip()


def test_toggle_status_command(toggle, bridge, capsys):
    httpx.post(bridge.url + "/pause", json={"by": "menu bar on studio"})
    assert toggle_main(["--status"]) == 0
    out = capsys.readouterr().out
    assert "test-pc (here): Paused" in out and "menu bar on studio" in out


def test_pause_line():
    assert pause_line(None) == "Running"
    assert pause_line({"paused": False}) == "Running"
    line = pause_line({"paused": True, "since": "2026-01-01T10:00:00+00:00", "by": "tray on pc",
                       "until": "2026-01-01T11:00:00+00:00"})
    assert line.startswith("Paused") and "by tray on pc" in line and "resumes" in line


def test_icons(tmp_path):
    pytest.importorskip("PIL")
    for state in ("running", "paused", "down", "old"):
        img = draw_icon(state, others_paused=True)
        assert img.size == (64, 64) and img.mode == "RGBA"
    assert toggle_main(["--icons", str(tmp_path)]) == 0
    assert len(list(tmp_path.glob("tray-*.png"))) == 4


def _walk(menu, depth=0) -> list[str]:
    """Every menu line, like the tray would draw it (pystray evaluates the dynamic menu here)."""
    out = []
    for item in menu.items:
        if item is item.SEPARATOR if hasattr(item, "SEPARATOR") else str(item.text) == "- - - -":
            out.append("  " * depth + "---")
            continue
        flag = "" if item.enabled else " (disabled)"
        flag += " [default]" if item.default else ""
        out.append("  " * depth + str(item.text) + flag)
        if item.submenu:
            out += _walk(item.submenu, depth + 1)
    return out


def test_tray_menu_builds_and_its_default_click_toggles(toggle, bridge, monkeypatch):
    pystray = pytest.importorskip("pystray")
    from orbital.browser import toggle as mod

    captured = {}

    class FakeIcon:
        def __init__(self, name, icon, title, menu):
            self.icon, self.title, self.menu, self.visible = icon, title, menu, False
            captured["icon"] = self

        def run(self, setup=None):
            captured["setup"] = setup

        def update_menu(self):
            pass

        def notify(self, message, title=None):
            captured.setdefault("notes", []).append((title, message))

        def stop(self):
            captured["stopped"] = True

    monkeypatch.setattr(pystray, "Icon", FakeIcon)
    assert mod.run_tray(toggle) == 0
    icon = captured["icon"]
    toggle.poll_local()
    toggle.fleet = {"nodes": [
        {"name": "studio-mac", "kind": "satellite", "reachable": True, "paused": True, "supported": True,
         "pause": {"paused": True, "since": "2026-01-01T10:00:00+00:00", "by": "menu bar on studio", "reason": "demo"}},
        {"name": "old-box", "kind": "satellite", "reachable": True, "paused": False, "supported": False},
        {"name": "laptop", "kind": "satellite", "reachable": False, "paused": False, "error": "offline"},
    ]}
    lines = _walk(icon.menu)
    text = "\n".join(lines)
    assert "Pause browser automations [default]" in text
    assert "Pause for" in text and "15 minutes" in text
    assert "⏸ studio-mac — Paused" in text and "Resume studio-mac" in text and "“demo”" in text
    assert "old-box — needs update (disabled)" in text
    assert "laptop — offline (disabled)" in text
    assert "Resume all machines (unstick)" in text

    # The default item is what a left click on the tray icon runs: it pauses this machine.
    default = next(i for i in icon.menu.items if i.default)
    default(icon)
    import time
    deadline = time.time() + 5
    while time.time() < deadline and not httpx.get(bridge.url + "/pause_status").json()["paused"]:
        time.sleep(0.05)
    assert httpx.get(bridge.url + "/pause_status").json()["by"] == "tray on test-pc"
    toggle.poll_local()
    text = "\n".join(_walk(icon.menu))
    assert "Resume browser automations [default]" in text
