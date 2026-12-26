-- Slice 1 schema (packet v0.4). One database, rebuilt from scratch for every scenario run.
-- Times named *_at are virtual business time unless the column says wall.
DROP SCHEMA IF EXISTS ms CASCADE;
DROP SCHEMA IF EXISTS provider CASCADE;
CREATE SCHEMA ms;
CREATE SCHEMA provider;
SET search_path = ms;

CREATE SEQUENCE case_seq START 41;  -- so the first case is "case 41", as in the stories

CREATE TABLE run (
  id            int PRIMARY KEY DEFAULT 1 CHECK (id = 1),
  run_id        text NOT NULL,
  scenario      text NOT NULL,
  seed          int  NOT NULL,
  group_eval    text NOT NULL,
  group_notify  text NOT NULL,
  clock_now     timestamptz NOT NULL,
  clock_real    boolean NOT NULL DEFAULT false,   -- true: the business clock is the wall clock (T-21)
  started_wall  timestamptz NOT NULL DEFAULT now(),
  policy        jsonb NOT NULL              -- the effective policy of this run: profile plus any overrides
);

-- Every record accepted by the gateway, stored once per (device, epoch, event id).
CREATE TABLE events (
  device_id          text NOT NULL,
  installation_epoch int  NOT NULL,
  event_id           text NOT NULL,
  machine_id         text NOT NULL,
  controller         text NOT NULL,
  boot_generation    int  NOT NULL,
  sequence           bigint NOT NULL,
  report_type        text NOT NULL,
  complete           boolean NOT NULL,
  body               jsonb NOT NULL,
  observed_at        timestamptz NOT NULL,
  received_wall      timestamptz NOT NULL,   -- gateway receipt, real clock
  processed_wall     timestamptz NOT NULL DEFAULT clock_timestamp(),
  disposition        text NOT NULL,          -- applied | repeat | stale | ignored | duplicate-not-stored
  PRIMARY KEY (device_id, installation_epoch, event_id)
);

-- Records the gateway refused before they reached Kafka.
CREATE TABLE gateway_rejections (
  id     bigserial PRIMARY KEY,
  wall   timestamptz NOT NULL DEFAULT clock_timestamp(),
  reason text NOT NULL
);

-- One row per consumed topic position, written in the same transaction as its effects.
CREATE TABLE progress (
  topic       text NOT NULL,
  partition   int  NOT NULL,
  "offset"    bigint NOT NULL,
  event_id    text,
  disposition text NOT NULL,
  PRIMARY KEY (topic, partition, "offset")
);

-- Newest (boot generation, sequence) applied per machine and controller.
CREATE TABLE cursors (
  machine_id text NOT NULL,
  controller text NOT NULL,
  boot_generation int NOT NULL,
  sequence bigint NOT NULL,
  PRIMARY KEY (machine_id, controller)
);

CREATE TABLE conditions (
  machine_id text NOT NULL,
  controller text NOT NULL,
  spn int NOT NULL,
  fmi int NOT NULL,
  status text NOT NULL CHECK (status IN ('Confirmed active','Cleared','Unknown')),
  version int NOT NULL DEFAULT 1,           -- goes up with each occurrence
  last_observed_at timestamptz NOT NULL,
  case_id bigint,
  PRIMARY KEY (machine_id, controller, spn, fmi)
);

-- ST-2: Unacknowledged, Acknowledged, Returned to normal, Closed.
CREATE TABLE cases (
  case_id        bigint PRIMARY KEY,
  machine_id     text NOT NULL,
  controller     text NOT NULL,
  spn            int NOT NULL,
  fmi            int NOT NULL,
  site           text NOT NULL,
  severity       text NOT NULL,
  status         text NOT NULL CHECK (status IN ('Unacknowledged','Acknowledged','Returned to normal','Closed')),
  candidate      text NOT NULL,
  acknowledged_by text,
  acknowledged_at timestamptz,
  escalation_level int NOT NULL DEFAULT 0,   -- 0 candidate only, 1 alternate told, 2 duty manager told
  exhausted      boolean NOT NULL DEFAULT false,   -- escalation steps used up with nobody acknowledging
  fleeting       boolean NOT NULL DEFAULT false,   -- cleared before anyone acknowledged
  occurrence     int NOT NULL DEFAULT 1,
  repeat_count   int NOT NULL DEFAULT 0,
  revision       int NOT NULL DEFAULT 1,
  first_observed_at timestamptz NOT NULL,
  confirmed_at   timestamptz NOT NULL,
  decided_at     timestamptz NOT NULL,      -- timers start here, even if the provider is down
  cleared_at     timestamptz,
  closed_at      timestamptz
);

-- The events the case history owns. One row per (case, event); duplicates, stale and ignored ones are not bound.
CREATE TABLE case_events (
  seq      bigserial PRIMARY KEY,
  case_id  bigint NOT NULL REFERENCES cases,
  event_id text NOT NULL,
  UNIQUE (case_id, event_id)
);

-- Every transition to Confirmed active, per machine and fault: the count behind chattering.
CREATE TABLE occurrences (
  case_id    bigint NOT NULL REFERENCES cases,
  occurrence int NOT NULL,
  machine_id text NOT NULL,
  controller text NOT NULL,
  spn int NOT NULL,
  fmi int NOT NULL,
  started_at timestamptz NOT NULL,
  PRIMARY KEY (case_id, occurrence)
);

