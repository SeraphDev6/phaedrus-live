"""Settings, read from the environment (and a local .env file when present).

Vendor and model names live here and nowhere else.
"""

from __future__ import annotations

from functools import lru_cache

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

from phaedrus.core.costs import Rates


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # --- product ---
    agent_name: str = "Phaedrus"
    # How to spell the name for the voice if it doesn't say "FEE-drus" on its own.
    # Only the synthesizer sees this. Transcripts keep the real spelling.
    agent_name_spoken: str = ""
    callbacks_enabled: bool = False
    payments_enabled: bool = False
    sms_enabled: bool = False

    # --- where we live ---
    # The public https origin Twilio reaches us at, with no trailing slash.
    # Signatures are checked against it and the stream URL is built from it.
    public_base_url: str = "https://phaedrus.live"
    # Linked from the landing page. The AGPL requires offering the source to users.
    source_url: str = "https://github.com/SeraphDev6/phaedrus-live"
    host: str = "0.0.0.0"
    port: int = 8080
    database_url: str = "postgresql://phaedrus:phaedrus@localhost:5432/phaedrus"

    # --- secrets ---
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    # The number judges dial, in +1XXXXXXXXXX form. Callbacks come from it.
    twilio_phone_number: str = ""
    azure_speech_key: str = ""
    azure_speech_region: str = "eastus"
    anthropic_api_key: str = ""
    # A Fernet key. See .env.example for how to make one.
    phone_encryption_key: str = ""
    # Any long random string. Changing it orphans every stored caller.
    phone_hash_key: str = ""

    # --- models and voices ---
    talker_model: str = "claude-haiku-5-5"
    talker_max_tokens: int = 200
    assessor_model: str = "claude-sonnet-5-6"
    # The other Talker candidate in the bake-off (SPEC section 12).
    groq_api_key: str = ""
    groq_talker_model: str = "openai/gpt-oss-120b"
    # Plays the simulated callers in the harness. Never used on a call.
    harness_caller_model: str = "claude-sonnet-5-6"
    tts_voice: str = "en-US-AndrewNeural"
    # Synthesize at 16 kHz and convert to phone audio on the way out. At 8 kHz
    # Pipecat 1.19 falls back to an approximation for where each later sentence's
    # words land in time, which can mark a word as heard just before it is.
    tts_sample_rate: int = 16000

    # --- voice pipeline (SPEC section 6: first guesses, tune in a car) ---
    vad_stop_secs: float = 0.2
    user_turn_stop_timeout: float = 5.0
    stt_segmentation_silence_ms: int = 300
    # 0 keeps Pipecat's default start strategies. Above 0, the caller has to say
    # this many words to interrupt the agent, so road noise and "mm-hm" don't.
    interrupt_min_words: int = 0

    # --- turn timing ---
    listen_secs: float = 8.0
    think_secs: float = 12.0
    hold_check_in_secs: float = 60.0
    hold_limit_secs: float = 120.0

    # --- callbacks ---
    # The longest wait a caller can ask for. Short enough that "you asked a few
    # minutes ago" still holds, so the 7am to 9pm rule doesn't apply.
    callback_max_minutes: int = 30
    ring_timeout_secs: int = 25
    worker_poll_secs: float = 1.0
    # If a lesson call drops, call back once after this long and resume.
    redial_delay_secs: float = 60.0

    # --- lessons ---
    # The callback is minutes away, so the first map gets a short budget.
    starter_map_budget_secs: float = 90.0
    full_map_budget_secs: float = 240.0
    # Until callers choose a length. Landing starts at 80% of it.
    lesson_minutes: float = 10.0

    # --- limits (SPEC sections 4 and 9) ---
    max_concurrent_calls: int = 5
    max_call_minutes: float = 15.0
    max_calls_per_number_per_day: int = 8
    stream_token_ttl_secs: int = 60
    # When today's calls (UTC) have cost this much, new callers hear a short
    # apology and no callbacks are placed.
    daily_spend_cap_usd: float = 25.0

    # --- rates, in US dollars. ESTIMATES: check them against your invoices. ---
    rate_twilio_inbound_per_minute: float = 0.0125
    rate_twilio_outbound_per_minute: float = 0.018
    rate_stt_per_hour: float = 1.0
    rate_tts_per_million_characters: float = 15.0
    rate_talker_input_per_million_tokens: float = 1.0
    rate_talker_output_per_million_tokens: float = 5.0
    rate_assessor_input_per_million_tokens: float = 3.0
    rate_assessor_output_per_million_tokens: float = 15.0
    # How long a deploy waits for live calls to finish before restarting anyway.
    drain_timeout_secs: float = Field(default=16 * 60)

    @property
    def rates(self) -> Rates:
        return Rates(
            twilio_inbound_per_minute=self.rate_twilio_inbound_per_minute,
            twilio_outbound_per_minute=self.rate_twilio_outbound_per_minute,
            stt_per_hour=self.rate_stt_per_hour,
            tts_per_million_characters=self.rate_tts_per_million_characters,
            talker_input_per_million_tokens=self.rate_talker_input_per_million_tokens,
            talker_output_per_million_tokens=self.rate_talker_output_per_million_tokens,
            assessor_input_per_million_tokens=self.rate_assessor_input_per_million_tokens,
            assessor_output_per_million_tokens=self.rate_assessor_output_per_million_tokens,
        )

    @property
    def stream_url(self) -> str:
        return (
            self.public_base_url.replace("https://", "wss://", 1).replace("http://", "ws://", 1)
            + "/voice/stream"
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
