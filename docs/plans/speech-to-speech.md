# Speech-to-speech Talker, with Claude alongside

Status: proposal, not started. Written 2026-12-29 after a day of live test calls.

## The idea

Replace the three-stage voice chain (speech-to-text, a text model, text-to-speech) with one
speech-to-speech model that hears the caller and speaks back. Keep Claude running beside it,
off the audio path, doing the slow and careful work: grading what the caller said, looking
things up, and checking what the voice model told them.

The candidate for the voice model is Gemini Live. Nothing here depends on it in particular.
Any model that takes audio in, gives audio out, and accepts text and tool results mid-call
would fit the same shape.

## Why consider it

What the test calls on 2026-12-29 showed about the current chain:

- **Turn-taking is the hardest part to get right.** Most of the day went on it: a local
  turn model, then Deepgram's end-of-turn detection, a reply hold, a phrase list, then a
  classifier. Each fixed some cut-ins and silences and left others.
- **Every stage adds delay.** Replies landed between about 1.0 and 2.5 seconds: transcript,
  then the model's first word, then the first audio.
- **Mishearing poisons everything downstream.** "Phaedrus" became "Address V" and the
  Talker spent a whole call asking about addresses.
- **The text model never hears tone.** It can't tell a thinking pause from a finished
  thought, or irritation from interest, except through words.

A model that hears the audio directly should do better on all four. That is the hypothesis.
It is not measured.

What the calls also showed, and a new model will not fix:

- **"It feels like interrogation" was our prompt.** The rules made every turn a question
  and forbade explaining. They were rewritten the same day to teach in small pieces. Carry
  the new rules over, not the old ones.
- **The cheap model's judgement was the limit, not its speed.** It ignored instructions
  until code picked the situation and handed it one instruction for that turn.

## Shape

```
Caller <--> Twilio number <--> Media Streams (phone audio, both ways)
                                    |
                              Pipecat pipeline
                                    |
                     speech-to-speech model  (hears, speaks, takes turns)
                        ^        |        ^
            notes in    |        | transcripts out (both sides)
                        |        v        |
                   +----+-----------------+----+
                   |        Conductor          |   our code, no model
                   |  what to tell the voice   |
                   |  model, and when          |
                   +----+-----------+----------+
                        |           |
                 Claude: Assessor   Claude: Researcher
                 grades each turn   quick brief at the start,
                 against the map    fact-checks as it goes
```

Three parts, three speeds:

| Part | Speed | Job |
|---|---|---|
| Voice model | under a second | The conversation itself: listening, speaking, interruptions, tone |
| Conductor (code) | instant | Decides what the voice model should be told next. Owns timers, limits, callbacks, consent, hanging up |
| Claude | 2 to 30 seconds, never waited on | Lesson map, grading, research, fact-checking |

The rule that makes it work: **nothing on the audio path waits for Claude.** Claude's output
changes what happens a turn or two later.

## What Claude does in parallel

1. **Assessor (exists today).** Grades each caller turn against the lesson map: untested,
   shaky, wrong turn or solid, with the caller's exact words. Already runs one turn behind.
   No change in role.
2. **Quick brief (new).** On a first call there is no map, so the voice model has only its
   own general knowledge. As soon as the topic is named, Claude writes a short brief: the
   three or four ideas that matter, a common wrong turn, one example that works by ear, and
   what it is unsure of. Target under ten seconds, no web search. The full map with sources
   still builds after the call, as now.
