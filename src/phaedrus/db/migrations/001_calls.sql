-- Phase 1: who called, each call, and what was said.
-- Topics, maps, schedules, consents, assessments and jobs arrive with the
-- phases that use them (SPEC section 7).

create table callers (
    id              uuid primary key default gen_random_uuid(),
    phone_encrypted bytea not null,
    phone_hash      text not null unique,
    timezone        text,
    paused_at       timestamptz,
    opted_out_at    timestamptz,
    created_at      timestamptz not null default now()
);

create table calls (
    id          uuid primary key default gen_random_uuid(),
    twilio_sid  text not null unique,
    caller_id   uuid not null references callers (id),
    kind        text not null check (kind in ('onboarding', 'lesson')),
    direction   text not null check (direction in ('inbound', 'outbound')),
    status      text not null default 'ringing'
                check (status in ('ringing', 'in_progress', 'completed', 'failed', 'turned_away')),
    started_at  timestamptz not null default now(),
    ended_at    timestamptz,
    -- When the caller was told this is an AI that keeps a transcript.
    disclosed_at timestamptz,
    resume_idea_id text,
    -- How many times the audio stream has been reconnected mid-call.
    resume_count int not null default 0,
    -- Single-use ticket for the audio stream. Only its hash is stored.
    stream_token_hash       text,
    stream_token_expires_at timestamptz
);

create index calls_caller_started on calls (caller_id, started_at desc);

create table turns (
    id              bigint generated always as identity primary key,
    call_id         uuid not null references calls (id) on delete cascade,
    seq             int not null,
    speaker         text not null check (speaker in ('caller', 'agent')),
    -- For the agent, only the words that were actually played before any interruption.
    text            text not null,
    was_interrupted boolean not null default false,
    -- Agent turns: caller finished speaking -> first audio out.
    latency_ms      int,
    created_at      timestamptz not null default now(),
    unique (call_id, seq)
);
