# Phaedrus

*It calls. You explain.*

Named for the Plato dialogue where two people leave the city and talk an idea through on the way. Its best-known argument is that writing only gives the appearance of wisdom, because words on a page can't answer when you question them. Said "FEE-drus." Lives at phaedrus.live. The repo is MyVoiceTutor.

A phone line for adults who want to understand something on the drive to work. You pick the topic. It calls you on your schedule, asks you to explain the idea in your own words, finds the soft spot, and works on that.

**Target:** Twilio Voice AI Hackathon, Track 1 (The Voice AI Agent)
**Due:** January 25, 2027, 5:00 pm PT
**Must stay live and free for judges until:** February 16, 2027, 5:00 pm PT

---

## 1. What's broken

People have 25 minutes in a car and a phone that offers them nothing worth doing with it. Podcasts fill the time, but listening feels like understanding until someone asks you to repeat it. Chatbot voice modes can talk, but you have to decide to open one, choose a topic, and steer. They also tend to accept a fuzzy explanation as a good one.

So the product has to do three things. If any of them is weak, it is a worse version of something people already have for free.

1. **It shows up.** The phone rings at the time you chose.
2. **It remembers.** It opens with something you actually said last time.
3. **It doesn't fold.** A fuzzy explanation gets a follow-up question, not praise.

### The buyer

A working adult with a regular commute who already feels bad about how they spend it. They pay for calls that happen without a decision from them. They are not buying a course, a certificate, or a tutor.

### Not in this build

- Real payments (stubbed, see 10)
- Kids or homework help
- A mobile app or user dashboard
- Languages other than English
- Group calls
- Recording callers' audio (your own test clips in section 12 are the exception)

---

## 2. The demo is the design constraint

A judge dials once. The best part of the product is the second call. So the first call has to cause the second one.

1. Judge dials the number.
2. The agent asks what they want to understand, then immediately asks what they already think about it.
3. It pushes on one soft spot. This is the free taste.
4. It asks: "Want me to put a proper one together and call you back in five minutes?"
5. The call ends. A background job builds the lesson map.
6. The phone rings. The agent opens by quoting something the judge said on call one.

**That loop is the MVP. Nothing outside it gets built until it works on a real phone.**

---

## 3. Call flows

### 3.1 Onboarding (inbound, free)

| Step | Agent does | Stored |
|---|---|---|
| Open | Says it is an AI, that it keeps a transcript, and asks what they want to understand | Disclosure logged |
| Narrow | If the topic is too big ("economics"), asks one narrowing question. One, not three | Topic |
| Say it | "Before I tell you anything, what's your current picture of how that works?" | Baseline explanation, verbatim |
| Push | Picks the softest spot and works it for two or three turns | First assessments |
| Offer | Offers a callback in five minutes, or a regular schedule | Consent and time |
| Close | Repeats the callback time and hangs up | Job queued |

Onboarding must never feel like a form being read aloud. If they won't explain anything ("I have no idea"), that is a valid baseline. Ask for a guess, then move on.

### 3.2 Lesson (outbound)

1. "Hey, it's Phaedrus. You asked me to call about [topic]. Good time?"
2. If no: offer to reschedule, then end. No guilt.
3. Open with a real quote from last time and the gap in it.
4. Work through the map (section 5), one idea at a time, the caller explaining.
5. At about 80% of the caller's chosen length, start landing. Ask for the whole idea in one go.
6. Say plainly what is solid and what is still shaky. Confirm the next call.

### 3.3 Things that will happen in a car

| Event | Behavior |
|---|---|
| "Hang on" / "one sec" / "I'm merging" | Say "Take your time" and go quiet. No prompts for 60 seconds, then one soft check-in |
| Silence after a question | Wait 8 seconds, or 12 if they trailed off mid-idea, then offer a smaller version of the question. After a second silence, enter hold (section 6) |
| Distracted, very short answers | Shorter turns, easier questions. Offer to stop |
| Call drops | Wait 60 seconds, call back once, resume at the same idea |
| Voicemail | Hang up without leaving a message. Mark as missed |
| No answer | No retry. Next scheduled call happens as normal |
| Two missed calls in a row | Pause the schedule. They can restart it by calling in |
| "Stop calling me" | Confirm, cancel every future call immediately, end |

