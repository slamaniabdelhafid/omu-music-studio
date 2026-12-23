-- WRITE. Removes OMU's record of one pod (the gpu_pods row only; sessions are not touched).
-- Only for a pod that "gpu.py pod POD_ID --created ..." added by mistake: pod-look.sql showed no
-- pod row before that command. Undo: run the same gpu.py pod command again.
-- Look first:  sudo -iu omu psql -d omu -v pod=POD_ID -f /srv/omu/ops/sql/pod-look.sql
-- Then:        sudo -iu omu psql -d omu -v pod=POD_ID -f /srv/omu/ops/sql/pod-forget.sql
\set ON_ERROR_STOP on
\pset border 2
\pset null '-'
begin;
\echo 'Removed:'
delete from gpu_pods where pod_id = :'pod' returning pod_id, created_on, terminated_on, notes;
commit;
