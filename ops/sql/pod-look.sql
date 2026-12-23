-- Read-only: one pod and its sessions, as OMU has them. Changes nothing.
-- Run it BEFORE and AFTER recording a pod (gpu.py pod ...), and before any undo below.
-- Server window:  sudo -iu omu psql -d omu -v pod=POD_ID -f /srv/omu/ops/sql/pod-look.sql
\set ON_ERROR_STOP on
\pset border 2
\pset null '-'
\echo 'The pod (no row = OMU never recorded it):'
select pod_id, created_on, terminated_on, notes from gpu_pods where pod_id = :'pod';
\echo 'Its sessions (stopped_at "-" = still open and still adding to the spend estimate):'
select started_at, stopped_at, stopped_by, hourly_rate_usd as usd_per_h, cost_usd
  from gpu_sessions where pod_id = :'pod' order by started_at;