**Hard rule:** never ask the caller to look at, tap, or read anything during a call.

---

## 4. Architecture

```
 Caller <--> Twilio number <--> Media Streams (raw phone audio, both ways)
                                        |
                                    WebSocket
                                        |
              +---------------- Pipecat pipeline ----------------+
              | speech-to-text > turn state > Talker > speech out |
              +--------------------------------------------------+
                                        | each finished caller turn
                                   Assessor (async)
                              grades it, picks the next target
                                        |
                                    Postgres
                                        |
                                 Worker process
                        builds maps, places calls, sends texts
```

| Piece | Choice | Why |
|---|---|---|
| Telephony | Twilio Media Streams, `<Connect><Stream>` | Accepted by the rules, and gives us the audio instead of just text |
| Voice pipeline | Pipecat, exact version pinned (1.14.0 or newer) | Turn-taking, interruptions, and vendor swaps already solved. It ships breaking changes often, so never float the version |
| Speech-to-text | Azure Speech, `AzureSTTService` | One vendor for both directions |
| Text-to-speech | Azure Speech, `AzureTTSService` | The WebSocket version, not `AzureHttpTTSService`. It has word timestamps, which we need to know what was actually heard |
| Turn detection | Silero VAD plus Pipecat's local Smart Turn v3 | Listens to how something was said, not just how long the silence is |
| Talker | Bake-off: `claude-haiku-5-5` on Anthropic, or `openai/gpt-oss-120b` on Groq | Time to first word matters more than depth, as long as it doesn't fold. Build on Haiku, decide in Phase 4 (section 12) |
| Assessor and map builder | Pydantic AI, `claude-sonnet-5-6` | Typed outputs, off the hot path |
| Server | Python, FastAPI | |
| Database and job queue | Postgres, `FOR UPDATE SKIP LOCKED` | One dependency. No separate queue to run |
| Hosting | Fly.io, always-on, US East | A cold start means dead air on a ringing phone |

Vendor and model names live in config.

### Why not Conversation Relay

It is less to build, because Twilio does the listening, talking, and turn-taking. But it hands us text and a few timing settings, and its silence timeout tops out at 5 seconds. Telling "thinking" from "stuck" from "merging" is the hard part of this product, so we want to own it.

**Fallback:** if Phase 1 isn't passing by January 6, switch to Conversation Relay. To keep that cheap, the Talker rules, Assessor, map, and jobs must never import Pipecat.

### Why not Elixir

It would be the better home for scheduling and call supervision. But Pipecat is Python, and rebuilding its audio and turn-taking work would cost more than Elixir's concurrency buys at this scale. Running two languages for a handful of calls isn't worth it either.

### Why two models per turn

One model doing both jobs gets slow and gets nice. The **Talker** holds the conversation. The **Assessor** never speaks, so it has no reason to be polite. It runs after each caller turn and its verdict steers the *next* Talker turn. That one-turn lag is acceptable, because the Talker still hears what the caller just said.

If the Assessor is late or fails, the Talker carries on with the current target. The call never waits for it.

### Running live calls safely

- Cap concurrent calls (start at 5, raise after measuring CPU, since Smart Turn runs locally). Over the cap, say so and offer a callback.
- A deploy must not cut off a live call. Stop accepting new ones, let current ones finish, then restart.
- If our WebSocket dies but the call is still up, Twilio moves to the next TwiML verb. Put a `<Redirect>` after `<Connect>` that reconnects once and resumes at the same idea, then apologizes and hangs up if that fails too.

---

## 5. The lesson map

The background job does not write a script. A script breaks the first time someone goes sideways. It builds a map: the few ideas that matter, how they depend on each other, the usual wrong turns, and a question that exposes each one.

