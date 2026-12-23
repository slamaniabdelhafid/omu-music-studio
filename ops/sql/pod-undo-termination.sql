-- WRITE. Undoes "gpu.py pod POD_ID --terminated ...": the pod is again not terminated and the
-- sessions that command closed (stopped_by = owner_console) are open again, as before.
-- Look first:  sudo -iu omu psql -d omu -v pod=POD_ID -f /srv/omu/ops/sql/pod-look.sql
-- Then:        sudo -iu omu psql -d omu -v pod=POD_ID -f /srv/omu/ops/sql/pod-undo-termination.sql
-- One transaction: if any statement fails, nothing changes. The --note text stays in notes.
-- If pod-look showed NO pod row before the command, also run pod-forget.sql afterwards.
\set ON_ERROR_STOP on
\pset border 2
\pset null '-'
begin;
\echo 'Sessions opened again:'
update gpu_sessions set stopped_at = null, stopped_by = null, cost_usd = null
 where pod_id = :'pod' and stopped_by = 'owner_console'
returning pod_id, started_at, hourly_rate_usd as usd_per_h;
\echo 'Pod no longer terminated:'
update gpu_pods set terminated_on = null where pod_id = :'pod'
returning pod_id, created_on, terminated_on;
commit;
