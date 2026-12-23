# Phaedrus

*It calls. You explain.*

A phone line for adults who want to understand something on the drive to work. You
pick the topic. It asks you to explain the idea in your own words, finds the soft
spot, and works on that. The full design is in [SPEC.md](SPEC.md).

## What it does

You call the number and say what you want to understand. Before it tells you
anything, it asks for your current picture of how the thing works, then pushes on
the weakest part. If you want, it calls you back a few minutes later with a lesson
built for that topic, and opens by quoting something you actually said.

Three things have to hold, or it is a worse version of something people already
have for free:

1. **It shows up.** The phone rings when you asked it to.
2. **It remembers.** It says your own words back to you, from any earlier call.
3. **It doesn't fold.** A fuzzy explanation gets a follow-up question, not praise.

It is for a working adult with a regular commute. Everything happens by voice: it
never asks you to look at, tap or read anything, and "hang on, I'm merging" makes
it wait.

## How it uses Twilio

- **Voice, inbound and outbound.** Callers dial a Twilio number. Callbacks are
  placed through the Calls API, only to a number that called first and asked.
- **Media Streams.** `<Connect><Stream>` sends the call's raw audio both ways over a
  WebSocket, so the agent owns turn-taking: it can tell thinking from stuck from
  "I'm merging", which a fixed silence timeout can't.
- **Answering machine detection**, in the background. A person hears the agent at
  once. Voicemail is hung up on with no message left.
- **Webhooks**, each checked against Twilio's signature. If the audio stream dies
  mid-call, a `<Redirect>` reconnects it once and the conversation resumes.

## Architecture

```mermaid
flowchart TD
    caller([Caller's phone]) <-->|call| twilio[Twilio number]
    twilio <-->|"Media Streams: raw audio over WebSocket"| pipe

    subgraph web [Web process: FastAPI on Fly.io]
        pipe["Pipecat pipeline, one per call"]
        stt[Azure speech-to-text] --> turns["Turn states: listening, thinking, stuck, hold, speaking"]
        turns --> talker["Talker: Claude Haiku"]
        talker --> tts[Azure text-to-speech]
        pipe --- stt
        tts --- pipe
    end

    turns -. "each finished caller turn" .-> assessor["Assessor: Claude Sonnet. Grades it, picks the next idea"]
    assessor -. "steers the next reply" .-> talker
    assessor --> db[(Postgres)]
    pipe --> db

    subgraph worker [Worker process]
        jobs["Job queue: FOR UPDATE SKIP LOCKED"]
        builder["Map builder: Claude Sonnet and web sources"]
        dial[Places callbacks]
    end

    db <--> jobs
    jobs --> builder
    jobs --> dial
    dial -->|Calls API| twilio
```

Two models work each turn. The **Talker** holds the conversation and has to be
fast. The **Assessor** never speaks, so it has no reason to be polite. It grades
what the caller just said, code checks that its evidence is words the caller really
used, and the verdict steers the Talker's next reply. If the Assessor is late or
fails, the call carries on without it.

What the caller has shown they understand is kept per idea, with their exact words.
A later lesson runs from that and the lesson map, not from old transcripts, so the
thirtieth call costs the same as the second.

## Where the build is

The code for all five phases of the spec is written. **None of it has been on a real phone yet, and no model or
speech service has been called**, so nothing about audio, turn-taking, latency,
real outbound calls, or how well the maps and grading come out is proven.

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
| Lesson map checks in code: fetched sources only, no cycles, real quotes only, told is not solid | Written and tested |
| Map builder and Assessor (Pydantic AI, Claude Sonnet) | Written. Tested with stand-in models only |
| Memory that stays small: lessons run from the map, the grading, and the caller's own words kept per idea, never from old transcripts | Written and tested |
| Quoting the caller back, from any call | Written and tested up to the Talker's instructions. Never heard |
| A dropped lesson is called back once at the same idea | Written and tested with a stand-in for Twilio |
| Text harness: six simulated callers, the five metrics scored against what was planted, blind hand-label export, optional outside grader, Haiku and Groq candidates | Written and tested with stand-ins. **No real numbers yet** |
| Cost per call (Twilio, speech, models) and a daily spend cap | Written and tested. The rates are estimates to check against invoices |
| Audio turn-taking harness (40 recorded clips), the bake-off itself, tuning | Not started. Needs recordings and real calls |
| "Delete my data" by voice: transcripts, topics, maps and progress removed, opt-out kept | Written and tested, up to the Talker using it on a live call |
| Landing page at `/`: what it is, the number, how to delete your data, the source | Written and checked in a browser |
| Recurring schedules, texts, the demo video | Not started |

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
callers, with no phone. It needs `ANTHROPIC_API_KEY` (and `GROQ_API_KEY` for the
second candidate), and it spends real money on model calls.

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
