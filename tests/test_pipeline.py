"""The real pipeline, built with every real service class but never connected."""

from phaedrus.calls import CallSession
from phaedrus.config import Settings
from phaedrus.core import talker
from phaedrus.db.repo import Turn
from phaedrus.voice.pipeline import build_transport, build_worker, conversation_so_far
from phaedrus.voice.tools import CallActions


class _Recorder:
    def caller_said(self, text): ...
    def agent_said(self, text, *, interrupted=False): ...
    def latency(self, seconds): ...


class _Websocket:
    headers: dict = {}


def _settings(**overrides) -> Settings:
    return Settings(
        _env_file=None,
        twilio_account_sid="ACtest",
        twilio_auth_token="token",
        azure_speech_key="key",
        anthropic_api_key="key",
        **overrides,
    )


SESSION = CallSession(websocket=_Websocket(), stream_sid="MZ1", call_sid="CA1", call_id=None)


async def test_the_pipeline_builds_against_this_pipecat_version():
    for settings in (_settings(), _settings(interrupt_min_words=3, agent_name_spoken="Feedrus")):
        worker, gate = build_worker(build_transport(SESSION, settings), settings, _Recorder())
        assert worker is not None and gate is not None


async def test_a_callback_pipeline_builds_with_its_actions_and_history():
    settings = _settings(callbacks_enabled=True)
    actions = CallActions(
        session=SESSION,
        settings=settings,
        repo=None,
        jobs=None,
        caller_words=lambda: [],
        on_call_should_end=lambda: None,
    )
    assert [t.name for t in actions.schema().standard_tools] == [
        talker.DELETE_MY_DATA,
        talker.SCHEDULE_CALLBACK,
        talker.STOP_CALLING,
    ]
    build_worker(
        build_transport(SESSION, settings),
        settings,
        _Recorder(),
        messages=conversation_so_far(
            earlier_call=[Turn(1, "agent", "What's your picture of it?", False, None)],
            this_call=[],
        ),
        call="callback",
        actions=actions,
    )


def test_a_callback_continues_the_earlier_conversation():
    earlier = [Turn(1, "agent", "Hi.", False, None), Turn(2, "caller", "Bonds.", False, None)]
    messages = conversation_so_far(
        earlier_call=earlier, this_call=[Turn(1, "agent", "Good time?", False, None)]
    )
    assert [m["role"] for m in messages] == ["assistant", "user", "developer", "assistant"]
    assert messages[2]["content"] == talker.CALLBACK_NOTE
    assert conversation_so_far(earlier_call=[], this_call=[]) == []
