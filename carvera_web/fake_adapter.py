"""Fake adapter for dev/test without the Controller GUI or the machine.

Same interface as adapter.KivyControllerAdapter: attach(), detach(), upload_to_sd(path).

The web never controls the machine, so the "user actions at the Controller" are simulated by
dev-only scenarios (POST /api/fake/scenario, fake mode only):
  start      the user started the selected file in the Controller: Run with rising progress,
             at 40 % state Tool waiting for T2; the simulated user confirms the tool change after
             `tool_wait` seconds (or immediately with scenario tool_done); then finished -> Idle
  tool_done  confirm the pending tool change now
  alarm      start a job that goes to Alarm at 30 %;  clear_alarm -> Idle
  disconnect / connect
Uploading to the "SD card" just records the file and selects it after ~2 s.
"""

from __future__ import annotations

import os
import threading
import time

from . import core

DEFAULT_TOOLS = {
    1: "V-bit 0.2 mm",
    2: "End mill 0.8 mm",
    3: "Drill 0.8 mm",
}
SCENARIOS = ("start", "job", "tool_done", "alarm", "clear_alarm", "disconnect", "connect")


def _header_tools(path: str) -> dict:
    try:
        from .jobs import parse_gcode_tools

        return {t["number"]: t["name"] for t in parse_gcode_tools(path) if t.get("name")}
    except Exception:  # noqa: BLE001
        return {}


