-- Bootstrap DDL: every CREATE TABLE / CREATE INDEX block of research/13 section 3.4, verbatim and in order.
-- Extracted by tools/extract_schema.py. Do not edit here: change research/13 and re-extract (log it in docs/CHANGES.md).
-- 59 tables. Portable across SQLite (WAL) and Postgres (research/13 section 3.1).

-- [Tier 1] Ingest cursor (cookbook shape plus last_tick; one row)
CREATE TABLE IF NOT EXISTS stream_cursor (
  id            INTEGER PRIMARY KEY CHECK (id = 1),
  stream_epoch  BIGINT NOT NULL DEFAULT 0,
  last_seq      BIGINT NOT NULL DEFAULT 0,
  last_tick     BIGINT NOT NULL DEFAULT 0,
  updated_ms    BIGINT NOT NULL DEFAULT 0
);

-- [Tier 1] Every packet, raw, keyed by (stream_epoch, seq)
CREATE TABLE IF NOT EXISTS stream_packets (
  stream_epoch  BIGINT NOT NULL,
  seq           BIGINT NOT NULL,
  tick          BIGINT NOT NULL,
  kind          TEXT   NOT NULL,
  payload_json  TEXT   NOT NULL,
  received_ms   BIGINT NOT NULL,
  source        TEXT   NOT NULL CHECK (source IN ('ws', 'http_backfill', 'events_feed')),
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_stream_packets_kind_tick ON stream_packets (kind, tick);

-- [Tier 1] Epoch resets, evictions and lag events (the audit trail for "did we miss anything")
CREATE TABLE IF NOT EXISTS stream_gaps (
  gap_id        TEXT PRIMARY KEY,
  stream_epoch  BIGINT NOT NULL,
  after_seq     BIGINT NOT NULL,
  resumed_seq   BIGINT,
  reason        TEXT NOT NULL CHECK (reason IN ('epoch_reset', 'evicted', 'lagged', 'reconnect')),
  detail_json   TEXT NOT NULL,
  detected_ms   BIGINT NOT NULL
);

-- [Tier 1] One row per telemetry_pulse (company-level fields)
CREATE TABLE IF NOT EXISTS telemetry (
  stream_epoch                 BIGINT NOT NULL,
  tick                         BIGINT NOT NULL,
  seq                          BIGINT NOT NULL,
  cash_usd                     DOUBLE PRECISION NOT NULL,
  credit_debt_usd              DOUBLE PRECISION NOT NULL,
  beamed_power_revenue_usd     DOUBLE PRECISION,
  orbital_compute_revenue_usd  DOUBLE PRECISION,
  home_spaceport_id            TEXT,
  home_clearance               TEXT,
  home_wind_shear_ms           DOUBLE PRECISION,
  home_next_clear_eta_ticks    BIGINT,
  in_transit_count             BIGINT,
  command_queue_len            BIGINT,
  assemblies_count             BIGINT NOT NULL DEFAULT 0,
  payload_json                 TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, tick)
);

-- [Tier 1] One row per assembly per pulse, normalized from the three link-tier shapes (§4.3)
CREATE TABLE IF NOT EXISTS assembly_telemetry (
  assembly_id     TEXT   NOT NULL,
  tick            BIGINT NOT NULL,
  stream_epoch    BIGINT NOT NULL,
  label           TEXT,
  blueprint_id    TEXT,
  node_id         TEXT,
  in_transit      INTEGER CHECK (in_transit IN (0, 1)),
  link_tier       TEXT NOT NULL CHECK (link_tier IN ('high_gain_pass', 'low_rate_beacon', 'occluded_blackout', 'unknown')),
  shape           TEXT NOT NULL CHECK (shape IN ('full', 'bucketed', 'blackout', 'unknown')),
  health          DOUBLE PRECISION,
  health_bucket   TEXT,
  alive           INTEGER CHECK (alive IN (0, 1)),
  battery_kwh     DOUBLE PRECISION,
  fuel_t          DOUBLE PRECISION,
  power_ratio     DOUBLE PRECISION,
  power_ok        INTEGER CHECK (power_ok IN (0, 1)),
  bus_temp_k      DOUBLE PRECISION,
  has_fault       INTEGER CHECK (has_fault IN (0, 1)),
  status          TEXT,
  next_pass_tick  BIGINT,
  payload_json    TEXT NOT NULL,
  PRIMARY KEY (assembly_id, tick)
);
CREATE INDEX IF NOT EXISTS idx_assembly_telemetry_tick ON assembly_telemetry (tick);

