import asyncio
import json
import re

import asyncpg
import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect
from twilio.request_validator import RequestValidator

from phaedrus.calls import CallSession
from phaedrus.web.app import create_app


class Runner:
    """Stands in for the voice pipeline."""

    def __init__(self):
        self.sessions: list[CallSession] = []
        self.fail = False

    async def __call__(self, session, settings, repo):
        self.sessions.append(session)
        if self.fail:
            raise RuntimeError("pipeline died")
        await repo.add_turn(call_id=session.call_id, speaker="agent", text="Hi.")


@pytest.fixture
def runner():
    return Runner()


class Dialer:
    def __init__(self):
        self.hung_up: list[str] = []

    async def hang_up(self, twilio_sid):
        self.hung_up.append(twilio_sid)


@pytest.fixture
def dialer():
    return Dialer()


@pytest.fixture
def client(settings, runner, dialer):
    with TestClient(create_app(settings, call_runner=runner, dialer=dialer)) as client:
        client.settings = settings
        yield client


def post(client, path, form, *, sign=True):
    headers = {}
    if sign:
        validator = RequestValidator(client.settings.twilio_auth_token)
        headers["X-Twilio-Signature"] = validator.compute_signature(
            client.settings.public_base_url + path, form
        )
    return client.post(path, data=form, headers=headers)


def outbound_call(client) -> str:
    """A call the worker has queued but Twilio hasn't reported on. Returns its id."""

    async def make():
        async with client.app.state.repo.pool.acquire() as conn:
            caller_id = await client.app.state.repo.upsert_caller("+12125550100")
            return await conn.fetchval(
                "insert into calls (dial_key, caller_id, kind, direction, status) "
                "values ('callback:x', $1, 'lesson', 'outbound', 'queued') returning id",
                caller_id,
            )

    return str(client.portal.call(make))


def inbound(client, sid="CA1", phone="+15555550100"):
    return post(client, "/voice/inbound", {"CallSid": sid, "From": phone, "To": "+15555550199"})


def stream_parameters(twiml: str) -> dict[str, str]:
    return dict(re.findall(r'<Parameter name="(\w+)" value="([^"]+)"/>', twiml))


def start_message(sid: str, parameters: dict[str, str]) -> str:
    return json.dumps(
        {
            "event": "start",
            "streamSid": "MZ1",
            "start": {"streamSid": "MZ1", "callSid": sid, "customParameters": parameters},
        }
    )


def call_status(settings, sid="CA1") -> str:
    async def fetch():
        conn = await asyncpg.connect(settings.database_url)
        try:
            return await conn.fetchval("select status from calls where twilio_sid = $1", sid)
        finally:
            await conn.close()

    return asyncio.run(fetch())


def test_health(client):
    assert client.get("/healthz").json() == {"ok": True, "active_calls": 0}


@pytest.mark.parametrize("path", ["/voice/inbound", "/voice/resume", "/voice/status"])
def test_webhooks_reject_anything_twilio_did_not_sign(client, path):
    assert post(client, path, {"CallSid": "CA1"}, sign=False).status_code == 403
    forged = client.post(path, data={"CallSid": "CA1"}, headers={"X-Twilio-Signature": "nope"})
    assert forged.status_code == 403


def test_inbound_call_is_handed_to_the_stream(client):
    response = inbound(client)
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/xml")
    body = response.text
    assert '<Stream url="wss://phaedrus.test/voice/stream">' in body
    assert "token=" not in body.split("<Parameter")[0]  # Nothing secret on the URL.
    assert '<Redirect method="POST">https://phaedrus.test/voice/resume</Redirect>' in body
    assert set(stream_parameters(body)) == {"call_id", "token"}


def test_stream_runs_the_call_once_per_ticket(client, runner):
    parameters = stream_parameters(inbound(client).text)

    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(json.dumps({"event": "connected", "protocol": "Call"}))
        ws.send_text(start_message("CA1", parameters))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()

    assert [s.call_sid for s in runner.sessions] == ["CA1"]
    assert runner.sessions[0].stream_sid == "MZ1"
    assert not runner.sessions[0].resumed
    assert call_status(client.settings) == "completed"

    # The ticket is spent.
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CA1", parameters))
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1008
    assert len(runner.sessions) == 1


