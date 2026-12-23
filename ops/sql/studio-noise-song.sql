-- Read-only. The song (exact title, any case) whose Studio takes `studio-noise-copy.sh` copies:
-- its Studio projects and how many processed versions they have. Changes nothing.
-- psql -v title='Pluie en ville' -f studio-noise-song.sql   (D-174)
\pset border 2
select s.id as song_id, s.title, count(distinct sp.id) as studio_projects,
       count(a.id) as processed_versions
  from songs s
  left join studio_projects sp on sp.song_id = s.id
  left join assets a on a.kind = 'studio_processed' and a.meta->>'project_id' = sp.id::text
 where lower(s.title) = lower(:'title')
 group by s.id, s.title
 order by s.title;