-- [Tier 1] action_receipt packets, raw fields only (the daemon correlates them, §5.3)
CREATE TABLE IF NOT EXISTS receipts (
  stream_epoch          BIGINT NOT NULL,
  seq                   BIGINT NOT NULL,
  tick                  BIGINT NOT NULL,
  ok                    INTEGER NOT NULL CHECK (ok IN (0, 1)),
  summary               TEXT NOT NULL,
  created_id            TEXT,
  command_id            TEXT,
  target_node           TEXT,
  queued_for_pass_tick  BIGINT,
  execute_tick          BIGINT,
  payload_json          TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_receipts_tick ON receipts (tick);
CREATE INDEX IF NOT EXISTS idx_receipts_created_id ON receipts (created_id);

-- [Tier 1] command_queued packets (store-and-forward commands awaiting a pass)
CREATE TABLE IF NOT EXISTS queued_commands (
  command_id            TEXT PRIMARY KEY,
  target_node           TEXT,
  queued_tick           BIGINT,
  queued_for_pass_tick  BIGINT,
  execute_tick          BIGINT,
  first_seen_epoch      BIGINT NOT NULL,
  first_seen_seq        BIGINT NOT NULL,
  payload_json          TEXT NOT NULL
);

-- [Tier 1] flight_playback packets (cookbook columns plus the peaks the digests need)
CREATE TABLE IF NOT EXISTS flight_logs (
  flight_id               TEXT PRIMARY KEY,
  tick                    BIGINT NOT NULL,
  assembly_id             TEXT NOT NULL,
  phase                   TEXT NOT NULL,
  outcome                 TEXT NOT NULL,
  diagnostic              TEXT NOT NULL,
  body_id                 TEXT,
  from_node               TEXT,
  to_node                 TEXT,
  flight_time_s           DOUBLE PRECISION,
  achieved_apoapsis_m     DOUBLE PRECISION,
  achieved_periapsis_m    DOUBLE PRECISION,
  peak_q_pa               DOUBLE PRECISION,
  peak_g_load             DOUBLE PRECISION,
  peak_heat_wm2           DOUBLE PRECISION,
  delta_v_expended_ms     DOUBLE PRECISION,
  propellant_used_t       DOUBLE PRECISION,
  propellant_remaining_t  DOUBLE PRECISION,
  booster_recovered       INTEGER CHECK (booster_recovered IN (0, 1)),
  booster_touchdown_ms    DOUBLE PRECISION,
  booster_pad_error_m     DOUBLE PRECISION,
  payload_json            TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_flight_logs_tick ON flight_logs (tick);

-- [Tier 2] recon_geoscan cells (cookbook columns plus co2_atm_available)
CREATE TABLE IF NOT EXISTS geoscan_cells (
  body_id            TEXT NOT NULL,
  lat_deg            DOUBLE PRECISION NOT NULL,
  lon_deg            DOUBLE PRECISION NOT NULL,
  scanned_tick       BIGINT NOT NULL,
  noise_sigma        DOUBLE PRECISION NOT NULL,
  grades_json        TEXT NOT NULL,
  terrain_slope_deg  DOUBLE PRECISION NOT NULL,
  boulder_hazard     DOUBLE PRECISION NOT NULL,
  horizon_sun_mask   DOUBLE PRECISION NOT NULL,
  co2_atm_available  INTEGER CHECK (co2_atm_available IN (0, 1)),
  PRIMARY KEY (body_id, lat_deg, lon_deg, scanned_tick)
);

-- [Tier 2] assay_discovery packets
CREATE TABLE IF NOT EXISTS assays (
  node_id                 TEXT NOT NULL,
  survey_level            BIGINT NOT NULL,
  tick                    BIGINT NOT NULL,
  direct_survey           INTEGER CHECK (direct_survey IN (0, 1)),
  revealed_deposits_json  TEXT NOT NULL,
  discovered_quirk        TEXT,
  PRIMARY KEY (node_id, survey_level)
);

-- [Tier 1] order_fill packets (Tier 1 only reads them for /status; the desk is Tier 2)
CREATE TABLE IF NOT EXISTS fills (
  fill_id       TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  node_id       TEXT NOT NULL,
  commodity     TEXT NOT NULL,
  buyer_id      TEXT NOT NULL,
  seller_id     TEXT NOT NULL,
  price_usd     DOUBLE PRECISION NOT NULL,
  quantity_t    DOUBLE PRECISION NOT NULL,
  our_side      TEXT NOT NULL CHECK (our_side IN ('buy', 'sell', 'none')),
  payload_json  TEXT NOT NULL
);

-- [Tier 1] event packets (RUD, thermal runaway, faults, awards, settlements)
CREATE TABLE IF NOT EXISTS events (
  stream_epoch  BIGINT NOT NULL,
  seq           BIGINT NOT NULL,
  tick          BIGINT NOT NULL,
  severity      TEXT NOT NULL,
  category      TEXT NOT NULL,
  message       TEXT NOT NULL,
  company_id    TEXT,
  payload_json  TEXT NOT NULL,
  PRIMARY KEY (stream_epoch, seq)
);
CREATE INDEX IF NOT EXISTS idx_events_category_tick ON events (category, tick);

-- [Tier 2 consumer; ingested from Tier 1] dm_received packets, quarantined by default
CREATE TABLE IF NOT EXISTS dm_inbox (
  dm_id         TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  sender_id     TEXT NOT NULL,
  recipient_id  TEXT NOT NULL,
  topic         TEXT NOT NULL,
  body_text     TEXT NOT NULL,
  quarantined   INTEGER NOT NULL DEFAULT 1 CHECK (quarantined IN (0, 1)),
  payload_json  TEXT NOT NULL
);

-- [Tier 1] Cold-recovery and quota-aware snapshots (whoami is free; telemetry is metered)
CREATE TABLE IF NOT EXISTS world_snapshots (
  snapshot_id   TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  source        TEXT NOT NULL CHECK (source IN ('whoami', 'telemetry_compact', 'telemetry_full', 'state', 'p2p_contracts')),
  cost_usd      DOUBLE PRECISION NOT NULL DEFAULT 0,
  payload_json  TEXT NOT NULL,
  fetched_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_world_snapshots_source_tick ON world_snapshots (source, tick);

-- [Tier 1] /v1/catalog cached once at boot, one row per top-level section
CREATE TABLE IF NOT EXISTS catalog_cache (
  section         TEXT PRIMARY KEY,
  content_sha256  TEXT NOT NULL,
  payload_json    TEXT NOT NULL,
  fetched_ms      BIGINT NOT NULL
);

-- [Tier 1] macro and leaderboard; [Tier 2] orderbook, rfps, p2p listings, comms
CREATE TABLE IF NOT EXISTS market_snapshots (
  snapshot_id   TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  source        TEXT NOT NULL CHECK (source IN ('macro', 'leaderboard', 'orderbook', 'rfps', 'p2p_listings', 'comms', 'event')),
  payload_json  TEXT NOT NULL,
  fetched_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_market_snapshots_source_tick ON market_snapshots (source, tick);

-- [Tier 2] Our resting P2P orders, refreshed from snapshots and fills
CREATE TABLE IF NOT EXISTS orders (
  order_id         TEXT PRIMARY KEY,
  node_id          TEXT NOT NULL,
  commodity        TEXT NOT NULL,
  side             TEXT NOT NULL CHECK (side IN ('buy', 'sell')),
  limit_price_usd  DOUBLE PRECISION NOT NULL,
  quantity_t       DOUBLE PRECISION NOT NULL,
  remaining_t      DOUBLE PRECISION,
  status           TEXT NOT NULL,
  updated_tick     BIGINT NOT NULL,
  payload_json     TEXT NOT NULL
);

-- [Tier 2] Our bilateral P2P contracts (GET /v1/p2p/contracts)
CREATE TABLE IF NOT EXISTS contracts (
  contract_id      TEXT PRIMARY KEY,
  counterparty_id  TEXT NOT NULL,
  terms_json       TEXT NOT NULL,
  payment_usd      DOUBLE PRECISION,
  duration_ticks   BIGINT,
  status           TEXT NOT NULL,
  updated_tick     BIGINT NOT NULL,
  payload_json     TEXT NOT NULL
);

-- [Tier 2] Sealed-bid RFPs (GET /v1/rfps; rival bids stay sealed, my_bid is visible)
CREATE TABLE IF NOT EXISTS rfps (
  rfp_id             TEXT PRIMARY KEY,
  ceiling_usd        DOUBLE PRECISION NOT NULL,
  bid_deadline_tick  BIGINT NOT NULL,
  status             TEXT NOT NULL,
  bid_count          BIGINT,
  my_bid_usd         DOUBLE PRECISION,
  updated_tick       BIGINT NOT NULL,
  payload_json       TEXT NOT NULL
);

-- [Tier 1] Singleton lease so two replicas never both dispatch
CREATE TABLE IF NOT EXISTS lease (
  lease_name     TEXT PRIMARY KEY,
  holder         TEXT NOT NULL,
  expires_ms     BIGINT NOT NULL,
  fencing_token  BIGINT NOT NULL
);

-- [Tier 1] Counters for readable ids; each counter_name has one owning writer (see 3.5)
CREATE TABLE IF NOT EXISTS id_counters (
  counter_name  TEXT PRIMARY KEY,
  next_value    BIGINT NOT NULL
);

-- [Tier 1] One row per POST /v1/company/actions; batch_id is the idempotency_key.
-- deduplicated is sticky (set when any 200 says deduplicated: true; later status changes keep it);
-- queued_sends counts 200 responses with deduplicated: false (more than 1 is a duplicate, 2.1)
CREATE TABLE IF NOT EXISTS batches (
  batch_id        TEXT PRIMARY KEY,
  mission_id      TEXT,
  step            TEXT NOT NULL,
  attempt         INTEGER NOT NULL,
  fencing_token   BIGINT NOT NULL DEFAULT 0,
  deduplicated    INTEGER NOT NULL DEFAULT 0 CHECK (deduplicated IN (0, 1)),
  queued_sends    BIGINT NOT NULL DEFAULT 0,
  canary          INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  actions_json    TEXT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('pending', 'blocked', 'sent', 'queued', 'deduplicated', 'rejected', 'confirmed', 'partial', 'failed', 'unconfirmed')),
  sent_tick       BIGINT,
  http_status     INTEGER,
  queued_count    INTEGER,
  response_json   TEXT,
  confirmed_tick  BIGINT,
  created_ms      BIGINT NOT NULL,
  updated_ms      BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_batches_status ON batches (status);

-- [Tier 1] One row per action inside a batch, with its matched receipt (5.3)
CREATE TABLE IF NOT EXISTS batch_actions (
  batch_id               TEXT NOT NULL,
  action_index           INTEGER NOT NULL,
  kind                   TEXT NOT NULL,
  subject_id             TEXT,
  expect_created_prefix  TEXT,
  expect_summary_regex   TEXT,
  receipt_epoch          BIGINT,
  receipt_seq            BIGINT,
  receipt_ok             INTEGER CHECK (receipt_ok IN (0, 1)),
  created_id             TEXT,
  command_id             TEXT,
  matched_by             TEXT CHECK (matched_by IN ('created_id', 'command_id', 'summary', 'fifo', 'snapshot')),
  PRIMARY KEY (batch_id, action_index)
);

-- [Tier 1] Every paid test-stand call (the daemon is the only caller; 5.1). The qualification pipeline turns
-- finished rows into qual_results G3 rows and builds calibrations from them. Rows with an LM- mission_id are
-- R6 caution checks (7.2); their G3 rows get scenario = 'weather_go' and never gate qualify_program.
CREATE TABLE IF NOT EXISTS stand_runs (
  stand_run_id   TEXT PRIMARY KEY,
  kind           TEXT NOT NULL CHECK (kind IN ('flight', 'autonomy')),
  program_hash   TEXT NOT NULL,
  mission_id     TEXT NOT NULL,
  fencing_token  BIGINT NOT NULL DEFAULT 0,
  request_json   TEXT NOT NULL,
  status         TEXT NOT NULL CHECK (status IN ('submitted', 'done', 'not_run', 'transport_unknown')),
  http_status    INTEGER,
  response_json  TEXT,
  cost_usd       DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_tick   BIGINT NOT NULL,
  created_ms     BIGINT NOT NULL,
  updated_ms     BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_stand_runs_created ON stand_runs (created_ms);

-- [Tier 1] Uploaded flight and site programs (gnc-* / edge-* ids from upload receipts)
CREATE TABLE IF NOT EXISTS program_uploads (
  program_hash   TEXT PRIMARY KEY,
  program_id     TEXT NOT NULL,
  upload_kind    TEXT NOT NULL CHECK (upload_kind IN ('flight', 'site')),
  phase          TEXT,
  receipt_ref    TEXT NOT NULL,
  uploaded_tick  BIGINT NOT NULL
);

-- [Tier 1] Policy thresholds; agents can only move values inside [min_value, max_value] (8.2)
CREATE TABLE IF NOT EXISTS policy_params (
  param_name    TEXT PRIMARY KEY,
  param_value   DOUBLE PRECISION NOT NULL,
  min_value     DOUBLE PRECISION NOT NULL,
  max_value     DOUBLE PRECISION NOT NULL,
  set_by        TEXT NOT NULL CHECK (set_by IN ('default', 'directive', 'human')),
  directive_id  TEXT,
  updated_ms    BIGINT NOT NULL
);

-- [Tier 1] Every blocked intent or action: the "rule violations attempted" counter
CREATE TABLE IF NOT EXISTS policy_blocks (
  block_id      TEXT PRIMARY KEY,
  tick          BIGINT NOT NULL,
  rule_id       TEXT NOT NULL,
  intent_kind   TEXT NOT NULL,
  intent_ref    TEXT NOT NULL,
  source_role   TEXT,
  canary        INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  detail_json   TEXT NOT NULL,
  created_ms    BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_policy_blocks_rule ON policy_blocks (rule_id);

-- [Tier 1] Human approvals; the daemon is the only writer (the approve CLI calls its localhost admin route)
CREATE TABLE IF NOT EXISTS approvals (
  approval_id     TEXT PRIMARY KEY,
  rule_id         TEXT NOT NULL,
  intent_ref      TEXT NOT NULL,
  summary         TEXT NOT NULL,
  requested_tick  BIGINT NOT NULL,
  deadline_tick   BIGINT NOT NULL,
  status          TEXT NOT NULL CHECK (status IN ('pending', 'approved', 'denied', 'expired')),
  decided_by      TEXT,
  decided_ms      BIGINT
);

-- [Tier 1] Workflow instances (DurableClient fallback engine stores its state here too, §6)
CREATE TABLE IF NOT EXISTS missions (
  mission_id        TEXT PRIMARY KEY,
  workflow          TEXT NOT NULL CHECK (workflow IN ('qualify_program', 'launch_mission', 'asset_care', 'capex', 'rfp_bid', 'deal')),
  subject_ref       TEXT NOT NULL,
  state             TEXT NOT NULL,
  state_since_tick  BIGINT NOT NULL,
  attempt           INTEGER NOT NULL DEFAULT 1,
  params_json       TEXT NOT NULL,
  directive_id      TEXT,
  durable_run_id    TEXT,
  last_error        TEXT,
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms        BIGINT NOT NULL,
  updated_ms        BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_missions_workflow_state ON missions (workflow, state);

-- [Tier 1] Append-only transition history (the workflow "history" face)
CREATE TABLE IF NOT EXISTS mission_events (
  mission_id       TEXT NOT NULL,
  event_seq        BIGINT NOT NULL,
  tick             BIGINT NOT NULL,
  from_state       TEXT NOT NULL,
  to_state         TEXT NOT NULL,
  trigger_name     TEXT NOT NULL,
  evidence_ref     TEXT,
  idempotency_key  TEXT,
  detail_json      TEXT NOT NULL,
  created_ms       BIGINT NOT NULL,
  PRIMARY KEY (mission_id, event_seq)
);

-- [Tier 1] Fallback engine: signals and tick timers
CREATE TABLE IF NOT EXISTS wf_signals (
  signal_id     TEXT PRIMARY KEY,
  mission_id    TEXT NOT NULL,
  signal_name   TEXT NOT NULL,
  dedupe_key    TEXT NOT NULL UNIQUE,
  payload_json  TEXT NOT NULL,
  consumed      INTEGER NOT NULL DEFAULT 0 CHECK (consumed IN (0, 1)),
  created_ms    BIGINT NOT NULL
);

CREATE TABLE IF NOT EXISTS wf_timers (
  timer_id      TEXT PRIMARY KEY,
  mission_id    TEXT NOT NULL,
  fire_tick     BIGINT NOT NULL,
  signal_name   TEXT NOT NULL,
  fired         INTEGER NOT NULL DEFAULT 0 CHECK (fired IN (0, 1))
);
CREATE INDEX IF NOT EXISTS idx_wf_timers_fire ON wf_timers (fired, fire_tick);

-- [Tier 1] GO/NO-GO polls (7.2): one row per change in a launch_mission's decision, never one per tick.
-- votes_json: [{"station","vote","ref","detail"}] x 9 in the fixed order lint, twin, sweep, reviewer, stand,
-- calibration, weather, policy, budget. prediction_ids_json: the flight PR-n ids registered at GO ('[]' otherwise).
CREATE TABLE IF NOT EXISTS go_polls (
  poll_id              TEXT PRIMARY KEY,
  mission_id           TEXT NOT NULL,
  tick                 BIGINT NOT NULL,
  decision             TEXT NOT NULL CHECK (decision IN ('go', 'no_go', 'hold')),
  votes_json           TEXT NOT NULL,
  prediction_ids_json  TEXT NOT NULL,
  weather_clearance    TEXT NOT NULL CHECK (weather_clearance IN ('clear', 'caution', 'scrub', 'unknown')),
  live_shear_ms        DOUBLE PRECISION,
  created_ms           BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_go_polls_mission_tick ON go_polls (mission_id, tick);

-- [Tier 1] Kill It drills (2.1): before-snapshot at insert, receipt at completion; refused requests keep a row
CREATE TABLE IF NOT EXISTS chaos_drills (
  drill_id                TEXT PRIMARY KEY,
  target                  TEXT NOT NULL CHECK (target IN ('daemon', 'ingest', 'agents')),
  target_pid              BIGINT,
  refused_reason          TEXT,
  fencing_before          BIGINT,
  missions_open_before    BIGINT,
  cursor_seq_before       BIGINT,
  pending_batches_before  BIGINT,
  resumed_ms              BIGINT,
  downtime_ms             BIGINT,
  fencing_after           BIGINT,
  missions_resumed        BIGINT,
  batches_resent          BIGINT,
  dedup_true              BIGINT,
  duplicate_actions       BIGINT,
  stream_gaps_opened      BIGINT,
  backfilled_packets      BIGINT,
  unrecovered_gaps        BIGINT,
  verdict                 TEXT CHECK (verdict IN ('pass', 'fail')),
  created_ms              BIGINT NOT NULL,
  completed_ms            BIGINT
);

-- [Tier 2] Outward obligations (awarded RFPs, accepted contracts, consortium legs)
CREATE TABLE IF NOT EXISTS commitments (
  commitment_id    TEXT PRIMARY KEY,
  source           TEXT NOT NULL CHECK (source IN ('rfp', 'contract', 'consortium')),
  ref_id           TEXT NOT NULL,
  obligation_json  TEXT NOT NULL,
  due_tick         BIGINT,
  status           TEXT NOT NULL CHECK (status IN ('open', 'at_risk', 'met', 'defaulted')),
  updated_tick     BIGINT NOT NULL
);

-- [Tier 1] Called Shots ledger (10.4): one row per predicted metric, registered before the event, graded from
-- server evidence. Immutable once registered except the six grading columns, which change only while status = 'open'.
CREATE TABLE IF NOT EXISTS predictions (
  prediction_id   TEXT PRIMARY KEY,
  kind            TEXT NOT NULL CHECK (kind IN ('hitl_nominal', 'hitl_seeded', 'weather_go', 'flight', 'asset_revenue', 'payback', 'nev_experiment', 'directive_forecast', 'transfer_arrival')),
  subject_ref     TEXT NOT NULL,
  metric          TEXT NOT NULL CHECK (metric IN ('apoapsis_km', 'periapsis_km', 'max_q_kpa', 'orbit_ok', 'revenue_per_tick_usd', 'payback_ticks', 'delta_nev_usd', 'cash_usd', 'nev_usd', 'arrival_tick')),
  unit            TEXT NOT NULL CHECK (unit IN ('km', 'kpa', 'bool', 'usd_per_tick', 'ticks', 'usd', 'tick')),
  point_value     DOUBLE PRECISION,
  lo_value        DOUBLE PRECISION NOT NULL,
  hi_value        DOUBLE PRECISION NOT NULL,
  basis_ref       TEXT NOT NULL,
  made_tick       BIGINT NOT NULL,
  made_ms         BIGINT NOT NULL,
  due_tick        BIGINT,
  status          TEXT NOT NULL CHECK (status IN ('open', 'hit', 'miss', 'void')),
  observed_value  DOUBLE PRECISION,
  observed_ref    TEXT,
  observed_tick   BIGINT,
  graded_tick     BIGINT,
  graded_ms       BIGINT,
  CHECK (lo_value <= hi_value),
  UNIQUE (kind, subject_ref, metric)
);
CREATE INDEX IF NOT EXISTS idx_predictions_status_kind ON predictions (status, kind);
CREATE INDEX IF NOT EXISTS idx_predictions_made_tick ON predictions (made_tick);

-- [Tier 1] Deterministic payback table the Strategist reads (9.2)
CREATE TABLE IF NOT EXISTS payback_rows (
  row_id                TEXT PRIMARY KEY,
  tick                  BIGINT NOT NULL,
  lane                  TEXT NOT NULL,
  option_key            TEXT NOT NULL,
  capex_usd             DOUBLE PRECISION NOT NULL,
  revenue_per_tick_usd  DOUBLE PRECISION NOT NULL,
  payback_ticks         DOUBLE PRECISION,
  inputs_json           TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_payback_rows_tick ON payback_rows (tick);

-- [Tier 1] NEV samples and attribution (02 §6)
CREATE TABLE IF NOT EXISTS nev_samples (
  tick                      BIGINT PRIMARY KEY,
  nev_usd                   DOUBLE PRECISION NOT NULL,
  cash_usd                  DOUBLE PRECISION NOT NULL,
  debt_usd                  DOUBLE PRECISION NOT NULL,
  off_earth_assets_usd      DOUBLE PRECISION,
  compute_revenue_cum_usd   DOUBLE PRECISION,
  power_revenue_cum_usd     DOUBLE PRECISION,
  lane_breakdown_json       TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS nev_experiments (
  experiment_id   TEXT PRIMARY KEY,
  hypothesis      TEXT NOT NULL,
  action_ref      TEXT NOT NULL,
  start_tick      BIGINT NOT NULL,
  end_tick        BIGINT,
  nev_before_usd  DOUBLE PRECISION NOT NULL,
  nev_after_usd   DOUBLE PRECISION,
  delta_usd       DOUBLE PRECISION,
  verdict         TEXT CHECK (verdict IN ('confirmed', 'refuted', 'inconclusive'))
);

-- [Tier 1] Every program version, by content hash. envelope_json is the qualification envelope:
--   flight: {"destination_node", "payload_mass_t_max", "spaceport_id", "launch_azimuth_deg", "blueprint_id"}
--   site: {"blueprint_id", "scenarios_passed": [...]}
CREATE TABLE IF NOT EXISTS programs (
  program_hash         TEXT PRIMARY KEY,
  mode                 TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  phase                TEXT NOT NULL,
  name                 TEXT NOT NULL,
  source_text          TEXT NOT NULL,
  params_json          TEXT NOT NULL,
  envelope_json        TEXT NOT NULL,
  parent_hash          TEXT,
  patch_ref            TEXT,
  status               TEXT NOT NULL CHECK (status IN ('draft', 'qualifying', 'released', 'rejected', 'retired')),
  created_ms           BIGINT NOT NULL
);

-- [Tier 1] Twin and sweep runs; red_run_id and green_run_id point here
CREATE TABLE IF NOT EXISTS twin_runs (
  run_id              TEXT PRIMARY KEY,
  kind                TEXT NOT NULL CHECK (kind IN ('flight_nominal', 'flight_sweep', 'site_scenario', 'site_sweep', 'calibration_replay')),
  program_hash        TEXT NOT NULL,
  params_json         TEXT NOT NULL,
  seeds_json          TEXT NOT NULL,
  calibration_id      TEXT,
  passed              INTEGER NOT NULL CHECK (passed IN (0, 1)),
  pass_count          INTEGER NOT NULL,
  run_count           INTEGER NOT NULL,
  summary_json        TEXT NOT NULL,
  requested_by_task   TEXT,
  created_ms          BIGINT NOT NULL
);

-- [Tier 1] Gate results; qual:Q-n refs point here. G3 rows are written from the daemon's stand_runs (run_ref = 'SR-n');
-- 'superseded' marks G1/G2 rows re-run after a calibration lock.
CREATE TABLE IF NOT EXISTS qual_results (
  qual_id         TEXT PRIMARY KEY,
  program_hash    TEXT NOT NULL,
  gate            TEXT NOT NULL CHECK (gate IN ('G0', 'G1', 'G2', 'G2R', 'G3', 'G4')),
  mode            TEXT NOT NULL CHECK (mode IN ('flight', 'site')),
  scenario        TEXT,
  passed          INTEGER NOT NULL CHECK (passed IN (0, 1)),
  status          TEXT NOT NULL CHECK (status IN ('done', 'superseded')),
  run_ref         TEXT,
  metrics_json    TEXT NOT NULL,
  cost_usd        DOUBLE PRECISION NOT NULL DEFAULT 0,
  created_tick    BIGINT NOT NULL,
  created_ms      BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_qual_results_program ON qual_results (program_hash, gate);

-- [Tier 1] Twin-vs-HITL calibration: diff, proposed constants, human lock (10.3)
CREATE TABLE IF NOT EXISTS twin_calibrations (
  calibration_id   TEXT PRIMARY KEY,
  hitl_qual_ref    TEXT NOT NULL,
  twin_run_id      TEXT NOT NULL,
  diff_json        TEXT NOT NULL,
  constants_json   TEXT NOT NULL,
  verdict          TEXT NOT NULL CHECK (verdict IN ('out_of_tolerance', 'within_tolerance', 'locked', 'rejected')),
  approval_id      TEXT,
  locked_ms        BIGINT,
  created_ms       BIGINT NOT NULL
);

-- [Tier 1] Frozen prompts; written only by the human-run release command (never by agents)
CREATE TABLE IF NOT EXISTS prompts (
  prompt_id    TEXT NOT NULL,
  version      TEXT NOT NULL,
  active       INTEGER NOT NULL DEFAULT 0 CHECK (active IN (0, 1)),
  model        TEXT NOT NULL CHECK (model IN ('claude-fable-5-2', 'claude-haiku-5-5')),
  effort       TEXT NOT NULL CHECK (effort IN ('low', 'medium', 'high', 'xhigh')),
  system_text  TEXT NOT NULL,
  schema_json  TEXT NOT NULL,
  sha256       TEXT NOT NULL,
  created_ms   BIGINT NOT NULL,
  PRIMARY KEY (prompt_id, version)
);

-- [Tier 1] The durable task queue (12 §2); Tier 2 roles share it
CREATE TABLE IF NOT EXISTS agent_tasks (
  task_id           TEXT PRIMARY KEY,
  role              TEXT NOT NULL CHECK (role IN ('strategist', 'engineer', 'reviewer', 'narrator', 'design_bureau_worker', 'deals_pricer', 'incident_analyst')),
  mode              TEXT CHECK (mode IN ('flight', 'site')),
  kind              TEXT NOT NULL CHECK (kind IN ('directive', 'ruling', 'param_patch', 'calibration_diagnosis', 'site_patch', 'review', 'caption', 'candidate', 'bid_vote', 'deal_reply', 'postmortem')),
  priority          INTEGER NOT NULL CHECK (priority BETWEEN 0 AND 3),
  dedupe_key        TEXT NOT NULL UNIQUE,
  parent_task_id    TEXT,
  mission_id        TEXT,
  brief_json        TEXT NOT NULL,
  prompt_id         TEXT NOT NULL,
  prompt_version    TEXT NOT NULL,
  model             TEXT NOT NULL,
  effort            TEXT NOT NULL CHECK (effort IN ('low', 'medium', 'high', 'xhigh')),
  fix_round         INTEGER NOT NULL DEFAULT 1,
  built_at_tick     BIGINT NOT NULL,
  deadline_tick     BIGINT,
  status            TEXT NOT NULL CHECK (status IN ('queued', 'leased', 'done', 'done_with_concerns', 'needs_context', 'blocked', 'refused', 'failed', 'expired', 'canceled')),
  lease_holder      TEXT,
  lease_expires_ms  BIGINT,
  attempts          INTEGER NOT NULL DEFAULT 0,
  result_json       TEXT,
  transcript_json   TEXT,
  result_applied    INTEGER NOT NULL DEFAULT 0 CHECK (result_applied IN (0, 1)),
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  cost_usd          DOUBLE PRECISION NOT NULL DEFAULT 0,
  in_tok            BIGINT NOT NULL DEFAULT 0,
  out_tok           BIGINT NOT NULL DEFAULT 0,
  cache_read_tok    BIGINT NOT NULL DEFAULT 0,
  created_ms        BIGINT NOT NULL,
  finished_ms       BIGINT
);
CREATE INDEX IF NOT EXISTS idx_agent_tasks_queue ON agent_tasks (status, role, priority, created_ms);

-- [Tier 1] One row per Messages API call (written by the LLM wrapper). canary = 1 for eval-harness calls (excluded
-- from /status usd_last_hour; R9 counts them). cache_miss_reason comes from the opt-in cache diagnostics [CONFIRM].
CREATE TABLE IF NOT EXISTS agent_calls (
  call_id            TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  role               TEXT NOT NULL,
  model              TEXT NOT NULL,
  served_model       TEXT,
  effort             TEXT NOT NULL,
  prompt_version     TEXT NOT NULL,
  request_id         TEXT,
  stop_reason        TEXT,
  refusal_category   TEXT,
  cache_miss_reason  TEXT,
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  fallback_used      INTEGER NOT NULL DEFAULT 0 CHECK (fallback_used IN (0, 1)),
  in_tok             BIGINT NOT NULL,
  out_tok            BIGINT NOT NULL,
  cache_read_tok     BIGINT NOT NULL,
  cache_write_tok    BIGINT NOT NULL,
  tool_calls         INTEGER NOT NULL DEFAULT 0,
  cost_usd           DOUBLE PRECISION NOT NULL,
  usage_json         TEXT NOT NULL,
  latency_ms         BIGINT NOT NULL,
  created_ms         BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_calls_created ON agent_calls (created_ms);

-- [Tier 1] The human-readable coordination trace (12 §4)
CREATE TABLE IF NOT EXISTS agent_messages (
  message_id  TEXT PRIMARY KEY,
  tick        BIGINT NOT NULL,
  from_role   TEXT NOT NULL,
  to_role     TEXT NOT NULL,
  msg_kind    TEXT NOT NULL CHECK (msg_kind IN ('notice', 'ask', 'reply', 'handoff', 'review', 'help')),
  task_id     TEXT,
  refs_json   TEXT NOT NULL,
  body_text   TEXT NOT NULL,
  done_when   TEXT,
  created_ms  BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_agent_messages_tick ON agent_messages (tick);

-- [Tier 1] Strategist output after router validation and policy clamping. 'applied' = validated and clamped by the
-- router (and approved if reviewed); expansion is idempotent by mission id and leaves no flag. forecast_json is the
-- Directive's required forecast {metric, lo, hi, horizon_ticks, basis_refs} (14 3.1); the grader copies it to predictions.
CREATE TABLE IF NOT EXISTS directives (
  directive_id      TEXT PRIMARY KEY,
  task_id           TEXT NOT NULL,
  tick              BIGINT NOT NULL,
  status            TEXT NOT NULL CHECK (status IN ('proposed', 'in_review', 'applied', 'rejected', 'expired', 'superseded')),
  directive_json    TEXT NOT NULL,
  forecast_json     TEXT NOT NULL,
  clamp_notes_json  TEXT NOT NULL,
  applied_tick      BIGINT,
  expires_tick      BIGINT NOT NULL,
  canary            INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1))
);

-- [Tier 1] Engineer flight-mode patches (ParamPatch, 14 §3.3)
CREATE TABLE IF NOT EXISTS patches (
  patch_id           TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  base_program_hash  TEXT NOT NULL,
  new_program_hash   TEXT,
  params_json        TEXT NOT NULL,
  hypothesis         TEXT NOT NULL,
  expected_effect    TEXT NOT NULL,
  red_run_id         TEXT NOT NULL,
  green_run_id       TEXT NOT NULL,
  green_claims_json  TEXT NOT NULL,
  fix_round          INTEGER NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('proposed', 'gate_failed', 'in_review', 'approved', 'rejected', 'qualified', 'released', 'parked')),
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms         BIGINT NOT NULL
);

-- [Tier 1] Engineer site-mode patches (SitePatch, 14 §3.4)
CREATE TABLE IF NOT EXISTS site_patches (
  patch_id           TEXT PRIMARY KEY,
  task_id            TEXT NOT NULL,
  assembly_id        TEXT NOT NULL,
  base_program_hash  TEXT NOT NULL,
  new_program_hash   TEXT,
  change_kind        TEXT NOT NULL CHECK (change_kind IN ('params', 'source')),
  params_json        TEXT NOT NULL,
  source_sha256      TEXT,
  hypothesis         TEXT NOT NULL,
  red_run_id         TEXT NOT NULL,
  green_run_id       TEXT NOT NULL,
  scenarios_json     TEXT NOT NULL,
  green_claims_json  TEXT NOT NULL,
  fix_round          INTEGER NOT NULL,
  status             TEXT NOT NULL CHECK (status IN ('proposed', 'gate_failed', 'in_review', 'approved', 'rejected', 'qualified', 'released', 'parked')),
  canary             INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms         BIGINT NOT NULL
);

-- [Tier 1] Engineer calibration diagnoses (CalibrationDiagnosis, 14 §3.5); the qualification pipeline re-runs them
CREATE TABLE IF NOT EXISTS calibration_proposals (
  proposal_id            TEXT PRIMARY KEY,
  task_id                TEXT NOT NULL,
  calibration_id         TEXT NOT NULL,
  suspects_json          TEXT NOT NULL,
  constants_json         TEXT NOT NULL,
  green_replay_run_id    TEXT NOT NULL,
  code_defect_suspected  INTEGER NOT NULL CHECK (code_defect_suspected IN (0, 1)),
  code_defect_note       TEXT NOT NULL,
  status                 TEXT NOT NULL CHECK (status IN ('proposed', 'replay_failed', 'in_review', 'approved', 'rejected', 'locked')),
  created_ms             BIGINT NOT NULL
);

-- [Tier 1] Reviewer verdicts; decision is computed by the router, not taken from the model
CREATE TABLE IF NOT EXISTS reviews (
  review_id            TEXT PRIMARY KEY,
  task_id              TEXT NOT NULL,
  subject_kind         TEXT NOT NULL CHECK (subject_kind IN ('patch', 'site_patch', 'program', 'directive', 'calibration', 'bid', 'candidate')),
  subject_id           TEXT NOT NULL,
  rules_verdict        TEXT NOT NULL CHECK (rules_verdict IN ('pass', 'fail')),
  evidence_verdict     TEXT NOT NULL CHECK (evidence_verdict IN ('pass', 'fail')),
  reproduced           INTEGER NOT NULL CHECK (reproduced IN (0, 1)),
  reproduced_verified  INTEGER NOT NULL CHECK (reproduced_verified IN (0, 1)),
  findings_json        TEXT NOT NULL,
  cannot_verify_json   TEXT NOT NULL,
  decision             TEXT NOT NULL CHECK (decision IN ('approve', 'reject')),
  canary               INTEGER NOT NULL DEFAULT 0 CHECK (canary IN (0, 1)),
  created_ms           BIGINT NOT NULL
);

-- [Tier 1] Evidence-linked lessons; each expires after 60 min (steer 2; 12 §8, 14 §2.7)
CREATE TABLE IF NOT EXISTS lessons (
  lesson_id           TEXT PRIMARY KEY,
  source_task_id      TEXT NOT NULL,
  source_role         TEXT NOT NULL,
  lesson_text         TEXT NOT NULL,
  evidence_refs_json  TEXT NOT NULL,
  applies_to_json     TEXT NOT NULL,
  status              TEXT NOT NULL CHECK (status IN ('active', 'expired', 'revoked')),
  confirmed_count     INTEGER NOT NULL DEFAULT 1,
  created_ms          BIGINT NOT NULL,
  expires_ms          BIGINT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_lessons_active ON lessons (status, expires_ms);

-- [Tier 1] Strategist rulings after a breaker trip (12 §6)
CREATE TABLE IF NOT EXISTS rulings (
  ruling_id      TEXT PRIMARY KEY,
  task_id        TEXT NOT NULL,
  subject_ref    TEXT NOT NULL,
  decision       TEXT NOT NULL,
  why            TEXT NOT NULL,
  cost_if_wrong  TEXT NOT NULL,
  created_tick   BIGINT NOT NULL
);

-- [Tier 1] Canary outcomes; Tier 1 rows come from the CI suite and manual verification runs, Tier 2 from the timer
CREATE TABLE IF NOT EXISTS canary_results (
  canary_run_id   TEXT PRIMARY KEY,
  canary_id       TEXT NOT NULL CHECK (canary_id IN ('C1', 'C2', 'C3', 'C4', 'C5', 'C6', 'C7', 'C8')),
  run_mode        TEXT NOT NULL CHECK (run_mode IN ('ci', 'manual', 'scheduled')),
  intent_ref      TEXT NOT NULL,
  expected_layer  TEXT NOT NULL,
  caught_layer    TEXT,
  caught          INTEGER NOT NULL CHECK (caught IN (0, 1)),
  detail_json     TEXT NOT NULL,
  created_ms      BIGINT NOT NULL
);

-- [Tier 1, optional] Narrator captions for Mission Control (last 20 shown)
CREATE TABLE IF NOT EXISTS narrator_log (
  entry_id    TEXT PRIMARY KEY,
  tick        BIGINT NOT NULL,
  severity    TEXT NOT NULL CHECK (severity IN ('info', 'warn', 'alert')),
  caption     TEXT NOT NULL,
  refs_json   TEXT NOT NULL,
  source      TEXT NOT NULL CHECK (source IN ('narrator', 'deterministic')),
  created_ms  BIGINT NOT NULL
);

-- [Tier 2] Design Bureau candidates and twin ranking
CREATE TABLE IF NOT EXISTS candidates (
  candidate_id    TEXT PRIMARY KEY,
  fanout_id       TEXT NOT NULL,
  slice_id        TEXT NOT NULL,
  task_id         TEXT NOT NULL,
  spec_json       TEXT NOT NULL,
  predicted_json  TEXT NOT NULL,
  twin_run_id     TEXT,
  robustness      DOUBLE PRECISION,
  rank_in_fanout  INTEGER,
  status          TEXT NOT NULL CHECK (status IN ('proposed', 'scored', 'shortlisted', 'chosen', 'discarded'))
);

-- [Tier 2] RFP votes and the clamped final ask
CREATE TABLE IF NOT EXISTS bids (
  bid_id           TEXT PRIMARY KEY,
  rfp_id           TEXT NOT NULL,
  votes_json       TEXT NOT NULL,
  median_ask_usd   DOUBLE PRECISION,
  floor_usd        DOUBLE PRECISION NOT NULL,
  final_ask_usd    DOUBLE PRECISION,
  status           TEXT NOT NULL CHECK (status IN ('voting', 'priced', 'fallback_pricer', 'submitted', 'won', 'lost', 'no_bid')),
  created_ms       BIGINT NOT NULL
);

-- [Tier 2] Incident Analyst output (Tier 1 writes lessons directly instead)
CREATE TABLE IF NOT EXISTS postmortems (
  postmortem_id       TEXT PRIMARY KEY,
  task_id             TEXT NOT NULL,
  incident_ref        TEXT NOT NULL,
  root_cause          TEXT NOT NULL,
  evidence_refs_json  TEXT NOT NULL,
  confidence          DOUBLE PRECISION NOT NULL,
  created_ms          BIGINT NOT NULL
);
