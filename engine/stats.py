"""Build analytics tables from ingested parquet into data/db/cricket.duckdb.
Format buckets: TEST (Test), FC (MDM), ODI, LISTA (ODM), T20I (T20 international), T20 (T20 club/domestic).
"""
import duckdb, sys
DB = sys.argv[1] if len(sys.argv) > 1 else 'data/db'
c = duckdb.connect(f'{DB}/cricket.duckdb')
c.execute(f"""
create or replace table matches as
select *, case
  when match_type='Test' then 'TEST' when match_type='MDM' then 'FC'
  when match_type='ODI' then 'ODI' when match_type='ODM' then 'LISTA'
  when match_type in ('T20','IT20') and team_type='international' then 'T20I'
  else 'T20' end as fmt,
  cast(date as date) as mdate
from read_parquet(['{DB}/matches.parquet','data/afg/matches.parquet','data/afg2/matches.parquet'], union_by_name=true);
create or replace table match_players as select * from read_parquet(['{DB}/match_players.parquet','data/afg/match_players.parquet','data/afg2/match_players.parquet'], union_by_name=true);
create or replace table deliveries as select * from read_parquet(['{DB}/deliveries.parquet','data/afg/deliveries.parquet','data/afg2/deliveries.parquet'], union_by_name=true) where not super_over;
create or replace table players as
 select p.player_id, any_value(p.player_name) as name, r.name as full_name, r.key_cricinfo
 from match_players p left join read_csv_auto('data/raw/people.csv') r on r.identifier=p.player_id group by all;

-- batting innings
create or replace table bat_inn as
with b as (
 select d.match_id, innings, batting_team team, bowling_team opp, batter_id player_id,
   sum(runs_batter) runs,
   sum(case when wides=0 then 1 else 0 end) balls,
   sum(case when runs_batter=4 then 1 else 0 end) fours,
   sum(case when runs_batter=6 then 1 else 0 end) sixes,
   sum(case when wides=0 and runs_batter=0 and noballs=0 then 1 else 0 end) dots,
   min(ball_seq) first_ball
 from deliveries d group by all),
o as (select match_id, innings, player_out_id player_id, any_value(wicket_kind) kind, any_value(bowler_id) dismissed_by
      from deliveries where player_out_id is not null and wicket_kind not in ('retired hurt','retired not out') group by all
      union all
      select match_id, innings, player2_out_id, any_value(wicket2_kind), null from deliveries where player2_out_id is not null group by all),
fa as (select match_id, innings, player_id, min(fb) fb, min(is_ns) is_ns from (
   select match_id, innings, batter_id player_id, min(ball_seq) fb, 0 is_ns from deliveries group by all
   union all select match_id, innings, non_striker_id, min(ball_seq), 1 from deliveries group by all) group by all),
ord as (select match_id, innings, player_id, row_number() over (partition by match_id, innings order by fb, is_ns) pos from fa)
select b.*, o.kind is not null as out, o.kind dismissal, o.dismissed_by, ord.pos
from b left join o using(match_id, innings, player_id) left join ord using(match_id, innings, player_id);

-- bowling innings (bowler-credited wickets only)
create or replace table bowl_inn as
select match_id, innings, bowling_team team, batting_team opp, bowler_id player_id,
  sum(case when wides=0 and noballs=0 then 1 else 0 end) balls,
  sum(runs_batter + wides + noballs) runs,
  sum(case when wicket_kind in ('bowled','caught','lbw','stumped','caught and bowled','hit wicket') then 1 else 0 end) wkts,
  sum(case when runs_total=0 then 1 else 0 end) dots,
  sum(case when wicket_kind in ('bowled','lbw') then 1 else 0 end) bowled_lbw
from deliveries group by all;

-- fielding
create or replace table field_inn as
select match_id, f.fid player_id, sum(case when wicket_kind in ('caught','caught and bowled') then 1 else 0 end) catches,
  sum(case when wicket_kind='stumped' then 1 else 0 end) stumpings, sum(case when wicket_kind='run out' then 1 else 0 end) runouts
from (select match_id, wicket_kind, unnest(string_split(fielder_ids, ',')) fid from deliveries where fielder_ids is not null and fielder_ids<>'') f
group by all;

-- batter vs bowler (by format)
create or replace table batter_vs_bowler as
select m.fmt, batter_id, bowler_id,
  count(distinct d.match_id) matches,
  sum(case when wides=0 then 1 else 0 end) balls, sum(runs_batter) runs,
  sum(case when player_out_id=batter_id and wicket_kind in ('bowled','caught','lbw','stumped','caught and bowled','hit wicket') then 1 else 0 end) outs,
  sum(case when wides=0 and runs_batter=0 then 1 else 0 end) dots,
  sum(case when runs_batter=4 then 1 else 0 end) fours, sum(case when runs_batter=6 then 1 else 0 end) sixes
from deliveries d join matches m using(match_id) group by all;
""")
for t in ['matches','deliveries','players','bat_inn','bowl_inn','field_inn','batter_vs_bowler']:
    print(t, c.execute(f'select count(*) from {t}').fetchone()[0])
