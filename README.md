# Phaedrus

*It calls. You explain.*

A phone line for adults who want to understand something on the drive to work. You
pick the topic. It asks you to explain the idea in your own words, finds the soft
spot, and works on that. The full design is in [SPEC.md](SPEC.md).

## Where the build is

Phases 1 and 2 of the spec ("It talks", "It calls back") are written. **Neither
has been on a real phone yet**, so nothing about audio, turn-taking, latency or
real outbound calls is proven.

| Piece | State |
|---|---|
| Turn states: listening, thinking, stuck, hold, speaking | Written and tested without audio |
| Talker rules and fixed lines | Written. Not yet scored by the harness in spec section 12 |
| Twilio webhooks, signed; single-use ticket for the audio stream | Written and tested against Postgres |
| One reconnect if the stream dies, then an apology | Written and tested with a stand-in pipeline |
| Limits: concurrent calls, calls per number per day, minutes per call | Written and tested, except the minutes cap |
| A deploy waits for live calls to finish | Checked against a running server |
| Pipecat pipeline: Azure speech both ways, Claude Haiku as the Talker | Builds against Pipecat 1.19.0. Never run with real audio |
| Job queue in Postgres; a retried job never dials twice | Written and tested against Postgres with a stand-in for Twilio |
| Callback on request, with the caller's words stored as consent | Written and tested, up to the Twilio request itself |
| Voicemail: hang up, no message, marked missed. No answer: no retry | Written and tested with a stand-in for Twilio |
| "Stop calling me" cancels every future call | Written and tested |
| The Talker using those actions in a live conversation | Never run |
| Recurring schedules, "delete my data", lesson maps, the Assessor, texts, the harness, the landing page | Not started |

## How it is laid out

```
src/phaedrus/
  core/        Turn states and Talker rules. Imports no vendor code, so the
               Conversation Relay fallback can reuse it.
  voice/       The Pipecat pipeline. The only package that imports Pipecat.
  web/         FastAPI: Twilio webhooks, the audio WebSocket, graceful stop.
  db/          Postgres: migrations and queries.
```

## Run it

Needs Python 3.13, [uv](https://docs.astral.sh/uv/) and Postgres.

```bash
uv sync
```

```bash
cp .env.example .env
```

Fill in `.env`, then:

```bash
uv run python -m phaedrus.db.migrate
```

```bash
uv run python -m phaedrus.web.serve
```

Callbacks need a second process, and `CALLBACKS_ENABLED=true`:

```bash
uv run python -m phaedrus.worker
```

Twilio has to reach the server over HTTPS. Point `PUBLIC_BASE_URL` at that public
address, and set the number's voice webhook to `POST {PUBLIC_BASE_URL}/voice/inbound`
and its status callback to `POST {PUBLIC_BASE_URL}/voice/status`.

## Tests

```bash
TEST_DATABASE_URL=postgresql://localhost/phaedrus_test uv run pytest
```

The database named there is wiped on every run. Without `TEST_DATABASE_URL`, the
tests that need Postgres are skipped.

## License

AGPL-3.0. See [LICENSE](LICENSE).
