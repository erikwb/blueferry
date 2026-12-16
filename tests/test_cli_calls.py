"""`blueferry calls` CLI presentation over a fake backend client."""
from __future__ import annotations

from typer.testing import CliRunner

from blueferry import cli_calls
from blueferry.cli import app
from blueferry.client import BackendError
from blueferry.models import CallsSnapshot


class FakeClient:
    def __init__(self, calls=(), state="ready", error=None) -> None:
        self.snapshot = CallsSnapshot.from_dict({"state": state, "calls": list(calls)})
        self.error = error
        self.requests: list[tuple] = []

    def _record(self, *request):
        if self.error is not None:
            raise BackendError(self.error)
        self.requests.append(request)

    def set_calls_enabled(self, enabled):
        self._record("set_enabled", enabled)
        return {"calls_enabled": enabled, "calls_state": "unavailable" if enabled else "disabled"}

    def calls(self):
        if self.error is not None:
            raise BackendError(self.error)
        return self.snapshot

    def dial(self, number):
        self._record("dial", number)
        return "voicecall05"

    def answer_call(self, call_id):
        self._record("answer", call_id)

    def hangup_call(self, call_id):
        self._record("hangup", call_id)

    def hangup_all_calls(self):
        self._record("hangup_all")

    def send_call_tones(self, call_id, tones):
        self._record("tones", call_id, tones)

    def swap_calls(self):
        self._record("swap")

    def hold_and_answer_call(self):
        self._record("hold_and_answer")

    def call_audio_devices(self):
        if self.error is not None:
            raise BackendError(self.error)
        return {
            "outputs": [{"name": "alsa_output.a50", "description": "A50\x1b[2J", "default": True}],
            "inputs": [],
            "output": "alsa_output.gone",
            "input": "",
        }

    def set_call_audio_device(self, direction, name):
        self._record("audio", direction, name)
        return {"calls_audio_output": name}

    def set_call_audio_device_for_call(self, direction, name):
        self._record("audio_call", direction, name)

    def set_call_muted(self, muted):
        self._record("mute", muted)


def _call(call_id="voicecall01", state="incoming", **extra):
    return {"call_id": call_id, "state": state, "direction": "incoming",
            "number": "+41791234567", "contact_name": "Alice", **extra}


def _invoke(monkeypatch, client, *args):
    monkeypatch.setattr(cli_calls, "_client", lambda: client)
    return CliRunner().invoke(app, ["calls", *args])


def test_listing_shows_state_and_escaped_callers(monkeypatch) -> None:
    client = FakeClient([_call(contact_name="Evil\x1b[2J")])

    result = _invoke(monkeypatch, client)

    assert result.exit_code == 0
    assert "Calls: ready" in result.output
    assert "voicecall01" in result.output and "+41791234567" in result.output
    assert "\x1b[2J" not in result.output


def test_listing_shows_how_long_an_answered_call_runs() -> None:
    from blueferry.cli_calls import _describe
    from blueferry.models import CallInfo

    active = CallInfo.from_dict(_call(
        state="active", active_since="2026-10-26T10:00:00+00:00",
    ))
    now = 1793008800.0 + 3725  # 2026-10-26T10:00:00Z + 1:02:05
    assert _describe(active, now).endswith(" 1:02:05")
    ringing = CallInfo.from_dict(_call())
    assert _describe(ringing, now).endswith("(+41791234567)")
    older = CallInfo.from_dict(_call(state="active"))
    assert _describe(older, now).endswith("(+41791234567)")


def test_disabled_listing_explains_the_opt_in(monkeypatch) -> None:
    result = _invoke(monkeypatch, FakeClient(error="phone calls are disabled"))

    assert result.exit_code == 3
    assert "phone calls are disabled" in result.output


def test_answer_defaults_to_the_single_ringing_call(monkeypatch) -> None:
    client = FakeClient([_call(), _call("voicecall02", "active")])

    result = _invoke(monkeypatch, client, "answer")

    assert result.exit_code == 0
    assert client.requests == [("answer", "voicecall01")]


def test_ambiguous_default_requires_an_explicit_call_id(monkeypatch) -> None:
    client = FakeClient([_call("voicecall01", "active"), _call("voicecall02", "held")])

    result = _invoke(monkeypatch, client, "hangup")

    assert result.exit_code == 2
    assert client.requests == []
    assert _invoke(monkeypatch, client, "hangup", "voicecall02").exit_code == 0
    assert client.requests == [("hangup", "voicecall02")]


def test_dial_dtmf_and_multi_call_commands(monkeypatch) -> None:
    client = FakeClient([_call(state="active")])

    assert _invoke(monkeypatch, client, "dial", "--yes", "+41 79 123 45 67").exit_code == 0
    assert _invoke(monkeypatch, client, "dtmf", "12#").exit_code == 0
    assert _invoke(monkeypatch, client, "hangup", "--all").exit_code == 0
    assert _invoke(monkeypatch, client, "swap").exit_code == 0
    assert _invoke(monkeypatch, client, "hold-answer").exit_code == 0

    assert client.requests == [
        ("dial", "+41 79 123 45 67"), ("tones", "voicecall01", "12#"),
        ("hangup_all",), ("swap",), ("hold_and_answer",),
    ]


