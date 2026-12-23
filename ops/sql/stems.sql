-- Read-only: real vs mock stems per song (current version only). Changes nothing.
-- Run on the server as admin:  sudo -iu omu psql -d omu -f /srv/omu/ops/sql/stems.sql
-- How to read it: DEPLOYMENT.md, "Read-only check of real vs mock stems".
\pset border 2
\pset null '-'
select s.title,
       sv.version_number                                                 as version,
       count(a.id)                                                       as stems,
       count(a.id) filter (where a.meta->>'separator' = 'demucs')        as demucs,
       count(a.id) filter (where a.meta->>'separator' = 'mock')          as mock,
       count(a.id) filter (where a.meta->>'separator' is null)           as unlabelled,
       coalesce(bool_or(a.meta->>'origin' = 'stem_batch'), false)        as from_batch,
       exists (select 1
                 from gpu_sessions gs
                where g.started_at < coalesce(gs.stopped_at, now())
                  and coalesce(g.finished_at, now()) > gs.started_at)    as made_during_gpu_session
  from songs s
  join song_versions sv on sv.id = s.current_version_id
  join generations g on g.id = sv.generation_id
  left join stage_outputs so on so.generation_id = g.id and so.stage = 'mixing'
  left join lateral jsonb_each_text(so.output->'stem_asset_ids') st(name, asset_id) on true
  left join assets a on a.id = st.asset_id::uuid
 group by s.title, sv.version_number, g.started_at, g.finished_at
 order by s.title;
