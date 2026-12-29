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

    # --- who runs this copy (shown on the public pages) ---
    # Where the landing page lives. GitHub Pages serves it, so this is not the
    # address Twilio reaches the app at (that is public_base_url, below).
    site_url: str = "https://phaedrus.live"
    operator_name: str = "SeraphDev LLC"
    contact_email: str = "wesley@seraphdev.com"
    # AGPL: callers must be offered the source of what they are talking to.
    source_url: str = "https://github.com/SeraphDev6/phaedrus-live"

    # --- where we live ---
    # The public https origin Twilio reaches us at, with no trailing slash.
    # Signatures are checked against it and the stream URL is built from it.
    public_base_url: str = "https://phaedrus.live"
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
    # How the conversation is run. "chained": speech-to-text, a text model, then a
    # voice. "gemini_live": one speech-to-speech model hears and speaks, an experiment
    # described in docs/plans/speech-to-speech.md. Needs GOOGLE_API_KEY.
    voice_mode: str = "chained"
    google_api_key: str = ""
    # Empty uses the model Pipecat's adapter defaults to.
    gemini_live_model: str = ""
    gemini_live_voice: str = "Charon"
    # Who turns the caller's speech into text: "azure" or "deepgram". Deepgram is
    # Flux, which also decides when the caller's turn has ended, from the words,
    # in place of the local Smart Turn model.
    stt_vendor: str = "azure"
    deepgram_api_key: str = ""
    deepgram_stt_model: str = "flux-general-en"
    # How sure Flux must be that the caller has finished before it ends their turn.
    # Its default is 0.7. Higher waits longer and cuts in less.
    deepgram_eot_threshold: float = 0.85
    anthropic_api_key: str = ""
    # A Fernet key. See .env.example for how to make one.
    phone_encryption_key: str = ""
    # Any long random string. Changing it orphans every stored caller.
    phone_hash_key: str = ""

    # --- models and voices ---
    # Who holds the conversation on a live call: "groq" or "anthropic". Groq's first
    # text arrives about 350 ms sooner. The bake-off in SPEC section 12 isn't finished,
    # so both stay until one passes it.
    talker_vendor: str = "groq"
    talker_model: str = "claude-haiku-5-5"
    # A small model reads what kind of turn the caller took (answer, stuck, confused,
    # hold, goodbye, unfinished) in place of phrase lists. Needs GROQ_API_KEY. If it
    # is slower than the timeout, the phrase lists are used for that turn.
    turn_classifier: bool = True
    classifier_model: str = "openai/gpt-oss-120b"
    classifier_timeout_secs: float = 0.7
    # Haiku 5.5 thinks before each reply unless told not to. Measured with our prompt:
    # first word in about 1.9 s with thinking at low effort, 0.55 s with it off.
    talker_thinking: bool = False
    talker_max_tokens: int = 200
    assessor_model: str = "claude-sonnet-5-6"
    # Plans the lesson: searches, reads, decides whether it knows enough, and writes
    # the map, in one loop. Opus, because a thin or wrong map wastes the whole call.
    map_builder_model: str = "claude-opus-5-6"
    groq_api_key: str = ""
    groq_talker_model: str = "openai/gpt-oss-120b"
    # Plays the simulated callers in the harness. Never used on a call.
    harness_caller_model: str = "claude-sonnet-5-6"
    tts_voice: str = "en-US-AndrewNeural"
    # Who speaks: "azure" or "deepgram" (Aura). Aura reports no word timing, so when
    # the caller interrupts, the stored agent turn is exact to the sentence, not the word.
    tts_vendor: str = "azure"
    deepgram_tts_voice: str = "aura-2-helena-en"
    # Synthesize at 16 kHz and convert to phone audio on the way out. At 8 kHz
    # Pipecat 1.19 falls back to an approximation for where each later sentence's
    # words land in time, which can mark a word as heard just before it is.
    tts_sample_rate: int = 16000

    # --- voice pipeline (SPEC section 6: first guesses, tune in a car) ---
    vad_stop_secs: float = 0.2
    user_turn_stop_timeout: float = 5.0
    # When Smart Turn thinks the caller isn't finished, this much silence ends the
    # turn anyway. Pipecat's default is 3, which made most replies take 4 seconds.
    smart_turn_stop_secs: float = 1.5
    stt_segmentation_silence_ms: int = 300
    # Grade once the caller has been quiet this long, so a thought that arrives as
    # several turns is graded once, whole.
    grade_settle_secs: float = 1.5
    # 0 keeps Pipecat's default start strategies. Above 0, the caller has to say
    # this many words to interrupt the agent, so road noise and "mm-hm" don't.
    interrupt_min_words: int = 0

    # --- turn timing ---
    # How long after a question before a quiet caller is offered an easier one.
    # 8 was short: people think for longer than that on a hard question.
    listen_secs: float = 12.0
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
    # The first callback comes five minutes after it is asked for. Leave a margin.
    starter_map_budget_secs: float = 210.0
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
    # From memory, not checked against Deepgram's price list.
    rate_deepgram_stt_per_hour: float = 0.46
    rate_tts_per_million_characters: float = 15.0
    # From memory, not checked against Deepgram's price list.
    rate_deepgram_tts_per_million_characters: float = 30.0
    # Claude Haiku 5.5 and Sonnet 5.6, from Anthropic's price table as of 2026-12-10.
    # The earlier figures here were an older Haiku's and overstated the Talker tenfold.
    rate_talker_input_per_million_tokens: float = 0.10
    rate_talker_output_per_million_tokens: float = 0.50
    rate_groq_talker_input_per_million_tokens: float = 0.15
    rate_groq_talker_output_per_million_tokens: float = 0.75
    rate_assessor_input_per_million_tokens: float = 2.0
    rate_assessor_output_per_million_tokens: float = 10.0
    # How long a deploy waits for live calls to finish before restarting anyway.
    drain_timeout_secs: float = Field(default=16 * 60)

    @property
    def rates(self) -> Rates:
        groq = self.talker_vendor == "groq"
        return Rates(
            twilio_inbound_per_minute=self.rate_twilio_inbound_per_minute,
            twilio_outbound_per_minute=self.rate_twilio_outbound_per_minute,
            stt_per_hour=(
                self.rate_deepgram_stt_per_hour
                if self.stt_vendor == "deepgram"
                else self.rate_stt_per_hour
            ),
            tts_per_million_characters=(
                self.rate_deepgram_tts_per_million_characters
                if self.tts_vendor == "deepgram"
                else self.rate_tts_per_million_characters
            ),
            talker_input_per_million_tokens=(
                self.rate_groq_talker_input_per_million_tokens
                if groq
                else self.rate_talker_input_per_million_tokens
            ),
            talker_output_per_million_tokens=(
                self.rate_groq_talker_output_per_million_tokens
                if groq
                else self.rate_talker_output_per_million_tokens
            ),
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
