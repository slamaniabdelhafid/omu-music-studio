-- WRITE. Undoes the last "gpu.py reconcile ...": removes the newest RunPod bill reading.
-- Look first (its last list is that reading):
--              sudo -iu omu psql -d omu -f /srv/omu/ops/sql/gpu-open.sql
-- Then:        sudo -iu omu psql -d omu -f /srv/omu/ops/sql/reconcile-undo-last.sql
-- Undo of this undo: run the same gpu.py reconcile command again.
\set ON_ERROR_STOP on
\pset border 2
\pset null '-'
begin;
\echo 'Removed:'
delete from spend_reconciliations
 where id = (select id from spend_reconciliations where provider = 'runpod'
              order by as_of desc, created_at desc limit 1)
returning as_of, credit_start_usd, credit_left_usd, notes;
commit;