class FakeAdapter:
    def __init__(self, hub: core.Hub, speed: float = 1.0, tick: float = 0.25, tool_wait: float = 8.0,
                 upload_delay: float = 2.0):
        self.hub = hub
        self.speed = speed
        self.tick = tick
        self.tool_wait = tool_wait
        self.upload_delay = upload_delay
        self._lock = threading.RLock()
        self._upload_lock = threading.Lock()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.scenario = "start"
        self.sd_files: list[dict] = []  # what was "uploaded to the SD card"
        self.tools = dict(DEFAULT_TOOLS)
        self.s = {
            "connected": True,
            "state": "Idle",
            "playing": False,
            "file": "/sd/gcodes/demo_pcb.nc",
            "percent": 0.0,
            "seconds": 0.0,
            "tool": 1,
            "target_tool": -1,
            "alarm_message": "",
            "upload_until": 0.0,
            "upload_active": False,
            "upload": {"state": "idle", "file": "", "remote": "", "message": "", "ts": 0.0},
            "tool_wait_since": None,
            "tool_change_done": False,
            "x": 0.0,
        }

    # ------------------------------------------------------------ lifecycle
    def attach(self, *_a) -> None:
        self._thread = threading.Thread(target=self._loop, name="fake-machine", daemon=True)
        self._thread.start()

    def detach(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        while not self._stop.is_set():
            self.step(self.tick * self.speed)
            time.sleep(self.tick)

    def step(self, dt: float) -> dict:
        """Advance the simulation by dt seconds and publish a snapshot (also used by tests)."""
        with self._lock:
            self._step(dt)
            snap = self._snapshot()
        self.hub.publish(snap)
        return snap

    # ------------------------------------------------------------ simulation
    def _line(self, text: str) -> None:
        self.hub.publish_line(text)

    def _step(self, dt: float) -> None:
        s = self.s
        now = time.time()
        up = s["upload"]
        if s["upload_active"] and now >= s["upload_until"]:
            up.update(state="done", remote="/sd/gcodes/" + up["file"], message="Nahráno a vybráno v Controlleru.")
            s["upload_active"] = False
            s["file"] = up["remote"]
            self.sd_files.append({"name": up["file"], "remote": up["remote"], "ts": now})
            self.hub.publish_event("upload_done", file=up["file"], remote=up["remote"])
        if s["state"] == "Tool" and s["tool_wait_since"] is not None and now - s["tool_wait_since"] >= self.tool_wait / max(self.speed, 1e-6):
            self._confirm_tool()
        if s["state"] != "Run" or not s["playing"]:
            return
        s["seconds"] += dt
        s["percent"] = min(100.0, s["percent"] + dt * 4.0)  # 4 %/s at speed 1 -> ~25 s job
        s["x"] = (s["x"] + dt * 5) % 100
        if self.scenario == "alarm" and s["percent"] >= 30:
            s.update(state="Alarm", alarm_message="Fake: limit switch triggered", playing=False)
            self._line("Aborted by halt")
            return
        if not s["tool_change_done"] and s["percent"] >= 40:
            s.update(state="Tool", target_tool=2, tool_wait_since=now)
            return
        if s["percent"] >= 100:
            self._line("Done printing file")
            s.update(state="Idle", playing=False, target_tool=-1)

    def _confirm_tool(self) -> None:
        s = self.s
        s.update(state="Run", tool=s["target_tool"], target_tool=-1, tool_wait_since=None, tool_change_done=True)

    def _snapshot(self) -> dict:
        s = self.s
        state = s["state"] if s["connected"] else "N/A"
        run = state == "Run"
        pct = s["percent"]
        remaining = (s["seconds"] / pct * (100 - pct)) if s["playing"] and pct > 1 else None
        return {
            "ready": True,
            "ts": time.time(),
            "controller_version": "fake",
            "fake": True,
            "scenario": self.scenario,
            "connected": s["connected"],
            "state": state,
            "playing": s["playing"],
            "file": s["file"],
            "wpos": {"x": round(s["x"], 3), "y": 12.5, "z": -0.1 if run else 5.0, "a": 0.0},
            "mpos": {"x": round(s["x"] - 200, 3), "y": -120.0, "z": -20.1 if run else -15.0, "a": 0.0},
            "spindle_rpm": 12000.0 if run else 0.0,
            "spindle_target": 12000.0 if s["playing"] else 0.0,
            "feed": 300.0 if run else 0.0,
            "feed_override": 100,
            "spindle_override": 100,
            "progress": {"percent": int(pct), "lines": int(pct * 30), "seconds": int(s["seconds"]),
                         "remaining": remaining},
            "tool": s["tool"],
            "tool_name": self.tools.get(s["tool"], ""),
            "target_tool": s["target_tool"] if state == "Tool" else -1,
            "target_tool_name": self.tools.get(s["target_tool"], "") if state == "Tool" else "",
            "alarm_message": s["alarm_message"],
            "halt_reason": 1,
            "auto_ext_out": False,
            "firmware_version": "fake" if s["connected"] else "",
            "model": "CA1" if s["connected"] else "",
            "busy": s["upload_active"],
            "popup_open": False,
            "upload": dict(s["upload"]),
            "upload_in_progress": s["upload_active"],
            "has_atc": False,
        }

    def _start_job(self) -> None:
        s = self.s
        if not s["connected"] or s["state"] != "Idle" or s["playing"]:
            raise core.ActionError("not_idle", "FAKE: úlohu lze spustit jen v Idle.")
        s.update(state="Run", playing=True, percent=0.0, seconds=0.0, tool=1, target_tool=-1,
                 tool_change_done=False, tool_wait_since=None, alarm_message="")
        self._line("Playing " + s["file"])

    def machine_info(self) -> dict:
        return {"controller_version": "fake", "firmware_version": "fake-2.2.0c", "model": "C1",
                "community_firmware": True}

    # ---------------------------------------------------------------- dev hooks
    def set_scenario(self, name: str) -> dict:
        if name not in SCENARIOS:
            raise core.ActionError("invalid_scenario", "Scénář: " + " | ".join(SCENARIOS), 400)
        with self._lock:
            s = self.s
            if name == "disconnect":
                s.update(connected=False, playing=False)
            elif name == "connect":
                s.update(connected=True, state="Idle", playing=False, target_tool=-1)
            elif name == "tool_done":
                if s["state"] != "Tool":
                    raise core.ActionError("not_in_tool_state", "FAKE: stroj nečeká na výměnu nástroje.")
                self._confirm_tool()
            elif name == "clear_alarm":
                s.update(state="Idle", alarm_message="", playing=False)
            else:  # start / job / alarm
                self.scenario = "alarm" if name == "alarm" else "start"
                self._start_job()
        return {"ok": True, "scenario": name}

    # ---------------------------------------------------------------- upload
    def upload_to_sd(self, path: str, timeout: float = 5.0) -> dict:
        if not self._upload_lock.acquire(blocking=False):
            raise core.ActionError("upload_in_progress", "Už probíhá jiný přenos souboru.")
        try:
            with self._lock:
                core.check_upload_guard(self._snapshot())
                s = self.s
                name = os.path.basename(path)
                if not os.path.isfile(path):
                    raise core.ActionError("no_file", "Lokální soubor neexistuje.", 500)
                self.tools = _header_tools(path) or dict(DEFAULT_TOOLS)
                s["upload_active"] = True
                s["upload_until"] = time.time() + self.upload_delay
                s["upload"] = {"state": "uploading", "file": name, "remote": "/sd/gcodes/" + name,
                               "message": "", "ts": time.time()}
                return {"ok": True, "remote_dir": "/sd/gcodes", "remote": "/sd/gcodes/" + name, "file": name}
        finally:
            self._upload_lock.release()
