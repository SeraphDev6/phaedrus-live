# Phaedrus

*It calls. You explain.*

A phone line for adults who want to understand something on the drive to work. You
pick the topic. It asks you to explain the idea in your own words, finds the soft
spot, and works on that. The full design is in [SPEC.md](SPEC.md).

## Where the build is

Phases 1 to 3 of the spec ("It talks", "It calls back", "It remembers and
pushes") are written. **None of it has been on a real phone yet, and no model or
speech service has been called**, so nothing about audio, turn-taking, latency,
real outbound calls, or how well the maps and grading come out is proven.

| Piece | State |
|---|---|
| Turn states: listening, thinking, stuck, hold, speaking | Written and tested without audio |
| Talker rules and fixed lines | Written. Not yet scored by the harness in spec section 12 |
| Twilio webhooks, signed; single-use ticket for the audio stream | Written and tested against Postgres |
| One reconnect if the stream dies, then an apology. A hang-up is not a dead stream, and calls a crash left open are closed at startup | Written and tested with a stand-in pipeline |
| Limits: concurrent calls, calls per number per day, minutes per call | Written and tested, except the minutes cap |
| A deploy waits for live calls to finish | Checked against a running server |
| Pipecat pipeline: Azure speech both ways, `gpt-oss-120b` on Groq as the Talker (`TALKER_VENDOR=anthropic` for Claude Haiku) | Builds against Pipecat 1.19.0. One real inbound call so far, on Haiku |
| Job queue in Postgres; a retried job never dials twice | Written and tested against Postgres with a stand-in for Twilio |
| Callback on request, with the caller's words stored as consent | Written and tested, up to the Twilio request itself |
| Voicemail: hang up, no message, marked missed. No answer: no retry | Written and tested with a stand-in for Twilio |
| "Stop calling me" cancels every future call | Written and tested |
| The Talker using those actions in a live conversation | Never run |
| Lesson map checks in code: fetched sources only, no cycles, real quotes only, told is not solid | Written and tested |
| Map builder and Assessor (Pydantic AI, Claude Sonnet) | Written. Tested with stand-in models only |
| Memory that stays small: lessons run from the map, the grading, and the caller's own words kept per idea, never from old transcripts | Written and tested |
| Quoting the caller back, from any call | Written and tested up to the Talker's instructions. Never heard |
| A dropped lesson is called back once at the same idea | Written and tested with a stand-in for Twilio |
| Text harness: six simulated callers, the five metrics scored against what was planted, blind hand-label export, optional outside grader, Haiku and Groq candidates | Written and tested with stand-ins. **No real numbers yet** |
| Cost per call (Twilio, speech, models) and a daily spend cap | Written and tested. The rates are estimates to check against invoices |
| Audio turn-taking harness (40 recorded clips), the bake-off itself, tuning | Not started. Needs recordings and real calls |
| Landing page, privacy policy and terms at `/`, `/privacy`, `/terms` | Written and tested. Published to phaedrus.live by GitHub Pages on each push to main. The wording has not had a legal review |
| Recurring schedules, "delete my data", texts | Not started |

## How it is laid out

```
src/phaedrus/
  core/        Turn states, Talker rules, the lesson map and its checks. Imports
               no vendor code, so the Conversation Relay fallback can reuse it.
  voice/       The Pipecat pipeline. The only package that imports Pipecat.
  web/         FastAPI: Twilio webhooks, the audio WebSocket, graceful stop.
  db/          Postgres: migrations, queries, the job queue.
  assessor.py  Grades each caller turn. mapbuilder.py builds lesson maps.
  worker.py    The second process: builds maps and places calls.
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

## The harness

Runs the real Talker rules, turn states, Assessor and code checks against simulated
callers, with no phone. It needs `ANTHROPIC_API_KEY` and `GROQ_API_KEY`, and it
spends real money on model calls.

```bash
uv run python -m phaedrus.harness run --talker both --runs 3
```

Then label turns yourself, without seeing which model produced them:

```bash
uv run python -m phaedrus.harness labels
```

```bash
uv run python -m phaedrus.harness agreement
```

Results land in `harness_out/`. Put `report.md` here when there are real numbers,
including the ones that miss.

## Tests

```bash
TEST_DATABASE_URL=postgresql://localhost/phaedrus_test uv run pytest
```

The database named there is wiped on every run. Without `TEST_DATABASE_URL`, the
tests that need Postgres are skipped.

## License

AGPL-3.0. See [LICENSE](LICENSE).
