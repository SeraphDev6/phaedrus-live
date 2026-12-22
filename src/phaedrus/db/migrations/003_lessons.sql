-- Phase 3: topics, lesson maps, and what the caller has shown they understand.

create table topics (
    id          uuid primary key default gen_random_uuid(),
    caller_id   uuid not null references callers (id),
    title       text not null,
    -- What the caller said on the first call, before we told them anything. Verbatim.
    baseline_explanation text not null default '',
    status      text not null default 'active' check (status in ('active', 'done')),
    created_at  timestamptz not null default now()
);

alter table calls add column topic_id uuid references topics (id) on delete set null;

create table lesson_maps (
    id            uuid primary key default gen_random_uuid(),
    topic_id      uuid not null references topics (id) on delete cascade,
    version       int not null,
    map           jsonb not null,
    build_seconds real not null,
    created_at    timestamptz not null default now(),
    unique (topic_id, version)
);

-- One row per graded caller statement. Kept across calls, these are both the
-- record of progress and the caller's own words the agent can quote back, so a
-- later call never needs the old transcripts.
create table assessments (
    id             bigint generated always as identity primary key,
    topic_id       uuid not null references topics (id) on delete cascade,
    call_id        uuid not null references calls (id) on delete cascade,
    idea_id        text not null,
    state          text not null check (state in ('untested', 'shaky', 'wrong_turn', 'solid')),
    -- Checked in code to be words the caller actually said.
    evidence_quote text not null,
    gap            text not null default '',
    was_told       boolean not null,
    next_idea_id   text not null,
    created_at     timestamptz not null default now()
);

create index assessments_topic on assessments (topic_id, id);
