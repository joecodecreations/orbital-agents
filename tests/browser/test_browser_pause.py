"""The browser controller's pause switch: bridge, client (waits and carries on), CLI, saved state."""

from __future__ import annotations

import json
import threading
import time

import httpx
import pytest

from browser_helpers import write_config
from orbital.browser import BrowserClient, BrowserPaused
from orbital.browser import client as client_mod
from orbital.browser.pause import normalize, parse_duration, read_pause
from orbital.cli.main import main as cli_main


@pytest.fixture
def client(bridge, fake_extension):
    return BrowserClient(url=bridge.url, timeout=10, wait_if_paused=False)


def test_pause_refuses_page_commands_and_resume_lets_them_through(bridge, client, fake_extension):
    assert client.pause_status()["paused"] is False
    info = client.pause(by="test on here", reason="using Chrome")
    assert info["paused"] is True and info["by"] == "test on here" and info["reason"] == "using Chrome"
    assert httpx.get(bridge.url + "/health").json()["paused"] is True

    before = len(fake_extension.received)
    with pytest.raises(BrowserPaused) as caught:
        client.navigate("https://example.com/")
    assert caught.value.status == 423
    assert caught.value.pause["paused"] is True
    assert "paused" in str(caught.value)
    r = httpx.post(bridge.url + "/navigate", json={"url": "https://example.com/"})
    assert r.status_code == 423 and r.json()["paused"] is True
    time.sleep(0.3)
    assert len(fake_extension.received) == before, "nothing may reach Chrome while paused"

    # The extension's own status still answers, and so does the bridge's.
    assert client.call("status")["build"] == "test"
    assert client.status()["pause"]["paused"] is True

    assert client.resume(by="test")["paused"] is False
    assert client.navigate("https://example.com/")["url"] == "https://example.com/"


def test_pause_and_resume_as_relay_actions(bridge, fake_extension):
    """The hub relay always forwards to POST /command {action}: pause works through it."""
    r = httpx.post(bridge.url + "/command", json={"action": "pause", "params": {"by": "hub", "minutes": 5}})
    assert r.status_code == 200 and r.json()["paused"] is True and r.json()["until"]
    r = httpx.post(bridge.url + "/command", json={"action": "pause_status", "params": {}})
    assert r.json()["paused"] is True and r.json()["by"] == "hub"
    r = httpx.post(bridge.url + "/command", json={"action": "eval", "params": {"code": "1"}})
    assert r.status_code == 423
    r = httpx.post(bridge.url + "/command", json={"action": "resume", "params": {"by": "hub"}})
    assert r.json()["paused"] is False
    r = httpx.post(bridge.url + "/command", json={"action": "eval", "params": {"code": "1"}})
    assert r.status_code == 200 and r.json()["ok"] is True


def test_pause_survives_a_bridge_restart(make_bridge):
    first = make_bridge()
    httpx.post(first.url + "/pause", json={"by": "me"})
    first.stop()
    second = make_bridge()
    info = httpx.get(second.url + "/pause_status").json()
    assert info["paused"] is True and info["by"] == "me"
    path = second.settings.data_dir / "pause.json"
    assert read_pause(path)["paused"] is True
    httpx.post(second.url + "/resume", json={})
    assert read_pause(path)["paused"] is False


def test_timed_pause_runs_out(bridge):
    httpx.post(bridge.url + "/pause", json={"minutes": 0.01, "by": "me"})   # 0.6 s
    assert httpx.get(bridge.url + "/pause_status").json()["paused"] is True
    time.sleep(0.8)
    info = httpx.get(bridge.url + "/pause_status").json()
    assert info["paused"] is False and info["changed_by"] == "timer"


def test_bad_minutes_is_400(bridge):
    r = httpx.post(bridge.url + "/pause", json={"minutes": -3})
    assert r.status_code == 400
    assert httpx.get(bridge.url + "/pause_status").json()["paused"] is False