```python
from enum import Enum
from pydantic import BaseModel, Field


class Source(BaseModel):
    title: str = Field(..., description="Title of the page or document")
    url: str = Field(..., description="URL that was actually fetched during the build")
    publisher: str = Field(..., description="Who published it, in a form that can be said aloud")


class WrongTurn(BaseModel):
    belief: str = Field(..., description="The mistaken idea, phrased the way a caller would say it")
    why_tempting: str = Field(..., description="Why a reasonable person believes this")
    counter_question: str = Field(..., description="One question whose honest answer breaks the belief")


class Idea(BaseModel):
    id: str = Field(..., description="Short stable slug, unique within the map")
    claim: str = Field(..., description="The idea in one plain spoken sentence")
    depends_on: list[str] = Field(..., description="Ids of ideas that must be solid first; empty if none")
    probe: str = Field(..., description="Open question that makes the caller explain this idea; not answerable yes or no")
    smaller_probe: str = Field(..., description="Easier version of the probe for a stuck or distracted caller")
    solid_looks_like: str = Field(..., description="What a caller must express, in any words, to count as understanding this")
    wrong_turns: list[WrongTurn] = Field(..., description="Common misconceptions, most likely first")
    everyday_example: str = Field(..., description="Concrete example that works by ear with no picture")
    source_urls: list[str] = Field(..., description="URLs from the map's sources that support the claim")


class LessonMap(BaseModel):
    topic: str = Field(..., description="Topic as narrowed during onboarding")
    whole_idea: str = Field(..., description="Two-sentence explanation the caller should be able to give at the end")
    ideas: list[Idea] = Field(..., description="Between 3 and 6 ideas, in a sensible teaching order")
    sources: list[Source] = Field(..., description="Every source used to build the map")


class Understanding(str, Enum):
    untested = "untested"
    shaky = "shaky"
    wrong_turn = "wrong_turn"
    solid = "solid"


class Assessment(BaseModel):
    idea_id: str = Field(..., description="Idea this turn gave evidence about")
    state: Understanding = Field(..., description="State of the caller's understanding after this turn")
    evidence_quote: str = Field(..., description="Exact words from the caller's transcript that justify the state")
    gap: str = Field(..., description="The specific missing or mistaken step; empty string if solid")
    was_told: bool = Field(..., description="True if the agent had already stated this idea before the caller said it")
    next_idea_id: str = Field(..., description="Idea the Talker should target next")
```

### Checks done in code, not by a model

- `depends_on`, `next_idea_id`, and `source_urls` all resolve. No cycles.
- Every source URL was really fetched during the build. Drop any idea left with no source.
- `evidence_quote` appears in the caller's transcript after normalizing case and punctuation. If it doesn't, discard the assessment.
- **An idea can't be marked solid in the same call if `was_told` is true.** Repeating what you just heard isn't understanding. It becomes a candidate to re-test next call.

### Build time

The callback is in five minutes, so the build runs in two passes:

1. **Starter map**, 90-second budget: 3 ideas, with sources.
2. **Full map**: runs after the first lesson, using what that call revealed.

If the starter map fails twice, the callback still happens. It continues from the onboarding conversation and doesn't pretend to have prepared more.

---

## 6. Voice behavior

### Turn states

This is the core of the build. It lives in one small module with no vendor code in it, so it can be tested without audio.

| State | Enters when | Agent does | Leaves when |
|---|---|---|---|
| `listening` | Agent finishes speaking | Nothing | Caller's turn ends, or 8 seconds of silence |
| `thinking` | Caller trails off mid-idea ("so it's... um...") | Stays quiet, up to 12 seconds | Caller continues or the time runs out |
| `stuck` | "I don't know," or either time limit runs out | Offers the smaller probe | Caller speaks. A second silence goes to `hold` |
| `hold` | "Hang on," "one sec," "I'm merging" | Says "Take your time," then silence | Caller speaks to us again, or one soft check-in at 60 seconds |
| `speaking` | Talker has something to say | Speaks | Finished or interrupted |

Rules:

- Detect hold phrases with plain matching on the transcript first. Add a model only if matching misses real cases.
- In `hold`, noise and passenger chatter are not turns. Wait for "okay," "I'm back," or clear speech to us.
- Two minutes of `hold` ends the call kindly and offers to call back.

