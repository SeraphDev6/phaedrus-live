"""Reads what kind of turn the caller just took, with a small fast model.

The turn state machine decides what happens for each kind and owns all the timing.
This only does the reading, which phrase lists were bad at: speech-to-text garbles
words, and people say "I don't follow" a hundred ways. If the model is slow or
fails, the answer is None and the machine falls back to its phrase lists.
"""

from __future__ import annotations

import asyncio

import httpx
from loguru import logger

from phaedrus.config import Settings
from phaedrus.core.turn_state import TurnKind

_URL = "https://api.groq.com/openai/v1/chat/completions"

_INSTRUCTIONS = """\
You label one turn of a phone call between a caller and a voice tutor. The caller's \
words come through speech-to-text and may be garbled. You are given the tutor's last \
line and the caller's turn. Reply with exactly one word from this list and nothing else.

answer: the caller is engaging with the topic or the tutor's question. They explain, \
guess, agree, disagree, correct a detail, ask about the topic, choose something, or ask \
for something to happen (a callback, a different example). Use this when unsure.
stuck: they say they don't know the answer, can't think of one, or have no idea, \
without also having a go at it.
confused: they don't follow what the tutor just said or asked, or say the tutor \
misheard them or isn't listening. "What do you mean?", "What are you talking about?", \
"That's not what I said", "Could you repeat that?", "Did you hear anything I said?", \
"Hello?" after a silence. Also anger or insults aimed at the tutor itself ("you dumb \
computer"): the conversation has gone wrong and needs resetting.
hold: they need a moment for something outside the conversation. "Hang on", "one \
sec", "I'm merging". "Wait" used to object or correct the tutor ("Wait, I didn't say \
that", "wait, no") is confused, not hold.
goodbye: they are ending the call. "Bye", "I've got to go", "I'm hanging up now".
unfinished: the turn breaks off mid-sentence, so they have more to say. It ends on a \
word that needs something after it: "because", "and the", "but", "I think a lot of it \
is around", "he is, uh". A broken-off or garbled fragment is unfinished, not confused.
aside: they are plainly talking to someone else in the car or the room, not to the \
tutor, about something unrelated to the call. "No, the blue one, it's in the back seat."

A complete sentence is never unfinished, even if short. A question to the tutor about \
the topic is answer, not confused. Swearing inside an answer or a request does not \
make it confused. A turn that makes a real attempt at the question is answer even if \
its sentences are broken up. "I don't know what you mean" is confused, not stuck."""

_client: httpx.AsyncClient | None = None


def _http() -> httpx.AsyncClient:
    # One client for the process, so calls reuse a warm connection.
    global _client
    if _client is None:
        _client = httpx.AsyncClient(timeout=5.0)
    return _client


def parse(reply: str) -> TurnKind | None:
    """The label in a model's reply, however it was dressed up."""
    cleaned = reply.strip().strip(".\"'`*").lower()
    first = cleaned.split()[0].strip(".,:;\"'") if cleaned else ""
    return next((kind for kind in TurnKind if kind.value == first), None)


async def classify(
    settings: Settings, *, agent_said: str, caller_said: str, on_hold: bool = False
) -> TurnKind | None:
    """The kind of turn, or None if the model was too slow, failed or made no sense."""
    turn = f"Tutor: {agent_said or '(nothing yet)'}\nCaller: {caller_said}"
    if on_hold:
        turn = "The caller had asked the tutor to wait, and the tutor is waiting.\n" + turn
    request = {
        "model": settings.classifier_model,
        "reasoning_effort": "low",
        "max_completion_tokens": 200,
        "temperature": 0,
        "messages": [
            {"role": "system", "content": _INSTRUCTIONS},
            {"role": "user", "content": turn},
        ],
    }
    try:
        async with asyncio.timeout(settings.classifier_timeout_secs):
            response = await _http().post(
                _URL, headers={"Authorization": f"Bearer {settings.groq_api_key}"}, json=request
            )
        response.raise_for_status()
        kind = parse(response.json()["choices"][0]["message"]["content"] or "")
    except TimeoutError:
        logger.info("turn classifier timed out; using phrase matching")
        return None
    except Exception as error:
        logger.warning("turn classifier failed: {!r}", error)
        return None
    if kind is None:
        logger.info("turn classifier gave no usable label; using phrase matching")
    return kind
