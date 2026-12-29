"""What a call cost, from what it used. No vendor code.

The rates are estimates set in config. Check them against real invoices: the
spend cap is only as good as they are.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class Usage:
    call_seconds: float = 0.0
    outbound: bool = False
    stt_seconds: float = 0.0
    tts_characters: int = 0
    talker_input_tokens: int = 0
    talker_output_tokens: int = 0
    assessor_input_tokens: int = 0
    assessor_output_tokens: int = 0
    # Counted inside assessor_input_tokens, and billed differently from the rest of it.
    assessor_cache_read_tokens: int = 0
    assessor_cache_write_tokens: int = 0


@dataclass(frozen=True)
class Rates:
    """US dollars."""

    twilio_inbound_per_minute: float
    twilio_outbound_per_minute: float
    stt_per_hour: float
    tts_per_million_characters: float
    talker_input_per_million_tokens: float
    talker_output_per_million_tokens: float
    assessor_input_per_million_tokens: float
    assessor_output_per_million_tokens: float


@dataclass(frozen=True)
class Cost:
    """US cents."""

    twilio: float
    speech: float
    model: float

    @property
    def total(self) -> float:
        return self.twilio + self.speech + self.model


def cost_of(usage: Usage, rates: Rates) -> Cost:
    # Twilio bills by the started minute.
    minutes = -(-usage.call_seconds // 60)
    per_minute = (
        rates.twilio_outbound_per_minute if usage.outbound else rates.twilio_inbound_per_minute
    )
    twilio = minutes * per_minute
    speech = (
        usage.stt_seconds / 3600 * rates.stt_per_hour
        + usage.tts_characters / 1e6 * rates.tts_per_million_characters
    )
    # A cached read costs a tenth of fresh input. Writing the cache costs a quarter more.
    read, write = usage.assessor_cache_read_tokens, usage.assessor_cache_write_tokens
    assessor_input = max(usage.assessor_input_tokens - read - write, 0) + 0.1 * read + 1.25 * write
    model = (
        usage.talker_input_tokens * rates.talker_input_per_million_tokens
        + usage.talker_output_tokens * rates.talker_output_per_million_tokens
        + assessor_input * rates.assessor_input_per_million_tokens
        + usage.assessor_output_tokens * rates.assessor_output_per_million_tokens
    ) / 1e6
    return Cost(twilio=twilio * 100, speech=speech * 100, model=model * 100)
