-- Read-only, every song: each Studio processed version, the raw take's noise floor stored with it,
-- and an ESTIMATE of how far the loudness step lifted it (D-174: before the fix, AI Mix, AI Master
-- and Enhance raised the whole take, gaps included, by up to +24 dB). Changes nothing.
-- Run on the server as admin:  sudo -iu omu psql -d omu -f - < studio-noise-floors.sql
-- The estimate: target minus the raw take's loudness, clamped to +-24 dB, where the target is the
-- instrumental's loudness + the mix's level (AI Mix), the instrumental's loudness clamped to
-- -16..-9 LUFS or -14 (AI Master), -16 (Enhance). The real lift also depends on the compressor.
-- Clean has no loudness step: no estimate ('-'), as for any other button.
\pset border 2
\pset null '-'
with v as (
  select s.title, a.created_at, a.meta->>'operation' as op, a.meta->>'label' as label,
         (a.meta->'vocal'->>'noise_floor_db')::float as raw_floor,
         (a.meta->'vocal'->>'lufs')::float as raw_lufs,
         (a.meta->'instrumental'->>'lufs')::float as inst_lufs,
         coalesce((a.meta->'params'->>'level_vs_instrumental_db')::float, 1.0) as level
    from assets a
    join studio_projects sp on sp.id::text = a.meta->>'project_id'
    join songs s on s.id = sp.song_id
   where a.kind = 'studio_processed'
), t as (
  select *, case op
              when 'ai_mix' then coalesce(inst_lufs + level, -16.0)
              when 'ai_master' then coalesce(greatest(least(inst_lufs, -9.0), -16.0), -14.0)
              when 'enhance' then -16.0
            end as target
    from v
)
-- GREATEST and LEAST skip a NULL, so the lift is clamped only where there is a target.
, l as (
  select *, case when target is not null and raw_lufs is not null
                 then greatest(least(target - raw_lufs, 24.0), -24.0) end as lift
    from t
)
select title, to_char(created_at, 'YYYY-MM-DD HH24:MI') as made, op, label,
       round(raw_floor::numeric, 1) as raw_floor_db,
       round(lift::numeric, 1) as est_lift_db,
       round((raw_floor + lift)::numeric, 1) as est_floor_after_db,
       case when raw_floor + lift > -60 then 'likely audible' else '' end as noise
  from l
 order by title, created_at;