3. **Fact-checker (new).** Reads the voice model's transcript as it goes. If it said
   something wrong, the Conductor tells it so and it corrects itself next turn ("I had that
   wrong a moment ago"). Corrections are for errors of fact only, not style.
4. **Map builder (exists today).** Unchanged. Runs in the worker between calls.

## How the voice model is steered

Today the pipeline swaps the Talker's system prompt on every turn to carry one instruction
("make the offer now", "they don't follow you, explain yourself"). That will not carry over
as it stands. In Pipecat 1.19's Gemini Live adapter, a changed system instruction forces a
reconnect.

So the steering moves to two other channels:

- **Notes in the conversation.** Short bracketed notes added as context between turns:
  the latest grading, the next idea to work on, a correction, "offer the callback now".
  The system prompt stays fixed for the call and tells the model how to treat these notes.
- **Tools.** The model calls `schedule_callback`, `stop_calling` and `new_topic` as now.
  The adapter supports tools that don't block the conversation, which suits a slow lookup:
  the model keeps talking and the result arrives as it goes.

Whether notes steer a speech-to-speech model as reliably as a per-turn prompt steers a text
model is the main open question. See the first experiment below.

## What stays, what changes, what goes

| Piece | Fate |
|---|---|
| Twilio webhooks, stream ticket, reconnect, hang-up handling | Stays |
| Job queue, worker, callbacks, redial, consent records | Stays |
| Lesson map, Assessor, progress tracking | Stays |
| Spend cap, per-number limit, call time limit | Stays |
| Returning-caller greeting and resume | Stays, with the greeting spoken by the new model or a fixed clip |
| Turn state machine: silence timers, holds, the watchdog | Stays, thinner. The model handles ordinary turn-taking. Our timers remain as a backstop for dead air and for ending calls |
| Turn classifier | Stays, off the audio path. It reads transcripts to tell the Conductor "they're confused" or "they're stuck" |
| Per-turn system prompts (cues) | Changes into notes |
| Deepgram speech-to-text and end-of-turn | Goes from the audio path. May stay as the source of an accurate transcript for grading and quoting, if the model's own transcript isn't good enough |
| Azure voice, the one-question cutter, the reply hold | Goes |
| Groq and Haiku as Talker | Goes for this mode. Kept behind the existing switch |

## What we lose, and how much it matters

- **An exact record of what the caller heard.** Today the stored agent turn holds only the
  words that were played before an interruption, to the word. The grading rule "an idea
  they were told doesn't count as theirs yet" depends on it. A speech-to-speech model
  reports an interruption but its transcript of its own speech may run ahead of the audio.
  Needs checking. Sentence-level accuracy would be acceptable.
- **Exact quotes.** The Assessor quotes the caller word for word and discards a grading
  whose quote it can't find. That needs a faithful transcript of the caller, from the model
  or from a second transcriber listening in parallel.
- **Hard control of length and form.** We can't cut a reply at its first question once it
  is audio. Length and "one question, last" become prompt-only.
- **Choice of voice and pronunciation.** We take the voices the model offers. How it says
  "Phaedrus" must be checked by ear.
- **Determinism in tests.** The text harness with simulated callers can't drive an audio
  model directly. It would need a text mode of the same model, or recorded clips.

## Risks

- **Phone audio.** The call is 8 kHz, and these models are built for wider audio. Quality
  on real calls is unknown until tried.
- **Session limits and reconnects.** Long calls may need context compression or a session
  handover. The adapter has settings for the first.
- **Disclosure.** The opening line that says "I'm an AI and I keep a transcript" must be
  said exactly, every time. Don't leave it to the model: play it as a fixed line before the
  model takes over, as now.
- **Cost.** Audio models bill differently from text ones. Not priced yet.
- **One more vendor**, and its Google package is not installed in this repo yet.

## Experiments, in order

Each one is small and has a way to fail. Stop at the first failure and reconsider.

1. **Does it hold a phone conversation?** Add `TALKER_VENDOR=gemini_live` behind the
   existing switch, with the fixed greeting, the rewritten teaching rules as its system
   prompt, and no Claude at all. Make three calls. Pass: fewer cut-ins and silences than
   the best chained call of 2026-12-29, replies that start within about a second, and
   "Phaedrus" heard and said correctly.
2. **Can it be steered by notes?** Add the Conductor's notes for two cases that failed
   under text models: the callback offer after a few turns, and "they don't follow you".
   Pass: it acts on the note on the next turn in at least nine of ten tries.
3. **Do transcripts support grading?** Run the Assessor on the model's transcripts for a
   lesson call. Pass: quotes are found in the caller's words, and interrupted agent turns
   don't claim words that were never heard. If this fails, add a parallel transcriber.
4. **Quick brief.** Add Claude's brief on first calls. Pass: on a topic the model handles
   vaguely alone, the call teaches at least one specific, correct thing it would not have.
5. **Fact-checker.** Add it last. Pass: a planted error is corrected within two turns and
   the correction doesn't derail the call.

## What it would take

Rough sizes, assuming experiment 1 passes:

- Switch, adapter wiring, fixed greeting hand-off: half a day.
- Conductor and notes, replacing per-turn prompts: one day.
- Transcript plumbing for the recorder and Assessor: half a day to a day, more if a
  parallel transcriber is needed.
- Quick brief: half a day.
- Fact-checker: half a day.

The hackathon entry is due 2027-01-25. The chained pipeline stays the default until the
speech-to-speech mode has beaten it on real calls.

## Not verified

- Gemini Live's current latency, pricing, voices and session limits. Everything said about
  the adapter comes from reading Pipecat 1.19's source, not from running it.
- That a speech-to-speech model handles this caller's pauses better than the current chain.
- That notes steer it reliably.
