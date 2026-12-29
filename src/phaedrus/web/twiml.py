"""The TwiML we answer Twilio with."""

from __future__ import annotations

from xml.sax.saxutils import escape, quoteattr

_HEAD = '<?xml version="1.0" encoding="UTF-8"?>'


def connect_stream(*, stream_url: str, resume_url: str, parameters: dict[str, str]) -> str:
    """Hand the call's audio to our WebSocket.

    Twilio only reaches the <Redirect> if the stream ends while the call is still
    up, which means our side died. Values go in <Parameter> elements because query
    strings on the stream URL are not passed through.
    """
    params = "".join(
        f"<Parameter name={quoteattr(k)} value={quoteattr(v)}/>" for k, v in parameters.items()
    )
    return (
        f"{_HEAD}<Response><Connect><Stream url={quoteattr(stream_url)}>{params}</Stream></Connect>"
        f'<Redirect method="POST">{escape(resume_url)}</Redirect></Response>'
    )


def say_and_hang_up(text: str) -> str:
    return f"{_HEAD}<Response><Say>{escape(text)}</Say><Hangup/></Response>"


# Nothing left to do: the call is already over.
NOTHING = f"{_HEAD}<Response/>"

BUSY = "Thanks for calling. Every line is taken right now. Please try again in a few minutes."
DAILY_LIMIT = (
    "Thanks for calling. That's the limit of calls from this number for today. "
    "Please call again tomorrow."
)
SPEND_CAP = (
    "Thanks for calling. I've taken all the calls I can for today. Please try again tomorrow."
)
CALLBACK_BUSY = "Sorry, I can't talk right now after all. Call me back whenever you like."
DROPPED = "Sorry, I've lost the connection on my end. Please call back in a few minutes."
