-- Phase 4: what each call cost, so a public number can't run up an open-ended bill.
alter table calls
    add column cost_twilio_cents numeric(10, 3),
    add column cost_speech_cents numeric(10, 3),
    add column cost_model_cents  numeric(10, 3);
