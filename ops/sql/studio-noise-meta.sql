-- Read-only. One song's Studio processed versions as CSV: what made each one and the raw take's
-- measurements stored with it (no keys, no secrets). Changes nothing. (D-174)
copy (
  with p as (
    select sp.id::text as id
      from studio_projects sp join songs s on s.id = sp.song_id
     where lower(s.title) = lower(:'title')
  )
  select a.id, a.source_asset_id, a.created_at, a.meta->>'operation' as operation,
         a.meta->>'label' as label, a.meta->>'ai' as ai,
         a.meta->'vocal'->>'noise_floor_db' as raw_noise_floor_db,
         a.meta->'vocal'->>'peak_db' as raw_peak_db, a.meta->'vocal'->>'lufs' as raw_lufs,
         a.meta->'instrumental'->>'lufs' as instrumental_lufs,
         a.meta->'params' as params, a.meta->'chain' as chain,
         a.storage_key, src.storage_key as source_storage_key
    from assets a left join assets src on src.id = a.source_asset_id
   where a.kind = 'studio_processed' and a.meta->>'project_id' in (select id from p)
   order by a.created_at
) to stdout with csv header;
