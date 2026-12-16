"""Player-vs-player matchup tables (run after stats.py, normalise.py, styles.py).
fmt_group: T20 (T20I+T20), ODI (ODI+LISTA), TEST (TEST+FC). gender kept separate.
Tables:
  pvp(batter_id, bowler_id, gender, fmt_group, phase, balls, runs, outs, dots, fours, sixes, w_balls, w_runs, w_outs, last_date)
     phase = 'ALL' | 'PP' | 'MID' | 'DEATH' (T20 only; overs 1-6 / 7-15 / 16-20)
     w_* = recency weighted (half-life 730 days from today)
  bat_vs_type(batter_id, gender, fmt_group, phase, bowl_group, balls, runs, outs, ..weighted)
     bowl_group = pace_right | pace_left | off_spin | leg_spin | left_arm_orthodox | left_wrist_spin | unknown
  pvp_model: pvp ALL/phase rows + shrunk estimates blended toward batter-vs-type, then batter overall:
     est_sr, est_avg, est_out_pct, confidence (High >=60 balls, Medium 24-59, Low <24)
"""
import duckdb
c = duckdb.connect('data/db/cricket.duckdb')
c.execute("create or replace temp view sty as select * from 'data/static/player_styles.parquet'")
c.execute("""create or replace temp table b as
select d.batter_id, d.bowler_id, m.gender,
  case when m.fmt in ('T20I','T20') then 'T20' when m.fmt in ('ODI','LISTA') then 'ODI' else 'TEST' end fmt_group,
  case when m.fmt in ('T20I','T20') then case when d.over<6 then 'PP' when d.over<15 then 'MID' else 'DEATH' end end phase,
  m.mdate,
  case when d.wides>0 then 0 else 1 end ball,
  d.runs_batter runs,
  case when d.player_out_id=d.batter_id and d.wicket_kind not in ('run out','retired hurt','retired out','obstructing the field','retired not out') then 1 else 0 end out,
  case when d.wides=0 and d.noballs=0 and d.runs_batter=0 then 1 else 0 end dot,
  case when d.runs_batter=4 then 1 else 0 end four, case when d.runs_batter=6 then 1 else 0 end six,
  pow(0.5, date_diff('day', m.mdate, current_date)/730.0) w
from deliveries d join matches m using(match_id)""")
agg = """count(*) filter (where ball=1) balls, sum(runs) runs, sum(out) outs, sum(dot) dots, sum(four) fours, sum(six) sixes,
  sum(w*ball) w_balls, sum(w*runs) w_runs, sum(w*out) w_outs, max(mdate) last_date"""
c.execute(f"""create or replace table pvp as
select batter_id, bowler_id, gender, fmt_group, 'ALL' phase, {agg} from b group by all
union all
select batter_id, bowler_id, gender, fmt_group, phase, {agg} from b where phase is not null group by all""")
c.execute(f"""create or replace temp table bt as select b.*,
  coalesce(case when s.bowl_type='pace' then 'pace_'||coalesce(s.bowl_arm,'right') else s.bowl_type end, 'unknown') bowl_group
from b left join sty s on s.player_id=b.bowler_id""")
c.execute(f"""create or replace table bat_vs_type as
select batter_id, gender, fmt_group, 'ALL' phase, bowl_group, {agg} from bt group by all
union all select batter_id, gender, fmt_group, phase, bowl_group, {agg} from bt where phase is not null group by all""")
c.execute(f"""create or replace temp table bat_all as
select batter_id, gender, fmt_group, phase, sum(balls) balls, sum(runs) runs, sum(outs) outs, sum(w_balls) w_balls, sum(w_runs) w_runs, sum(w_outs) w_outs
from bat_vs_type group by all""")
# shrinkage: prior strength K_RUNS balls for scoring rate, K_OUT balls for dismissal rate
c.execute("""create or replace table pvp_model as
with p as (select pvp.*, coalesce(s.bowl_type,'unknown') bt, coalesce(case when s.bowl_type='pace' then 'pace_'||coalesce(s.bowl_arm,'right') else s.bowl_type end,'unknown') bowl_group
           from pvp left join sty s on s.player_id=pvp.bowler_id),
pr as (select p.*,
  -- batter vs this bowler type, itself shrunk toward batter overall
  (t.w_runs + 30*(a.w_runs+1)/(a.w_balls+1)) / (t.w_balls+30) prior_rpb,
  (t.w_outs + 60*(a.w_outs+0.05)/(a.w_balls+1)) / (t.w_balls+60) prior_opb
  from p
  left join bat_vs_type t on t.batter_id=p.batter_id and t.gender=p.gender and t.fmt_group=p.fmt_group and t.phase=p.phase and t.bowl_group=p.bowl_group
  left join bat_all a on a.batter_id=p.batter_id and a.gender=p.gender and a.fmt_group=p.fmt_group and a.phase=p.phase)
select batter_id, bowler_id, gender, fmt_group, phase, bowl_group, balls, runs, outs, dots, fours, sixes, last_date,
  round(100.0*runs/nullif(balls,0),1) raw_sr,
  round(100.0*(w_runs + 30*prior_rpb)/(w_balls+30),1) est_sr,
  round(100.0*(w_outs + 60*prior_opb)/(w_balls+60),2) est_out_pct,
  round(((w_runs + 30*prior_rpb)/(w_balls+30)) / nullif((w_outs + 60*prior_opb)/(w_balls+60),0),1) est_avg,
  case when balls>=60 then 'High' when balls>=24 then 'Medium' else 'Low' end confidence
from pr""")
for t in ['pvp', 'bat_vs_type', 'pvp_model']:
    print(t, c.execute(f"select count(*) from {t}").fetchone()[0])