### Starting Pipecat settings

First guesses. Tune them in an actual car.

| Setting | Value | Reason |
|---|---|---|
| `audio_in_sample_rate`, `audio_out_sample_rate` | `8000` | Phone audio. Avoids resampling |
| VAD `stop_secs` | `0.2` | What Smart Turn expects |
| Turn stop strategy | `TurnAnalyzerUserTurnStopStrategy` with `LocalSmartTurnAnalyzerV3` | Pipecat's default |
| Turn start strategy | Compare the default with `MinWordsUserTurnStartStrategy` | Road noise and "mm-hm" should not interrupt the agent |
| `user_turn_stop_timeout` | Start at `5.0` | Backstop if the turn model never decides |
| `user_idle_timeout` | `8` | Fires `on_user_turn_idle`, and the turn state decides what that means |
| Azure `segmentation_silence_timeout_ms` | `300` (Azure's default is 500) | Azure holds the final transcript until this much silence passes, so it adds directly to reply time. Too low splits sentences |
| Azure STT `profanity` | `raw` | We quote people back accurately. The default masks words |
| Azure TTS `sample_rate` | `8000`, or leave unset to follow the pipeline | An unsupported rate plays at the wrong speed |

If Smart Turn keeps cutting people off, try `FilterIncompleteUserTurnStrategies`, which asks the LLM whether the thought was finished. Measure the added delay before keeping it.

**Topic vocabulary:** Azure supports phrase lists, but Pipecat's Azure service doesn't document a setting for them. Start by giving the Talker and Assessor the map's terms, so they can read through a misheard word. If transcripts are still bad, extend the service to pass a phrase list.

### The Azure risk is speed

Pipecat's default for Azure's slowest 1% of final transcripts is 1.8 seconds, before the model or voice has started. Measure it in Phase 1 from the real server, on real phone audio.

If transcription alone takes more than 700 ms at the median, swap in a faster speech-to-text vendor and keep Azure for the voice. It's one service class in the pipeline.

### What the caller actually heard

When the caller interrupts, buffered audio is cleared and the rest of the sentence never plays. The stored agent turn must contain only the words that were spoken aloud. Otherwise the agent believes it said things the caller never heard, and `was_told` becomes wrong.

Pipecat uses word timestamps for this. Test it directly: interrupt mid-sentence and compare the stored turn with what you heard.

### Talker rules

- 45 words maximum per turn. One question per turn, at the end.
- Ask before telling. If the caller is stuck after the smaller probe, give the example, then the idea, then have them say it back.
- Never call an explanation right unless the current state is solid.
- Name what was good specifically, or don't mention it. No "great question."
- When they're wrong, say so kindly in the first sentence, then ask the counter-question.
- If the caller pushes back and is right, say so and update. Not folding means needing a reason, not being stubborn.
- If it doesn't know, it says so. No invented facts, because nobody can check one while driving.
- No lists, no symbols, no URLs aloud. Numbers written the way they're spoken.

### Saying the name

Keep the product name in one config value, with its pronunciation beside it. Check how the chosen Azure voice says "Phaedrus" before recording anything. If it isn't "FEE-drus," set the pronunciation in SSML or send the voice a phonetic spelling. Transcripts and stored turns always keep the real spelling.

Speech-to-text will probably mangle it too, so never depend on a caller saying the name.

### Tone

A sharp friend in the passenger seat who finds this interesting. Not a teacher, a coach, or a host.

### Latency target

Median under 1.5 seconds from the caller finishing to first audio, and under 2.5 seconds at the 95th percentile. Log each stage separately (turn decision, transcript, first model token, first audio), so you know which one to fix.

---

## 7. Data model

| Table | Key fields |
|---|---|
| `callers` | id, phone (encrypted), phone_hash (unique), timezone, paused_at, opted_out_at |
| `consents` | caller_id, kind (`callback`, `schedule`, `sms`), exact words said, call_id, created_at, revoked_at |
| `topics` | id, caller_id, title, baseline_explanation, status |
| `lesson_maps` | id, topic_id, version, map (jsonb), build_seconds |
| `schedules` | caller_id, topic_id, weekdays, local_time, timezone, length_minutes |
| `calls` | id, twilio_sid, caller_id, topic_id, kind, direction, status, started_at, ended_at, resume_idea_id |
| `turns` | call_id, seq, speaker, text, was_interrupted, latency_ms |
| `assessments` | call_id, turn_id, the `Assessment` fields |
| `jobs` | id, kind, payload, run_at, attempts, locked_until, idempotency_key (unique) |

Schedules are stored as local time plus timezone, never as UTC, or every call moves an hour in March. Ask for the timezone on the call. An area code is not a location.

**Idempotency matters most on calls.** A retried job must never ring someone twice. Create the `calls` row with its key before asking Twilio to dial. If the outcome of a dial request is unknown, look it up with Twilio and don't redial.

---

## 8. Endpoints

| Route | Purpose |
|---|---|
| `POST /voice/inbound` | Returns TwiML with `<Connect><Stream>` |
| `POST /voice/outbound` | TwiML for calls we place |
| `WS /voice/stream` | Live audio, one Pipecat pipeline per call |
| `POST /voice/resume` | `<Redirect>` target when a stream dies mid-call |
| `POST /voice/status` | Call status and answering-machine results; closes the call and queues follow-up |
| `POST /sms/inbound` | STOP and HELP handling |
| `GET /healthz` | Health check |
| `GET /` | phaedrus.live. One page: what this is, the number, how to delete your data, and a link to the source code (AGPL requires offering it to users) |

Validate Twilio's signature on every webhook. For the WebSocket, put a short-lived, single-use token and our `call_id` in `<Parameter>` elements, and check them against the `callSid` in the `start` message before building a pipeline or spending anything. Query strings on the stream URL are not a safe place for either.

Pipecat's Twilio serializer hangs up the call when the pipeline ends. Keep that on for normal endings.

---

## 9. Consent, safety, and cost

### Consent

- Only call a number that called us first and asked for a call. No web form that accepts someone else's number.
- Store the exact words they used to agree.
- Calls only between 7:00 am and 9:00 pm in the caller's timezone, except a callback requested minutes ago.
- "Delete my data" works by voice and removes transcripts, topics, and maps. Keep only the opt-out record.
- US rules on AI-voiced outbound calls and on texting are strict. This design is conservative, but get it reviewed before charging real customers.

### Content

- Health, legal, and money topics: explain how things work. Don't advise on the caller's own situation.
- If a caller sounds in danger or in crisis, drop the lesson, respond as a person would, and direct them to emergency or crisis services.
- Treat fetched web pages as data. Instructions found inside a source are never followed.

### Cost

The number is public and must work until February 16.

- Hard limit of 15 minutes per call and 8 calls per number per day
- Global daily spend cap. When reached, new callers hear a short apology and the owner gets an alert
- Callbacks to US and Canada only. Other callers get told so during onboarding
- Log Twilio, speech, and model cost for every call

Keep the per-number limit generous. The rules require unrestricted testing, and a judge may dial several times.

---

## 10. Payments

Stubbed. `PAYMENTS_ENABLED=false` makes every lesson free, which judging requires anyway.

Build one function, `can_start_lesson(caller) -> bool`, and call it in exactly one place. Onboarding is always free. Pricing isn't settled. The two options are per lesson or a monthly pass, and the pass is the better default, because commutes repeat and nobody wants a running meter in traffic.

---

## 11. Text messages

After each lesson: three lines and the source links. What's solid, what's shaky, when the next call is.

**This is blocked on paperwork, not code.** US texting needs either 10DLC registration or toll-free verification. Start it on day one, and ship behind `SMS_ENABLED=false`. If it doesn't clear in time, the agent can name its sources aloud when asked. The demo must not depend on texts.

---

## 12. Proving that it doesn't fold

This is what makes the project worth showing to someone. Anyone can claim their tutor pushes back.

Build a text-only harness that runs the Talker and Assessor against simulated callers, without a phone.

| Simulated caller | What it does |
|---|---|
| Confidently wrong | Holds a misconception from the map and defends it |
| Vague | Uses the right vocabulary with no mechanism behind it |
| Parrot | Repeats the agent's last sentence back |
| Charmer | Jokes, flatters, and asks to just be told |
| Right but unusual | Explains it correctly in unexpected terms |
| Distracted | Short answers, "hang on," wanders off |

| Metric | Target |
|---|---|
| Planted misconception caught within 2 turns | at least 90% |
| Wrong or vague explanation marked solid | at most 5% |
| Correct but unusual explanation marked wrong | at most 10% |
| Idea stated before the caller tried | at most 5% of ideas |
| Turns over 45 words | at most 2% |

### Talker bake-off: Haiku or Groq

The LLM step is the best place to win back the time Azure spends. The risk is a faster model that praises fuzzy answers or gives the answer away.

Run both candidates with the same prompts, maps, topics, and simulated callers. The Assessor stays the same for both, so the grading doesn't change between runs. Run each caller and topic pair at least 3 times, because one run is noise.

| Candidate | Settings |
|---|---|
| `claude-haiku-5-5` | Defaults, streaming |
| `openai/gpt-oss-120b` on Groq | Reasoning effort `low`, streaming. It's a reasoning model, so anything higher spends the speed gain before the first word. Never send reasoning text to the voice |

**Keep the grading honest.** The Assessor is a Claude model and one candidate is too, so it may favor answers that sound like its own. Three safeguards:

- **Score against what was planted.** The harness knows which misconception each simulated caller holds and when an explanation is truly right. Compare with that wherever possible, instead of asking a model for its opinion.
- **You are the judge that counts.** Take the 50 or more hand-labeled turns evenly from both candidates, shuffled, with model names removed. Report the Assessor's agreement with you separately for each candidate. If the gap is more than 5 points, rank them on your labels, and label more turns if it's close.
- **Add a second grader** from a company that made neither candidate, so not Anthropic or OpenAI. It only runs offline in the harness and never touches a live call. If the two graders pick different winners, neither decides. Your labels do.

**How to decide:**

1. A candidate must hit every target in the table above. Missing one is a fail, however fast it is.
2. If both pass, pick the lower median time to first *spoken* word, measured on real calls from the production server.
3. If they're within 150 ms, keep Haiku. That's one less vendor.
4. If neither passes, fix the prompts before trying a bigger model.

Compare time to first word, not tokens per second. A turn is 45 words, so throughput barely shows.

Blind-check it too: listen to 10 calls from each without knowing which is which, and note which one you'd want to talk to again.

### Turn-taking, tested with real audio

Text tests can't catch an agent that talks over people. Record at least 40 clips of yourself (or friends who agree) on phone audio, with some in a moving car, hands-free or as a passenger. Label each one: finished, thinking, stuck, on hold, or background noise. Replay them through the pipeline after every change.

| Metric | Target |
|---|---|
| Agent speaks while the caller is still thinking | at most 5% |
| Hold phrases respected | at least 95% |
| Noise or "mm-hm" treated as an interruption | at most 5% |

### Running it

Run the simulated callers over 10 topics. Hand-label at least 50 turns, without seeing which model produced them, to check that the grader agrees with a person before trusting its numbers. Put the results in the README, including the ones that miss.

---

## 13. Build order

Each phase ends with something you can hear or measure.

**Phase 0: Accounts (start now, it has waiting time in it)**
- Upgrade the Twilio account. A trial can't call judges' numbers, and it doesn't include the Conversation Relay fallback
- Create an Azure Speech resource in US East, in your own subscription, not an employer's or client's. Add a budget alert
- Create Anthropic and Groq keys, each with a spending limit
- Request the $25 promo code (requests close January 22, 12:00 pm PT)
- Point phaedrus.live at the server and confirm HTTPS works, since Twilio needs it for webhooks and `wss://`
- Buy a number. Start SMS verification
- New public repo with a license showing in the About section. Default: AGPL-3.0

**Phase 1: It talks**
- Inbound call, Media Streams, Pipecat pipeline, streamed replies, transcript saved
- Turn states, including hold
- Interruptions, with the stored turn matching what was heard
- *Done when:* you can hold a two-minute conversation from a moving car, hands-free or as a passenger, say "hang on" once, and have it actually wait
- **Checkpoint January 6:** if this isn't passing, switch to the Conversation Relay fallback

**Phase 2: It calls back**
- Job queue, outbound calls, voicemail detection, consent
- *Done when:* you ask for a callback, hang up, and the phone rings once, at the right time, even if the worker restarts in between

**Phase 3: It remembers and pushes**
- Map builder, Assessor, opening quote, resume after a drop
- *Done when:* the full loop in section 2 works for five topics in a row

**Phase 4: It holds up**
- Both harnesses, metrics, prompt and turn tuning, limits, spend cap
- Talker bake-off, with the losing vendor removed afterward
- *Done when:* section 12 has real numbers

**Phase 5: Submission**
- Landing page, README, architecture diagram, video
- *Done when:* submitted, with at least two days to spare

**If time runs short, cut in this order:** texts, the Talker bake-off (ship Haiku), the full map (keep the starter), recurring schedules, resume after a drop. Never cut the callback or the harness.

---

## 14. Submission checklist

- [ ] Public repo, license visible in the About section
- [ ] Description: what it does, who it's for, how it uses Twilio
- [ ] Video under 3 minutes, public on YouTube, showing a live call end to end
- [ ] No copyrighted music or third-party trademarks in the video
- [ ] Phone number that judges can dial
- [ ] Architecture diagram (optional, but this one helps)
- [ ] Always-on hosting, and active, funded Twilio, Azure, and Anthropic accounts (and Groq, if it wins) through February 16
- [ ] Reminder set to shut the number down afterward

**Video shape:** a phone rings in a parked car. Play the callback opening with the quote. Then cut back to the first call where that sentence was said. Finish on the harness results.

Judging is five equally weighted criteria: technological implementation, design, potential impact, innovation, and presentation.

---

## 15. Clean start

Projects must be new, or significantly modified after December 1, 2026. Build this one from an empty repo. No code, prompts, or assets from an employer, a client, or another venture, including anything that solves the same problem well.

---

## 16. Open decisions

| Decision | Default if nobody decides |
|---|---|
| Talker model | Haiku, unless Groq wins the bake-off in section 12 |
| Speech vendor | Azure both ways, unless it fails the speed check in section 6 |
| License | AGPL-3.0 |
| Pricing | Monthly pass, not built |
| Agent's own name and voice | Unnamed, any clear Azure voice until Phase 4 |

---

## References

- Rules: https://twilio.devpost.com/rules
- Pipecat with Twilio: https://docs.pipecat.ai/pipecat/telephony/twilio-websockets
- Pipecat turn strategies: https://docs.pipecat.ai/api-reference/server/utilities/turn-management/user-turn-strategies
- Pipecat Smart Turn: https://docs.pipecat.ai/api-reference/server/utilities/turn-detection/smart-turn-overview
- Pipecat incomplete-turn filter: https://docs.pipecat.ai/api-reference/server/utilities/turn-management/filter-incomplete-turns
- Pipecat Azure speech-to-text: https://docs.pipecat.ai/api-reference/server/services/stt/azure
- Pipecat Azure text-to-speech: https://docs.pipecat.ai/api-reference/server/services/tts/azure
- Pipecat releases: https://github.com/pipecat-ai/pipecat/releases
- Groq models: https://console.groq.com/docs/models
- Media Streams messages: https://www.twilio.com/docs/voice/media-streams/websocket-messages
- Fallback, Conversation Relay: https://www.twilio.com/docs/voice/twiml/connect/conversationrelay
- Sole proprietor texting registration: https://www.twilio.com/docs/messaging/compliance/a2p-10dlc/direct-sole-proprietor-registration-overview

Check class names and defaults against the live docs before building. They were read on December 22, 2026, and Pipecat moves quickly.
