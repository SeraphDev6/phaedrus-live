"""The real pipeline, built with every real service class but never connected."""

import asyncio

from phaedrus.config import Settings
from phaedrus.db.repo import Turn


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


async def test_the_pipeline_builds_against_this_pipecat_version():
    from phaedrus.calls import CallSession
    from phaedrus.voice.pipeline import build_transport, build_worker

    for settings in (_settings(), _settings(interrupt_min_words=3, agent_name_spoken="Feedrus")):
        session = CallSession(
            websocket=_Websocket(), stream_sid="MZ1", call_sid="CA1", call_id=None
        )
        transport = build_transport(session, settings)
        worker, gate = build_worker(
            transport,
            settings,
            _Recorder(),
            earlier_turns=[
                Turn(1, "agent", "Hi.", False, None),
                Turn(2, "caller", "Hey.", False, 1),
            ],
        )
        assert worker is not None and gate is not None
        await asyncio.sleep(0)
