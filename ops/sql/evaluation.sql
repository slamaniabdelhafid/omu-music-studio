-- Read-only: the automatic metrics of docs/evaluation-plan.md §3, from what OMU stores. Changes nothing.
-- Run on the server as admin:  sudo -iu omu psql -d omu -f /srv/omu/ops/sql/evaluation.sql
-- Mock runs are included: the "takes_by" column says mock or gpu. gpu_s is the GPU service's own
-- measure of the takes (the model named there is the one OMU asked for, not proof it loaded: D-144).
\pset border 2
\pset null '-'

\echo '1. Per song (current version): length kept, loudness, takes, cost, time'
select s.title,
       sv.version_number                                                     as v,
       g.status,
       (select case when bool_or((c.provider_meta->>'mock')::boolean) then 'mock' else 'gpu' end
          from candidates c where c.generation_id = g.id)                    as takes_by,
       (select count(*) from candidates c where c.generation_id = g.id)      as takes,
       (select round(sum((c.provider_meta->>'gpu_seconds')::numeric), 0)
          from candidates c where c.generation_id = g.id)                    as gpu_s,
       (select round(max(c.overall_score)::numeric, 1)
          from candidates c where c.generation_id = g.id)                    as best_score,
       round(bp.planned_s::numeric, 0)                                       as planned_s,
       round(ma.duration_s::numeric, 0)                                      as master_s,
       round((100 * abs(ma.duration_s - bp.planned_s) / nullif(bp.planned_s, 0))::numeric, 1)
                                                                             as length_off_pct,
       mo.output->'plan'->>'target_lufs'                                     as target_lufs,
       round((mo.output->>'measured_lufs')::numeric, 1)                      as measured_lufs,
       jsonb_array_length(coalesce(bpo.output->'adjustments', '[]'::jsonb))  as rule_fixes,
       (select round(coalesce(sum(so.cost_usd), 0), 4)
          from stage_outputs so where so.generation_id = g.id)               as llm_usd,
       round(extract(epoch from g.finished_at - g.started_at)::numeric, 0)  as wall_s
  from songs s
  join song_versions sv on sv.id = s.current_version_id
  join generations g on g.id = sv.generation_id
  left join stage_outputs bpo on bpo.generation_id = g.id and bpo.stage = 'blueprint'
  left join lateral (select sum((x->>'duration_s')::float) as planned_s
                       from jsonb_array_elements(coalesce(bpo.output->'sections', '[]'::jsonb)) x) bp on true
  left join stage_outputs mo on mo.generation_id = g.id and mo.stage = 'mastering'
  left join assets ma on ma.id = sv.master_asset_id
 order by g.started_at;

\echo '2. Per stage: runs, failures, median and slowest time, LLM cost'
select stage,
       count(*)                                                              as runs,
       count(*) filter (where status::text = 'failed')                       as failed,
       round((percentile_cont(0.5) within group (order by duration_ms) / 1000)::numeric, 1) as median_s,
       round((max(duration_ms) / 1000.0)::numeric, 1)                        as max_s,
       round(coalesce(sum(cost_usd), 0), 4)                                  as llm_usd
  from stage_outputs
 group by stage
 order by min(array_position(array['direction','reference_analysis','sample_analysis','blueprint',
          'generation','critic','selection','mixing','mastering'], stage::text));

\echo '3. Why generations failed'
select coalesce(error_code, '(none)') as error_code, count(*) as n, max(finished_at) as latest
  from generations where status::text = 'failed'
 group by error_code order by n desc;

\echo '4. Critic: spread of scores between the takes of one run (does it tell them apart?)'
select g.id as generation, count(c.id) as takes,
       round(min(c.overall_score)::numeric, 1) as worst,
       round(max(c.overall_score)::numeric, 1) as best,
       round((max(c.overall_score) - min(c.overall_score))::numeric, 1) as spread
  from generations g join candidates c on c.generation_id = g.id
 where c.overall_score is not null
 group by g.id, g.started_at having count(c.id) > 1
 order by g.started_at desc limit 20;

\echo '5. LLM spend outside the pipeline (chat, regeneration router; D-083)'
select task, model, count(*) as calls, round(coalesce(sum(cost_usd), 0), 4) as usd
  from llm_calls group by task, model order by usd desc;
