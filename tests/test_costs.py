import asyncio

import asyncpg
import pytest
from pipecat.frames.frames import MetricsFrame
from pipecat.metrics.metrics import (
    LLMTokenUsage,
    LLMUsageMetricsData,
    STTUsage,
    STTUsageMetricsData,
    TTSUsageMetricsData,
)

from phaedrus.config import Settings
from phaedrus.core.costs import Usage, cost_of
from phaedrus.voice.usage import UsageMeter
from tests.test_web import call_status, inbound


def test_a_call_is_costed_from_what_it_used():
    rates = Settings(_env_file=None).rates
    usage = Usage(
        call_seconds=61,  # Billed as two minutes.
        stt_seconds=3600,
        tts_characters=1_000_000,
        talker_input_tokens=1_000_000,
        talker_output_tokens=1_000_000,
        assessor_input_tokens=1_000_000,
    )
    cost = cost_of(usage, rates)
    assert cost.twilio == pytest.approx(2 * rates.twilio_inbound_per_minute * 100)
    assert cost.speech == pytest.approx(
        (rates.stt_per_hour + rates.tts_per_million_characters) * 100
    )
    assert cost.model == pytest.approx(
        (
            rates.talker_input_per_million_tokens
            + rates.talker_output_per_million_tokens
            + rates.assessor_input_per_million_tokens
        )
        * 100
    )
    assert cost.total == cost.twilio + cost.speech + cost.model

    usage.outbound = True
    assert cost_of(usage, rates).twilio == pytest.approx(2 * rates.twilio_outbound_per_minute * 100)


class _Pushed:
    def __init__(self, frame):
        self.frame = frame


async def test_usage_is_added_up_once_per_metrics_frame():
    usage = Usage()
    meter = UsageMeter(usage)
    tokens = LLMTokenUsage(prompt_tokens=900, completion_tokens=40, total_tokens=940)
    frame = MetricsFrame(
        data=[
            LLMUsageMetricsData(processor="llm", value=tokens),
            TTSUsageMetricsData(processor="tts", value=120),
            STTUsageMetricsData(processor="stt", value=STTUsage(audio_seconds=4.5)),
        ]
    )
    for _ in range(3):  # The same frame, seen at three hops.
        await meter.on_push_frame(_Pushed(frame))
    assert (usage.talker_input_tokens, usage.talker_output_tokens) == (900, 40)
    assert usage.tts_characters == 120 and usage.stt_seconds == 4.5


def test_callers_are_turned_away_once_the_daily_cap_is_spent(client):
    assert "<Stream" in inbound(client, sid="CA1").text

    async def spend():
        conn = await asyncpg.connect(client.settings.database_url)
        try:
            await conn.execute("update calls set cost_model_cents = 2600")
        finally:
            await conn.close()

    asyncio.run(spend())
    body = inbound(client, sid="CA2", phone="+15555550111").text
    assert "<Stream" not in body and "for today" in body
    assert call_status(client.settings, "CA2") == "turned_away"
