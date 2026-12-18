import json
from types import SimpleNamespace

from blueferry import pairing_diagnostics, pairing_trace, quirks_report
from blueferry.models import BackendStatus


def test_repeated_polls_merge_short_lived_retries_in_source_order(monkeypatch, tmp_path):
    now = [10_000_000_000]
    monkeypatch.setattr(pairing_trace.time, "monotonic_ns", lambda: now[0])
    trace = pairing_trace.PairingTrace()
    trace.mark("ancs_subscribed")  # older than this pairing attempt
    attempt = {"_t0": 11.0, "timeline": [{"t": 0.2, "event": "waiting_for_transports"}]}

    def poll():
        status = BackendStatus.from_dict(json.loads(json.dumps({
            "pairing_trace": trace.snapshot(), "ancs_subscribed": True,
            "obex_open_failures": {"map": "forbidden"},
        })))
        pairing_diagnostics.remember_daemon_status(attempt, status)

    now[0] = 11_100_000_000
    trace.mark("map_open_start")
    trace.mark("map_open_forbidden")
    trace.mark("ancs_subscribed")
    now[0] = 11_250_000_000
    poll()
    trace.mark("map_open_start")
    trace.mark("map_open_forbidden")
    now[0] += 100
    poll()
    poll()
    assert [(row["t"], row["event"]) for row in attempt["timeline"]] == [
        (0.1, "map_open_start"), (0.1, "map_open_forbidden"), (0.1, "ancs_subscribed"),
        (0.2, "waiting_for_transports"), (0.25, "map_open_start"), (0.25, "map_open_forbidden"),
    ]
    path = quirks_report.save_report(attempt, directory=tmp_path)
    assert "_trace_ns" not in json.loads(path.read_text())


def test_trace_drops_untrusted_data_and_expires(monkeypatch):
    now = [10_000_000_000]
    monkeypatch.setattr(pairing_trace.time, "monotonic_ns", lambda: now[0])
    trace = pairing_trace.PairingTrace()
    trace.mark("patient name")
    assert trace.snapshot() == []
    attempt = {"_t0": 9.0, "timeline": []}
    status = SimpleNamespace(extra={"pairing_trace": [
        [now[0], "private"], [now[0], {}], [now[0] + 100, "map_open_start"],
        [True, "pbap_open_failed"], [now[0], "ancs_probe_start", "unexpected"], None,
    ]})
    pairing_diagnostics.remember_daemon_status(attempt, status)
    assert not attempt["timeline"]
    for _ in range(500):
        trace.mark("pbap_open_start")
    assert len(trace.snapshot()) == 128
    assert trace.snapshot()[-1][1] == "pairing_trace_truncated"
    now[0] += 121_000_000_000
    trace.mark("pbap_open_ok")
    assert trace.snapshot() == []


def test_map_refusal_does_not_acquire_a_second_poll_time_failure(monkeypatch):
    monkeypatch.setattr(pairing_trace.time, "monotonic_ns", lambda: 10_000_000_000)
    attempt = {"_t0": 9.0, "timeline": []}
    status = SimpleNamespace(extra={
        "pairing_trace": [[9_500_000_000, "map_open_refused"]],
        "obex_open_failures": {"map": "failed"},
    })
    pairing_diagnostics.remember_daemon_status(attempt, status)
    assert attempt["timeline"] == [{"t": 0.5, "event": "map_open_refused"}]
