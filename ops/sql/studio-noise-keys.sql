-- Read-only. Storage keys of one song's Studio processed versions and of the takes they were made
-- from (their source assets), one per line; nothing else. Run with -At. Changes nothing. (D-174)
with p as (
  select sp.id::text as id
    from studio_projects sp join songs s on s.id = sp.song_id
   where lower(s.title) = lower(:'title')
), pr as (
  select * from assets where kind = 'studio_processed' and meta->>'project_id' in (select id from p)
)
select storage_key from pr
union
select b.storage_key from pr join assets b on b.id = pr.source_asset_id
order by 1;