def test_client_waits_through_a_pause_and_carries_on(bridge, fake_extension, monkeypatch):
    monkeypatch.setattr(client_mod, "PAUSE_POLL_S", 0.1)
    notices = []
    waiting = BrowserClient(url=bridge.url, timeout=10, on_pause=lambda node, info: notices.append(info))
    httpx.post(bridge.url + "/pause", json={"by": "menu bar on test"})
    threading.Timer(0.6, lambda: httpx.post(bridge.url + "/resume", json={"by": "tray on other"})).start()
    started = time.time()
    assert waiting.navigate("https://example.com/")["url"] == "https://example.com/"
    assert time.time() - started >= 0.5
    assert len(notices) == 1 and notices[0].get("by") == "menu bar on test"


def test_client_pause_wait_cap(bridge, fake_extension, monkeypatch):
    monkeypatch.setattr(client_mod, "PAUSE_POLL_S", 0.05)
    capped = BrowserClient(url=bridge.url, timeout=10, pause_wait=0.2, on_pause=lambda *a: None)
    httpx.post(bridge.url + "/pause", json={})
    with pytest.raises(BrowserPaused):
        capped.eval("1")


def test_queued_commands_are_refused_when_a_pause_starts(bridge):
    """A command waiting for the extension when the pause starts is answered 'paused', never run later."""
    r = httpx.post(bridge.url + "/command", json={"action": "eval", "params": {"code": "1"}, "wait": False})
    cid = r.json()["id"]
    info = httpx.post(bridge.url + "/pause", json={}).json()
    assert info["refused_queued"] == 1
    got = httpx.get(bridge.url + f"/result/{cid}").json()
    assert got["paused"] is True and got["ok"] is False
    assert httpx.get(bridge.url + "/status").json()["queue"]["waiting"] == 0


def test_extension_poll_reports_pause(bridge):
    q = "/ext/commands?wait_ms=0&instance=x"
    assert httpx.get(bridge.url + q).json()["paused"] is False
    httpx.post(bridge.url + "/pause", json={})
    assert httpx.get(bridge.url + q).json()["paused"] is True


def test_cli_pause_resume_and_paused(orbital_home, bridge, fake_extension, capsys):
    write_config(orbital_home, f"[browser]\nbridge_port = {bridge.port}\n")
    assert cli_main(["browser", "pause", "--for", "30m", "--reason", "demo"]) == 0
    assert "paused until" in capsys.readouterr().out
    info = httpx.get(bridge.url + "/pause_status").json()
    assert info["paused"] is True and info["reason"] == "demo" and info["by"].startswith("cli on ")
    assert cli_main(["browser", "paused", "--json"]) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["nodes"][0]["kind"] == "local" and data["nodes"][0]["paused"] is True
    assert cli_main(["browser", "paused"]) == 0
    assert "PAUSED" in capsys.readouterr().out
    assert cli_main(["browser", "resume"]) == 0
    assert "resumed" in capsys.readouterr().out
    assert httpx.get(bridge.url + "/pause_status").json()["paused"] is False
    assert cli_main(["browser", "pause", "--for", "soon"]) == 2


def test_parse_duration():
    assert parse_duration(None) is None
    assert parse_duration("") is None
    assert parse_duration("15m") == 15
    assert parse_duration("2h") == 120
    assert parse_duration("1d") == 1440
    assert parse_duration("45") == 45
    assert parse_duration("90s") == 1.5
    with pytest.raises(ValueError):
        parse_duration("later")


def test_normalize_expired_and_missing(tmp_path):
    assert read_pause(tmp_path / "nope.json")["paused"] is False
    now = time.time()
    out = normalize({"paused": True, "since_ts": now - 100, "until_ts": now - 1, "by": "x"}, now)
    assert out["paused"] is False and out["changed_by"] == "timer"
    out = normalize({"paused": True, "since_ts": now - 100, "until_ts": None, "by": "x"}, now)
    assert out["paused"] is True and out["paused_for_s"] == 100
