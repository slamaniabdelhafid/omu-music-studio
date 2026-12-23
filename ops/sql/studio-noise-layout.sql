-- Read-only. One song's Studio project document(s) (tracks, clips, which version is active, the
-- intensity), one JSON per line. Run with -At. Changes nothing. (D-174)
select sp.data
  from studio_projects sp join songs s on s.id = sp.song_id
 where lower(s.title) = lower(:'title')
 order by sp.created_at;