def test_dtmf_without_an_active_call_fails_before_the_backend(monkeypatch) -> None:
    client = FakeClient([_call(state="incoming")])

    result = _invoke(monkeypatch, client, "dtmf", "1")

    assert result.exit_code == 2
    assert client.requests == []


def test_hangup_rejects_a_call_id_together_with_all(monkeypatch) -> None:
    client = FakeClient([_call(state="active")])

    result = _invoke(monkeypatch, client, "hangup", "voicecall01", "--all")

    assert result.exit_code == 2
    assert client.requests == []


def test_dial_asks_first_and_refuses_without_a_terminal(monkeypatch) -> None:
    client = FakeClient()
    monkeypatch.setattr(cli_calls, "_interactive", lambda: False)

    result = _invoke(monkeypatch, client, "dial", "0441234567")

    assert result.exit_code == 2 and "--yes" in result.output
    assert client.requests == []


def test_dial_confirmation_can_be_declined_or_accepted(monkeypatch) -> None:
    client = FakeClient()
    monkeypatch.setattr(cli_calls, "_client", lambda: client)
    monkeypatch.setattr(cli_calls, "_interactive", lambda: True)

    declined = CliRunner().invoke(app, ["calls", "dial", "0441234567"], input="n\n")
    assert declined.exit_code == 1 and client.requests == []
    assert "Call 0441234567 through the iPhone?" in declined.output

    accepted = CliRunner().invoke(app, ["calls", "dial", "0441234567"], input="y\n")
    assert accepted.exit_code == 0
    assert client.requests == [("dial", "0441234567")]


def test_enable_and_disable_save_the_opt_in(monkeypatch) -> None:
    client = FakeClient()

    enabled = _invoke(monkeypatch, client, "enable")
    disabled = _invoke(monkeypatch, client, "disable")

    assert enabled.exit_code == 0 and "Phone calls enabled." in enabled.output
    assert "Calls: unavailable" in enabled.output
    assert disabled.exit_code == 0 and "Phone calls disabled." in disabled.output
    assert client.requests == [("set_enabled", True), ("set_enabled", False)]


def test_audio_lists_choices_devices_and_the_running_call(monkeypatch) -> None:
    client = FakeClient([_call(state="active")])
    client.snapshot = CallsSnapshot.from_dict({"state": "ready", "calls": [], "audio": {
        "state": "ready",
        "output": {"selected": "alsa_output.gone", "missing": True, "stream": True,
                   "description": "Built-in Audio"},
        "input": {"stream": True, "description": "A50 Chat"},
    }})

    result = _invoke(monkeypatch, client, "audio")

    assert result.exit_code == 0
    assert "Speaker: alsa_output.gone (not connected)" in result.output
    assert "Microphone: same as system" in result.output
    assert "Built-in Audio — chosen device missing" in result.output
    assert "alsa_output.a50" in result.output and "(system default)" in result.output
    assert "\x1b[2J" not in result.output


def test_audio_choices_are_saved_or_used_for_this_call(monkeypatch) -> None:
    client = FakeClient()

    saved = _invoke(monkeypatch, client, "audio", "output", "alsa_output.a50")
    system = _invoke(monkeypatch, client, "audio", "input", "system")
    this_call = _invoke(monkeypatch, client, "audio", "input", "alsa_input.cam", "--this-call")

    assert saved.exit_code == system.exit_code == this_call.exit_code == 0
    assert "Speaker for calls: alsa_output.a50." in saved.output
    assert "Microphone for calls: same as system." in system.output
    assert "Microphone for this call: alsa_input.cam." in this_call.output
    assert client.requests == [
        ("audio", "output", "alsa_output.a50"), ("audio", "input", ""),
        ("audio_call", "input", "alsa_input.cam"),
    ]


def test_audio_failures_exit_with_the_backend_error(monkeypatch) -> None:
    result = _invoke(monkeypatch, FakeClient(error="no call is in progress"),
                     "audio", "output", "x", "--this-call")

    assert result.exit_code == 3
    assert "no call is in progress" in result.output


def test_mute_on_and_off_for_the_running_call(monkeypatch) -> None:
    client = FakeClient()

    muted = _invoke(monkeypatch, client, "mute", "on")
    unmuted = _invoke(monkeypatch, client, "mute", "OFF")
    wrong = _invoke(monkeypatch, client, "mute", "maybe")

    assert muted.exit_code == unmuted.exit_code == 0
    assert "Requested mute for this call." in muted.output
    assert "Requested unmute for this call." in unmuted.output
    assert wrong.exit_code == 2
    assert client.requests == [("mute", True), ("mute", False)]


def test_mute_without_a_call_reports_the_backend_error(monkeypatch) -> None:
    result = _invoke(monkeypatch, FakeClient(error="no call is in progress"), "mute", "on")

    assert result.exit_code == 3 and "no call is in progress" in result.output


def test_audio_shows_a_muted_microphone(monkeypatch) -> None:
    client = FakeClient([_call(state="active")])
    client.snapshot = CallsSnapshot.from_dict({"state": "ready", "calls": [], "audio": {
        "state": "ready", "muted": True,
        "output": {"stream": True, "description": "Built-in Audio"},
        "input": {"stream": True, "description": "A50 Chat"},
    }})

    result = _invoke(monkeypatch, client, "audio")

    assert "Microphone: A50 Chat (muted for this call)" in result.output
