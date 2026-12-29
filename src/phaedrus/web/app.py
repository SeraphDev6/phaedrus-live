"""HTTP and WebSocket endpoints (SPEC section 8)."""

from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from uuid import UUID

import asyncpg
from fastapi import Depends, FastAPI, HTTPException, Request, Response, WebSocket
from fastapi.responses import HTMLResponse
from loguru import logger
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from phaedrus.calls import CallRunner, CallSession
from phaedrus.config import Settings, get_settings
from phaedrus.db.crypto import PhoneVault
from phaedrus.db.repo import Repo
from phaedrus.telephony import Dialer, TwilioDialer
from phaedrus.web import pages, twiml

_START_TIMEOUT_SECS = 10.0
# Twilio's CallStatus values for a call that has ended.
_CALL_IS_OVER = ("completed", "busy", "failed", "no-answer", "canceled")
# Longer than any call can last, so a call this old has no machine holding it.
_ABANDONED_AFTER_SECS_PAST_LIMIT = 5 * 60


async def _default_runner(session: CallSession, settings: Settings, repo: Repo) -> None:
    # Imported here so the web layer starts, and is testable, without loading the
    # speech models.
    from phaedrus.voice.pipeline import run_call

    await run_call(session, settings, repo)


def create_app(
    settings: Settings | None = None,
    call_runner: CallRunner | None = None,
    dialer: Dialer | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    runner = call_runner or _default_runner
    dialer = dialer or TwilioDialer(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        pool = await asyncpg.create_pool(settings.database_url, min_size=1, max_size=10)
        app.state.repo = Repo(
            pool, PhoneVault(settings.phone_encryption_key, settings.phone_hash_key)
        )
        # A crash or a kill leaves its calls open for good. Close the ones too old
        # for any machine to still be on.
        abandoned = await app.state.repo.close_abandoned_calls(
            settings.max_call_minutes * 60 + _ABANDONED_AFTER_SECS_PAST_LIMIT
        )
        if abandoned:
            logger.warning("closed {} call(s) left open by an earlier crash", abandoned)
        yield
        await pool.close()

    app = FastAPI(title="Phaedrus", lifespan=lifespan, docs_url=None, redoc_url=None)
    app.state.settings = settings
    # Twilio call ids with a live audio stream on this machine.
    app.state.active = set()
    # Set when a deploy has asked us to stop: finish live calls, take no new ones.
    app.state.draining = False

    validator = RequestValidator(settings.twilio_auth_token)

    async def twilio_form(request: Request) -> dict[str, str]:
        """The posted form, once we've checked Twilio really sent it."""
        form = {k: str(v) for k, v in (await request.form()).items()}
        # Twilio signs the public URL, which is not the one we see behind the proxy.
        url = settings.public_base_url + request.url.path
        if request.url.query:
            url += "?" + request.url.query
        signature = request.headers.get("X-Twilio-Signature", "")
        if not settings.twilio_auth_token or not validator.validate(url, form, signature):
            raise HTTPException(status_code=403, detail="bad signature")
        return form

    def xml(body: str) -> Response:
        return Response(content=body, media_type="text/xml")

    def full(app: FastAPI) -> bool:
        return app.state.draining or len(app.state.active) >= settings.max_concurrent_calls

    async def stream_twiml(repo: Repo, call_id: UUID, *, resumed: bool) -> Response:
        token = await repo.issue_stream_token(call_id, settings.stream_token_ttl_secs)
        parameters = {"call_id": str(call_id), "token": token}
        if resumed:
            parameters["resumed"] = "1"
        return xml(
            twiml.connect_stream(
                stream_url=settings.stream_url,
                resume_url=settings.public_base_url + "/voice/resume",
                parameters=parameters,
            )
        )

    # The public pages never change while the server runs, so build them once.
    public_pages = {
        "/": pages.home(settings),
        "/privacy": pages.privacy(settings),
        "/terms": pages.terms(settings),
    }

    @app.get("/", response_class=HTMLResponse)
    @app.get("/privacy", response_class=HTMLResponse)
    @app.get("/terms", response_class=HTMLResponse)
    async def public_page(request: Request):
        return HTMLResponse(public_pages[request.url.path])

    @app.get("/healthz")
    async def healthz(request: Request):
        if request.app.state.draining:
            raise HTTPException(status_code=503, detail="draining")
        await request.app.state.repo.ping()
        return {"ok": True, "active_calls": len(request.app.state.active)}

    @app.post("/voice/inbound")
    async def voice_inbound(request: Request, form: dict[str, str] = Depends(twilio_form)):
        repo: Repo = request.app.state.repo
        call_sid, caller_phone = form["CallSid"], form.get("From", "")
        caller_id = await repo.upsert_caller(caller_phone)

        turned_away = None
        if full(request.app):
            turned_away = twiml.BUSY
        elif await repo.spent_today_usd() >= settings.daily_spend_cap_usd:
            # The owner's alert. Critical, so it stands out in the logs.
            logger.critical(
                "daily spend cap of ${} reached; turning callers away", settings.daily_spend_cap_usd
            )
            turned_away = twiml.SPEND_CAP
        elif await repo.calls_in_last_day(caller_id) >= settings.max_calls_per_number_per_day:
            turned_away = twiml.DAILY_LIMIT
        if turned_away:
            await repo.create_call(
                twilio_sid=call_sid,
                caller_id=caller_id,
                kind="onboarding",
                direction="inbound",
                status="turned_away",
            )
            return xml(twiml.say_and_hang_up(turned_away))

        # Someone we know, with a topic under way: the call offers to pick it up.
        topic = await repo.resumable_topic(caller_id) if settings.callbacks_enabled else None
        call_id = await repo.create_call(
            twilio_sid=call_sid,
            caller_id=caller_id,
            kind="lesson" if topic else "onboarding",
            direction="inbound",
            topic_id=topic.id if topic else None,
        )
        return await stream_twiml(repo, call_id, resumed=False)

    @app.post("/voice/outbound")
    async def voice_outbound(
        request: Request, call_id: UUID, form: dict[str, str] = Depends(twilio_form)
    ):
        """A call we placed has been answered."""
        repo: Repo = request.app.state.repo
        call = await repo.get_call(call_id)
        if call is None or call.direction != "outbound":
            raise HTTPException(status_code=404)
        # Usually stored already by the worker. This webhook can win the race.
        await repo.set_twilio_sid(call.id, form["CallSid"])
        if full(request.app):
            await repo.close_call(form["CallSid"], "failed")
            return xml(twiml.say_and_hang_up(twiml.CALLBACK_BUSY))
        return await stream_twiml(repo, call.id, resumed=False)

    @app.post("/voice/amd")
    async def voice_amd(request: Request, form: dict[str, str] = Depends(twilio_form)):
        """Twilio's verdict on who answered. Voicemail: hang up, leave no message."""
        answered_by = form.get("AnsweredBy", "")
        if answered_by.startswith("machine") or answered_by == "fax":
            call_sid = form["CallSid"]
            await request.app.state.repo.close_call(call_sid, "missed", answered_by=answered_by)
            try:
                await dialer.hang_up(call_sid)
            except Exception:
                logger.exception("could not hang up on voicemail for {}", call_sid)
        return Response(status_code=204)

    @app.post("/voice/resume")
    async def voice_resume(request: Request, form: dict[str, str] = Depends(twilio_form)):
        """Our audio stream died but the caller is still on the line. Reconnect once."""
        repo: Repo = request.app.state.repo
        call_sid = form["CallSid"]
        if form.get("CallStatus") in _CALL_IS_OVER:
            # They hung up. That ends the stream too, so Twilio asks what comes next
            # for a call that no longer exists. Nothing to reconnect, nothing failed.
            logger.info("call {} ended by the caller hanging up", call_sid)
            await repo.close_call(call_sid, "completed")
            return xml(twiml.NOTHING)
        resumed = await repo.begin_resume(call_sid)
        if resumed is None or resumed[1] > 1 or full(request.app):
            await repo.close_call(call_sid, "failed")
            return xml(twiml.say_and_hang_up(twiml.DROPPED))
        return await stream_twiml(repo, resumed[0], resumed=True)

    @app.post("/voice/status")
    async def voice_status(request: Request, form: dict[str, str] = Depends(twilio_form)):
        repo: Repo = request.app.state.repo
        status = form.get("CallStatus", "")
        if status == "completed":
            await repo.close_call(form["CallSid"], "completed")
        elif status in ("busy", "failed", "no-answer", "canceled"):
            # No retry. The next scheduled call happens as normal.
            await repo.close_unanswered(form["CallSid"])
        return Response(status_code=204)

    @app.websocket("/voice/stream")
    async def voice_stream(ws: WebSocket):
        await ws.accept()
        repo: Repo = ws.app.state.repo
        active: set[str] = ws.app.state.active

        # Nothing is built and nothing is spent until the ticket checks out.
        start = await _read_start(ws)
        session = await _admit(repo, ws, start) if start else None
        if session is None:
            await ws.close(code=1008)
            return
        if session.call_sid in active or len(active) >= settings.max_concurrent_calls:
            await ws.close(code=1013)
            return

        active.add(session.call_sid)
        try:
            await repo.mark_in_progress(session.call_id)
            await runner(session, settings, repo)
            await repo.close_call(session.call_sid, "completed")
        except Exception:
            # Leave the call open: Twilio will hit /voice/resume if the caller is still there.
            logger.exception("call {} failed", session.call_sid)
        finally:
            active.discard(session.call_sid)
            await _close_quietly(ws)

    return app


async def _close_quietly(ws: WebSocket) -> None:
    """Close the stream if the pipeline or Twilio hasn't already."""
    try:
        await ws.close()
    except (RuntimeError, WebSocketDisconnect):
        pass


async def _read_start(ws: WebSocket) -> dict | None:
    """Read Twilio's opening messages and return the body of the "start" one."""
    try:
        async with asyncio.timeout(_START_TIMEOUT_SECS):
            while True:
                message = json.loads(await ws.receive_text())
                if message.get("event") == "start":
                    return message.get("start") or {}
                if message.get("event") != "connected":
                    return None
    except (TimeoutError, WebSocketDisconnect, ValueError, KeyError):
        return None


async def _admit(repo: Repo, ws: WebSocket, start: dict) -> CallSession | None:
    """Check the single-use ticket against the call Twilio says this stream belongs to."""
    custom = start.get("customParameters") or {}
    stream_sid, call_sid = start.get("streamSid"), start.get("callSid")
    token = custom.get("token")
    try:
        call_id = UUID(custom.get("call_id", ""))
    except ValueError:
        return None
    if not (stream_sid and call_sid and token):
        return None
    if not await repo.redeem_stream_token(call_id=call_id, twilio_sid=call_sid, token=token):
        return None
    call = await repo.get_call(call_id)
    if call is None:
        return None
    return CallSession(
        websocket=ws,
        stream_sid=stream_sid,
        call_sid=call_sid,
        call_id=call_id,
        caller_id=call.caller_id,
        direction=call.direction,
        kind=call.kind,
        follows_call_id=call.follows_call_id,
        topic_id=call.topic_id,
        resume_idea_id=call.resume_idea_id,
        redial=(call.dial_key or "").startswith("redial:"),
        resumed=custom.get("resumed") == "1",
    )