-- The one human record the automation asks for. One open per machine and fault.
CREATE TABLE work_orders (
  wo_id        bigserial PRIMARY KEY,
  machine_id   text NOT NULL,
  controller   text NOT NULL,
  spn int NOT NULL,
  fmi int NOT NULL,
  case_id      bigint NOT NULL REFERENCES cases,
  reason       text NOT NULL CHECK (reason IN ('chattering','standing','occurrence limit')),
  status       text NOT NULL DEFAULT 'Open' CHECK (status IN ('Open','Completed')),
  opened_at    timestamptz NOT NULL,
  occurrences  int NOT NULL,
  completed_by text,
  completed_at timestamptz,
  note         text
);

CREATE TABLE timers (
  timer_id   bigserial PRIMARY KEY,
  case_id    bigint NOT NULL REFERENCES cases,
  occurrence int NOT NULL,
  revision   int NOT NULL,
  kind       text NOT NULL,                  -- step1 | step2 | standing | close_check | summary
  recipient  text,                           -- summary timers belong to one recipient
  due_at     timestamptz NOT NULL,
  status     text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','fired','cancelled')),
  note       text
);
-- One timer of each kind per case, occurrence and revision. A summary belongs to a recipient and may repeat.
CREATE UNIQUE INDEX timers_once ON timers (case_id, occurrence, kind, revision) WHERE kind <> 'summary';
CREATE INDEX timers_due ON timers (due_at) WHERE status = 'pending';

-- One communication, with a stable identity that every retry reuses.
CREATE TABLE intents (
  seq        bigserial,                      -- creation order, for stable ledgers
  intent_id  uuid PRIMARY KEY,               -- uuid5 of case, occurrence, purpose, step, recipient
  case_id    bigint NOT NULL REFERENCES cases,
  occurrence int NOT NULL,
  purpose    text NOT NULL CHECK (purpose IN ('initial','escalation','assigned','cleared','summary')),
  step       int NOT NULL,
  recipient  text NOT NULL,
  channel    text NOT NULL,
  priority   text NOT NULL,
  status     text NOT NULL CHECK (status IN ('Pending','Cancelled','Held','In flight','Accepted','Rejected','Uncertain','Unresolved','Delivered')),
  cancel_reason text,
  combined   boolean NOT NULL DEFAULT false, -- the cleared-and-returned message
  facts      jsonb NOT NULL DEFAULT '{}',    -- times and names the text needs, fixed when the intent was decided
  summarised boolean NOT NULL DEFAULT false, -- a held intent already covered by a summary
  handed_off boolean NOT NULL DEFAULT false, -- the provider call has been made (or may have): no longer withdrawable
  created_at timestamptz NOT NULL,           -- virtual
  sent_at    timestamptz,                    -- virtual: when handed to the provider
  trigger_wall timestamptz,                  -- gateway receipt of the event that caused it (latency)
  UNIQUE (case_id, occurrence, purpose, step, recipient)
);

CREATE TABLE outbox (
  intent_id uuid PRIMARY KEY REFERENCES intents,
  published boolean NOT NULL DEFAULT false,   -- true only after the broker confirmed delivery
  cancelled boolean NOT NULL DEFAULT false,   -- withdrawn before it was ever published; never both
  published_wall timestamptz
);
CREATE INDEX outbox_unpublished ON outbox (intent_id) WHERE NOT published AND NOT cancelled;

CREATE TABLE attempts (
  intent_id uuid NOT NULL REFERENCES intents,
  channel   text NOT NULL,
  number    int NOT NULL,
  status    text NOT NULL,                   -- In flight | Accepted | Rejected | Uncertain
  request_wall timestamptz NOT NULL DEFAULT clock_timestamp(),
  answer_wall  timestamptz,
  provider_ref text,
  body      text,
  repeat_possible boolean NOT NULL DEFAULT false,
  PRIMARY KEY (intent_id, channel, number)
);

-- Commands from people. A command id belongs to exactly one request (its digest); the same id with
-- anything different is refused and recorded.
CREATE TABLE actions (
  action_id  bigserial PRIMARY KEY,
  command_id text NOT NULL,
  digest     text NOT NULL,
  case_id    bigint NOT NULL,
  kind       text NOT NULL,                  -- acknowledge | assign | complete_work_order
  actor      text NOT NULL,
  result     text NOT NULL,                  -- done | refused
  reason     text,
  at         timestamptz NOT NULL
);
CREATE INDEX actions_command ON actions (command_id);

-- Append-only audit trail; the HTML case trail is drawn from this.
CREATE TABLE trail (
  seq      bigserial PRIMARY KEY,
  at       timestamptz NOT NULL,             -- virtual
  wall     timestamptz NOT NULL DEFAULT clock_timestamp(),
  kind     text NOT NULL,
  case_id  bigint,
  machine_id text,
  detail   jsonb NOT NULL DEFAULT '{}'
);

-- The emulated provider keeps its own ledger, written only by provider code.
CREATE TABLE provider.messages (
  id        bigserial PRIMARY KEY,
  idem_key  text NOT NULL,
  channel   text NOT NULL,
  recipient text NOT NULL,
  body      text NOT NULL,
  wall      timestamptz NOT NULL DEFAULT clock_timestamp(),
  duplicate boolean NOT NULL DEFAULT false
);
