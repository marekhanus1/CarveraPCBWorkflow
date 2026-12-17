"""Safety check for deploy/carvera-web-*.sh (stdlib only, run by common.sh, not imported).

    python3 safety_check.py check STATE_FILE JOBS_FILE   -> exit 0 safe | 2 unsafe | 3 cannot verify
    python3 safety_check.py fake STATE_FILE              -> exit 0 if /api/state says "fake": true, else 1

Bodies of GET /api/state and GET /api/jobs are passed as FILES (not argv: no size limit).
Fail-SAFE: anything unexpected (not a dict, ready != true, stale or missing ts, missing or
mistyped keys, a machine state outside the allowlist) is "cannot verify" (3) or "unsafe" (2),
never "safe". Never prints a traceback.
"""

import json
import sys
import time

# Machine states in which stopping the Controller cannot interrupt anything on the machine.
SAFE_STATES = ("Idle", "Alarm", "Sleep")
DISCONNECTED_STATE = "N/A"
MAX_AGE = 10.0  # s; the adapter publishes a snapshot several times per second


class Invalid(Exception):
    pass


def _load(path, what):
    try:
        with open(path, "rb") as f:
            return json.loads(f.read().decode("utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        raise Invalid("%s není platný JSON" % what) from None


def _typed(d, key, types, what, required=True):
    if key not in d:
        if required:
            raise Invalid("v %s chybí klíč %r" % (what, key))
        return None
    v = d[key]
    # bool is a subclass of int: a number must not be True/False and vice versa
    if not isinstance(v, types) or (bool not in types and isinstance(v, bool)):
        raise Invalid("v %s má klíč %r nečekaný typ (%s)" % (what, key, type(v).__name__))
    return v


def check(state_path, jobs_path):
    s = _load(state_path, "/api/state")
    if not isinstance(s, dict):
        raise Invalid("/api/state není JSON objekt")
    if s.get("ready") is not True:
        raise Invalid("web ještě nezná stav stroje (ready není true – Controller se teprve spouští?)")
    ts = _typed(s, "ts", (int, float), "/api/state")
    age = time.time() - ts
    if abs(age) >= MAX_AGE:
        raise Invalid("stav v /api/state je zastaralý (ts před %.0f s) – Controller nereaguje?" % age)
    state = _typed(s, "state", (str,), "/api/state")
    playing = _typed(s, "playing", (bool,), "/api/state")
    connected = _typed(s, "connected", (bool,), "/api/state")
    upload_in_progress = _typed(s, "upload_in_progress", (bool,), "/api/state", required=False)
    busy = _typed(s, "busy", (bool,), "/api/state", required=False)
    loading = _typed(s, "controller_loading", (bool,), "/api/state", required=False)
    up = s.get("upload")
    if up is None:
        up = {}
    if not isinstance(up, dict):
        raise Invalid("v /api/state má klíč 'upload' nečekaný typ (%s)" % type(up).__name__)
    prog = s.get("progress")
    percent = prog.get("percent", "?") if isinstance(prog, dict) else "?"

    jobs = _load(jobs_path, "/api/jobs")
    if not isinstance(jobs, list):
        raise Invalid("/api/jobs není JSON seznam")

    reasons = []
    if playing:
        reasons.append("běží úloha %s (%s %%)" % (s.get("file") or "?", percent))
    if connected and state not in SAFE_STATES:
        if state == "Tool":
            reasons.append("stroj čeká na výměnu nástroje (stav Tool) – potvrzuje se v Controlleru")
        else:
            reasons.append("stroj je ve stavu %s (bezpečné jsou jen %s nebo odpojeno)"
                           % (state or "?", ", ".join(SAFE_STATES)))
    if upload_in_progress or up.get("state") == "uploading":
        reasons.append("probíhá přenos souboru do Carvery (%s)" % (up.get("file") or "?"))
    elif busy:
        reasons.append("Controller právě přenáší / načítá soubor")
    if loading:
        reasons.append("Controller se právě připojuje ke stroji / načítá")
    gen = [j.get("name") or j.get("id") for j in jobs if isinstance(j, dict) and j.get("status") == "generating"]
    if gen:
        reasons.append("generuje se G-code (job %s)" % ", ".join(map(str, gen)))
    print("  stav: %s, připojeno: %s, playing: %s"
          % (state if connected else "%s (odpojeno)" % (state or DISCONNECTED_STATE), connected, playing))
    for r in reasons:
        print("  - " + r)
    return 2 if reasons else 0


def main(argv):
    try:
        if len(argv) == 4 and argv[1] == "check":
            return check(argv[2], argv[3])
        if len(argv) == 3 and argv[1] == "fake":
            try:
                s = _load(argv[2], "/api/state")
            except Invalid:
                return 1
            return 0 if isinstance(s, dict) and s.get("fake") is True else 1
        print("  - safety_check.py: špatné argumenty")
        return 3
    except Invalid as e:
        print("  - neplatná odpověď webu: %s" % e)
        return 3
    except Exception as e:  # noqa: BLE001 - fail safe, no traceback
        print("  - neplatná odpověď webu (%s: %s)" % (type(e).__name__, e))
        return 3


if __name__ == "__main__":
    sys.exit(main(sys.argv))
