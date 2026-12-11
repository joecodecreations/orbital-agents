"""The scheduler holds jobs that drive a paused browser controller, and starts them once it is resumed."""

from __future__ import annotations

import json
import time

from orbital.browser.pause import PAUSE_FILE
from orbital.scheduler.scheduler import Scheduler
from scheduler_helpers import py_job, run_until, setup_home

OK = "print('done ok=1')"


def _pause_file(cfg):
    path = cfg.paths.browser_data / PAUSE_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    return path


def _set_local_pause(cfg, paused: bool, until: float | None = None) -> None:
    body = {"paused": paused, "since_ts": time.time(), "until_ts": until, "by": "test"}
    _pause_file(cfg).write_text(json.dumps(body), encoding="utf-8")


def test_browser_nodes_from_job_lane_and_kind(home):
    cfg = setup_home(home, [
        py_job("plain", OK),
        py_job("chrome-lane", OK, lane="chrome-shop"),
        py_job("kind-lane", OK, lane="mail"),
        py_job("named", OK, lane="other", browser=["studio-mac", "local"]),
        py_job("opted-out", OK, lane="chrome-x", browser=False),
    ], lanes={"mail": {"kind": "chrome"}, "other": {"browser": "studio-mac"}})
    s = Scheduler(cfg, notify=False)
    assert s.browser_nodes(s.by_id["plain"]) == []
    assert s.browser_nodes(s.by_id["chrome-lane"]) == ["local"]
    assert s.browser_nodes(s.by_id["kind-lane"]) == ["local"]
    assert s.browser_nodes(s.by_id["named"]) == ["studio-mac", "local"]
    assert s.browser_nodes(s.by_id["opted-out"]) == []


def test_paused_browser_holds_its_jobs_until_resumed(home):
    cfg = setup_home(home, [py_job("shop", OK, lane="chrome-shop"), py_job("plain", OK)], max_parallel=4)
    _set_local_pause(cfg, True)
    s = Scheduler(cfg, notify=False)
    s.step()
    assert "plain" in s.running or s.state["jobs"]["plain"].get("last")
    assert "shop" not in s.running
    assert [row[0] for row in s.queue] == ["shop"]
    snap = {j["id"]: j for j in s.snapshot(time.time())["jobs"]}
    assert snap["shop"]["state"] == "queued" and snap["shop"]["browser_paused_on"] == "local"
    s.step()
    assert "shop" not in s.running, "still held"

    _set_local_pause(cfg, False)
    assert run_until(s, lambda: (s.state["jobs"]["shop"].get("last") or {}).get("status") == "ok")
    assert "browser_paused_on" not in s.state["jobs"]["shop"]


def test_a_timed_pause_that_ran_out_does_not_hold(home):
    cfg = setup_home(home, [py_job("shop", OK, lane="chrome-shop")])
    _set_local_pause(cfg, True, until=time.time() - 5)
    s = Scheduler(cfg, notify=False)
    s.step()
    assert "shop" in s.running or (s.state["jobs"]["shop"].get("last") or {}).get("status") == "ok"


def test_paused_time_does_not_count_toward_the_timeout(home):
    """A browser job that waits through a pause is not killed for being slow."""
    sleep = "import time; time.sleep(1.6); print('done ok=1')"
    cfg = setup_home(home, [py_job("shop", sleep, lane="chrome-shop", timeout=1)])
    s = Scheduler(cfg, notify=False)
    s.step()
    assert "shop" in s.running
    _set_local_pause(cfg, True)
    assert run_until(s, lambda: "shop" not in s.running, timeout=10)
    assert s.state["jobs"]["shop"]["last"]["status"] == "ok"
