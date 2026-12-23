-- Read-only: what OMU still thinks is open or unpriced on RunPod. Changes nothing.
-- Run on the server as admin:  sudo -iu omu psql -d omu -f /srv/omu/ops/sql/gpu-open.sql
-- Before S1 all three lists should be empty or explained (docs/OPS_PREP.md, "2026-11-19").
\pset border 2
\pset null '-'
\echo 'Sessions still open (each one keeps adding to the spend estimate until closed):'
select pod_id, started_at, hourly_rate_usd as usd_per_h,
       round(extract(epoch from now() - started_at) / 3600 * hourly_rate_usd, 2) as usd_so_far
  from gpu_sessions where stopped_at is null order by started_at;
\echo 'Pods never recorded as terminated:'
select pod_id, created_on, notes from gpu_pods where terminated_on is null order by created_on;
\echo 'The last five sessions:'
select pod_id, started_at, stopped_at, stopped_by, cost_usd
  from gpu_sessions order by started_at desc limit 5;
\echo 'The latest reading of the RunPod bill:'
select as_of, credit_start_usd, credit_left_usd, notes
  from spend_reconciliations where provider = 'runpod' order by as_of desc limit 1;
