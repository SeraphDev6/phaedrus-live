-- Phase 2: calls we place. A job queue, consent, and what an outbound call needs
-- so that a retried job can never ring someone twice.

-- An outbound call exists here before Twilio has given it an id.
alter table calls alter column twilio_sid drop not null;
alter table calls
    -- The key of the job that places this call. One row per key, so one call per job.
    add column dial_key text unique,
    -- Set just before we ask Twilio to dial. If it is set and twilio_sid is not,
    -- the outcome of that request is unknown: look it up, never redial.
    add column dial_started_at timestamptz,
    -- The earlier call this one continues.
    add column follows_call_id uuid references calls (id) on delete set null,
    -- Twilio's answering-machine result.
    add column answered_by text;

alter table calls drop constraint calls_status_check;
alter table calls add constraint calls_status_check check (
    status in ('queued', 'ringing', 'in_progress', 'completed', 'failed', 'turned_away', 'missed')
);

create table consents (
    id          uuid primary key default gen_random_uuid(),
    caller_id   uuid not null references callers (id),
    kind        text not null check (kind in ('callback', 'schedule', 'sms')),
    -- The exact words the caller used to agree, from the transcript.
    words       text not null,
    call_id     uuid references calls (id) on delete set null,
    created_at  timestamptz not null default now(),
    revoked_at  timestamptz
);

create index consents_caller on consents (caller_id, kind) where revoked_at is null;

create table jobs (
    id              bigint generated always as identity primary key,
    kind            text not null,
    payload         jsonb not null default '{}',
    run_at          timestamptz not null,
    attempts        int not null default 0,
    -- A worker holds the job until this time. If it dies, another picks it up after.
    locked_until    timestamptz,
    idempotency_key text not null unique,
    done_at         timestamptz,
    last_error      text,
    created_at      timestamptz not null default now()
);

create index jobs_due on jobs (run_at) where done_at is null;
