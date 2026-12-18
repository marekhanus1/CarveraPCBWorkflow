"""Hub delivery order == event id order (SSE subscribers and listeners), also when a listener
publishes reentrantly (history recorder: job_aborted -> history_run_ended) and with two producer
threads (machine thread + web loop)."""

import asyncio
import threading

from carvera_web import core


def _drain_queue(q: asyncio.Queue) -> list[dict]:
    out = []
    while not q.empty():
        out.append(q.get_nowait())
    return out


def _run(loop, coro):
    return loop.run_until_complete(coro)


def _sse_events(loop, q) -> list[dict]:
    async def settle():  # let the call_soon_threadsafe callbacks run
        for _ in range(5):
            await asyncio.sleep(0)
    _run(loop, settle())
    return [m for m in _drain_queue(q) if m["kind"] == "event"]


def test_reentrant_publish_keeps_id_order():
    loop = asyncio.new_event_loop()
    try:
        hub = core.Hub()
        hub.attach_loop(loop)
        q = _run(loop, _async(hub.subscribe))
        first_seen, second_seen = [], []

        def recorder(ev):  # like history.HistoryRecorder: publishes from inside the listener
            first_seen.append(ev["id"])
            if ev["type"] == "job_aborted":
                hub.publish_event("history_run_ended", run={})

        hub.add_listener(recorder)
        hub.add_listener(lambda ev: second_seen.append(ev["id"]))

        hub.publish_event("job_started", file="a.nc")
        hub.publish_event("job_aborted", file="a.nc")
        hub.publish_event("upload_done", file="b.nc")

        sse = _sse_events(loop, q)
        ids = [m["data"]["id"] for m in sse]
        assert [m["data"]["type"] for m in sse] == ["job_started", "job_aborted", "history_run_ended", "upload_done"]
        assert ids == [1, 2, 3, 4]
        assert first_seen == [1, 2, 3, 4]
        assert second_seen == [1, 2, 3, 4]
        assert [e["id"] for e in hub.recent_events()] == [1, 2, 3, 4]
    finally:
        loop.close()


def test_state_listener_after_snapshot_events_and_reentrant_ones():
    loop = asyncio.new_event_loop()
    try:
        hub = core.Hub()
        hub.attach_loop(loop)
        q = _run(loop, _async(hub.subscribe))
        seen = []
        hub.add_listener(lambda ev: (seen.append(("ev", ev["id"])),
                                     ev["type"] == "x" and hub.publish_event("y")))
        hub.add_state_listener(lambda s: seen.append(("state", s.get("state"))))
        hub.publish_event("x")
        hub.publish({"ready": True, "connected": True, "state": "Idle", "playing": False})
        assert seen == [("ev", 1), ("ev", 2), ("state", "Idle")]
        ids = [m["data"]["id"] for m in _sse_events(loop, q)]
        assert ids == [1, 2]
    finally:
        loop.close()


def test_two_producer_threads_monotonic_on_subscriber_queue():
    loop = asyncio.new_event_loop()
    try:
        hub = core.Hub()
        hub.attach_loop(loop)
        q = _run(loop, _async(hub.subscribe))
        q._maxsize = 0  # unbounded for the test: no drop-oldest
        seen = []
        seen_lock = threading.Lock()

        def listener(ev):
            with seen_lock:
                seen.append(ev["id"])
            if ev["type"] == "a" and ev["id"] % 7 == 0:  # some reentrant publishes in the mix
                hub.publish_event("reentrant")

        hub.add_listener(listener)
        n = 400
        start = threading.Barrier(2)

        def producer(type_):
            start.wait()
            for _ in range(n):
                hub.publish_event(type_)

        ts = [threading.Thread(target=producer, args=(t,)) for t in ("a", "b")]
        for t in ts:
            t.start()
        for t in ts:
            t.join()

        ids = [m["data"]["id"] for m in _sse_events(loop, q)]
        total = hub._seq
        assert total >= 2 * n
        assert ids == list(range(1, total + 1))
        assert seen == list(range(1, total + 1))
    finally:
        loop.close()


async def _async(fn):
    return fn()