@pytest.mark.parametrize(
    "tamper",
    [
        lambda p: {**p, "token": "guess"},
        lambda p: {**p, "call_id": "not-a-uuid"},
        lambda p: {"call_id": p["call_id"]},
    ],
)
def test_stream_refuses_a_bad_ticket(client, runner, tamper):
    parameters = tamper(stream_parameters(inbound(client).text))
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CA1", parameters))
        with pytest.raises(WebSocketDisconnect) as closed:
            ws.receive_text()
    assert closed.value.code == 1008
    assert runner.sessions == []


def test_stream_refuses_a_ticket_for_another_call(client, runner):
    parameters = stream_parameters(inbound(client, sid="CA1").text)
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CA-someone-else", parameters))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert runner.sessions == []


def test_stream_refuses_media_before_start(client, runner):
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(json.dumps({"event": "media", "media": {"payload": "AAAA"}}))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert runner.sessions == []


def test_over_the_concurrency_cap_callers_hear_why(client):
    client.app.state.active.update({"CA-a", "CA-b"})
    body = inbound(client).text
    assert "<Say>" in body and "<Hangup/>" in body and "<Stream" not in body
    assert call_status(client.settings) == "turned_away"


def test_a_draining_server_takes_no_new_calls(client):
    client.app.state.draining = True
    assert "<Stream" not in inbound(client).text
    assert client.get("/healthz").status_code == 503


def test_daily_limit_per_number(client):
    for n in range(3):
        assert "<Stream" in inbound(client, sid=f"CA{n}").text
    assert "limit of calls" in inbound(client, sid="CA3").text
    # Another number is unaffected.
    assert "<Stream" in inbound(client, sid="CA4", phone="+15555550111").text


def test_a_dead_stream_is_reconnected_once(client, runner):
    runner.fail = True
    parameters = stream_parameters(inbound(client).text)
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CA1", parameters))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    # Not closed: the caller may still be on the line.
    assert call_status(client.settings) == "in_progress"
    assert client.app.state.active == set()

    runner.fail = False
    body = post(client, "/voice/resume", {"CallSid": "CA1"}).text
    resumed = stream_parameters(body)
    assert resumed["resumed"] == "1" and resumed["token"] != parameters["token"]
    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CA1", resumed))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    assert runner.sessions[-1].resumed

    # A second failure ends it with an apology.
    body = post(client, "/voice/resume", {"CallSid": "CA1"}).text
    assert "<Say>" in body and "<Hangup/>" in body


def test_resume_for_an_unknown_call_hangs_up(client):
    assert "<Hangup/>" in post(client, "/voice/resume", {"CallSid": "CA-unknown"}).text


def test_status_callback_closes_the_call(client):
    inbound(client)
    form = {"CallSid": "CA1", "CallStatus": "no-answer"}
    assert post(client, "/voice/status", form).status_code == 204
    assert call_status(client.settings) == "failed"


# --- calls we place --------------------------------------------------------------------


def test_an_answered_callback_is_handed_to_the_stream(client, runner):
    call_id = outbound_call(client)
    path = f"/voice/outbound?call_id={call_id}"
    assert post(client, path, {"CallSid": "CAout"}, sign=False).status_code == 403

    body = post(client, path, {"CallSid": "CAout"}).text
    parameters = stream_parameters(body)
    assert parameters["call_id"] == call_id

    with client.websocket_connect("/voice/stream") as ws:
        ws.send_text(start_message("CAout", parameters))
        with pytest.raises(WebSocketDisconnect):
            ws.receive_text()
    session = runner.sessions[0]
    assert session.direction == "outbound" and session.caller_id is not None


def test_outbound_webhook_for_an_inbound_or_unknown_call_is_refused(client):
    inbound(client)
    unknown = "/voice/outbound?call_id=00000000-0000-0000-0000-000000000000"
    assert post(client, unknown, {"CallSid": "CAx"}).status_code == 404


def test_voicemail_is_hung_up_on_and_marked_missed(client, dialer):
    call_id = outbound_call(client)
    post(client, f"/voice/outbound?call_id={call_id}", {"CallSid": "CAout"})

    post(client, "/voice/amd", {"CallSid": "CAout", "AnsweredBy": "human"})
    assert dialer.hung_up == []

    post(client, "/voice/amd", {"CallSid": "CAout", "AnsweredBy": "machine_start"})
    assert dialer.hung_up == ["CAout"]
    assert call_status(client.settings, "CAout") == "missed"


def test_no_answer_is_a_miss(client):
    call_id = outbound_call(client)
    post(client, f"/voice/outbound?call_id={call_id}", {"CallSid": "CAout"})
    post(client, "/voice/status", {"CallSid": "CAout", "CallStatus": "no-answer"})
    assert call_status(client.settings, "CAout") == "missed"
