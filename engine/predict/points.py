"""Dream11-style T20 fantasy points per player per match, from Cricsheet deliveries.

Rules = "classic" Dream11 T20 (the set the user specified). Change RULES to re-score.
  Batting : run +1, four bonus +1, six bonus +2, 30-run +4 / 50 +8 / 100 +16 (highest only), duck -2
  Bowling : wicket (not run out) +25, bowled/LBW bonus +8, 3w +4 / 4w +8 / 5w +16 (highest only), maiden +12
  Fielding: catch +8 (3+ catches +4 once), stumping +12, run out direct +12 (single fielder named) /
            indirect +6 to each fielder when Cricsheet names 2+ fielders
  Economy (min 2 overs): <5 +6, <6 +4, <=7 +2, 10-11 -2, 11-12 -4, >12 -6
  Strike rate (min 10 balls): >170 +6, >150 +4, >=130 +2, 60-70 -2, 50-60 -4, <50 -6
  Playing XI (incl. IPL impact player): +4
Simplifications: duck and SR penalties applied to every player (Dream11 exempts pure bowlers; we have no
official role); substitute fielders get nothing (only listed players are scored); 2nd wicket on one ball ignored.
Output: /tmp/predict/fp.parquet  (male+female, T20I + T20 club, excluding The Hundred and super overs)
"""
import duckdb, os, sys

DB = os.environ.get('CRICKET_DB', 'data/db/cricket.duckdb')
OUT = os.environ.get('PREDICT_DIR', '/tmp/predict')
os.makedirs(OUT, exist_ok=True)

RULES = dict(run=1, four=1, six=2, b30=4, b50=8, b100=16, duck=-2,
             wkt=25, lbw_bowled=8, w3=4, w4=8, w5=16, maiden=12,
             catch=8, catch3=4, stump=12, ro_direct=12, ro_indirect=6, xi=4)

BOWLER_WKTS = "('bowled','caught','lbw','stumped','caught and bowled','hit wicket')"
NOT_OUT_KINDS = "('retired hurt','retired not out')"


def build(con):
    R = RULES
    con.execute("""create or replace temp table tm as
      select m.match_id, m.mdate, m.fmt, m.gender, m.event, m.team_type, n.venue_key,
             n.team1_c, n.team2_c, n.winner_c, n.toss_winner_c, m.toss_decision, m.team1, m.team2, m.result
      from matches m join match_norm n using(match_id)
      where m.fmt in ('T20I','T20') and coalesce(m.event,'') not ilike '%hundred%' and m.overs=20""")
    con.execute("""create or replace temp table d as select d.* from deliveries d join tm using(match_id)
                   where not coalesce(d.super_over,false)""")
    con.execute(f"""create or replace temp table bat as
      select match_id, batter_id player_id, sum(runs_batter) runs, count(*) filter (where wides=0) balls,
             count(*) filter (where runs_batter=4) fours, count(*) filter (where runs_batter=6) sixes
      from d group by all""")
    con.execute(f"""create or replace temp table outs as
      select match_id, player_out_id player_id, max(wicket_kind) kind from d
      where player_out_id is not null and wicket_kind not in {NOT_OUT_KINDS} group by all""")
    con.execute(f"""create or replace temp table bowl as
      select match_id, bowler_id player_id, count(*) filter (where wides=0 and noballs=0) balls,
        sum(runs_batter+wides+noballs) runs,
        count(*) filter (where wicket_kind in {BOWLER_WKTS}) wkts,
        count(*) filter (where wicket_kind in ('bowled','lbw')) bl
      from d group by all""")
    con.execute("""create or replace temp table maid as
      select match_id, bowler_id player_id, count(*) maidens from (
        select match_id, innings, over, bowler_id, count(*) filter (where wides=0 and noballs=0) lb,
               sum(runs_batter+wides+noballs) r, count(distinct bowler_id) over (partition by match_id, innings, over) nb
        from d group by match_id, innings, over, bowler_id) where lb=6 and r=0 group by all""")
    # fielding: caught -> fielder; caught and bowled -> bowler; stumped -> fielder; run out -> fielders
    con.execute("""create or replace temp table fld as
      with w as (select match_id, wicket_kind k, bowler_id, fielder_ids from d where wicket_kind in ('caught','caught and bowled','stumped','run out')),
      e as (select match_id, k, unnest(string_split(case when k='caught and bowled' then bowler_id else fielder_ids end, ',')) pid,
                   len(string_split(fielder_ids, ',')) nf from w where (k='caught and bowled') or coalesce(fielder_ids,'')<>'')
      select match_id, pid player_id,
        count(*) filter (where k in ('caught','caught and bowled')) catches,
        count(*) filter (where k='stumped') stumpings,
        count(*) filter (where k='run out' and nf=1) ro_direct,
        count(*) filter (where k='run out' and nf>1) ro_indirect
      from e group by all""")
    con.execute(f"""create or replace temp table fp as
      select tm.match_id, tm.mdate, tm.fmt, tm.gender, tm.event, tm.team_type, tm.venue_key,
        mp.team team_raw, case when mp.team=tm.team1 then tm.team1_c else tm.team2_c end team,
        case when mp.team=tm.team1 then tm.team2_c else tm.team1_c end opp,
        mp.player_id, mp.order_listed,
        coalesce(b.runs,0) runs, coalesce(b.balls,0) balls_faced, coalesce(b.fours,0) fours, coalesce(b.sixes,0) sixes,
        b.player_id is not null batted, o.kind is not null dismissed,
        coalesce(w.balls,0) balls_bowled, coalesce(w.runs,0) runs_conceded, coalesce(w.wkts,0) wkts, coalesce(w.bl,0) bowled_lbw,
        coalesce(mm.maidens,0) maidens,
        coalesce(f.catches,0) catches, coalesce(f.stumpings,0) stumpings, coalesce(f.ro_direct,0) ro_direct, coalesce(f.ro_indirect,0) ro_indirect
      from tm join match_players mp using(match_id)
      left join bat b on b.match_id=tm.match_id and b.player_id=mp.player_id
      left join outs o on o.match_id=tm.match_id and o.player_id=mp.player_id
      left join bowl w on w.match_id=tm.match_id and w.player_id=mp.player_id
      left join maid mm on mm.match_id=tm.match_id and mm.player_id=mp.player_id
      left join fld f on f.match_id=tm.match_id and f.player_id=mp.player_id""")
    con.execute(f"""create or replace temp table fp2 as select *,
      runs*{R['run']} + fours*{R['four']} + sixes*{R['six']}
       + case when runs>=100 then {R['b100']} when runs>=50 then {R['b50']} when runs>=30 then {R['b30']} else 0 end
       + case when dismissed and runs=0 then {R['duck']} else 0 end
       + case when balls_faced>=10 then (case when 100.0*runs/balls_faced>170 then 6 when 100.0*runs/balls_faced>150 then 4
              when 100.0*runs/balls_faced>=130 then 2 when 100.0*runs/balls_faced<50 then -6 when 100.0*runs/balls_faced<60 then -4
              when 100.0*runs/balls_faced<=70 then -2 else 0 end) else 0 end  pts_bat,
      wkts*{R['wkt']} + bowled_lbw*{R['lbw_bowled']}
       + case when wkts>=5 then {R['w5']} when wkts>=4 then {R['w4']} when wkts>=3 then {R['w3']} else 0 end
       + maidens*{R['maiden']}
       + case when balls_bowled>=12 then (case when 6.0*runs_conceded/balls_bowled<5 then 6 when 6.0*runs_conceded/balls_bowled<6 then 4
              when 6.0*runs_conceded/balls_bowled<=7 then 2 when 6.0*runs_conceded/balls_bowled>12 then -6
              when 6.0*runs_conceded/balls_bowled>11 then -4 when 6.0*runs_conceded/balls_bowled>=10 then -2 else 0 end) else 0 end pts_bowl,
      catches*{R['catch']} + case when catches>=3 then {R['catch3']} else 0 end + stumpings*{R['stump']}
       + ro_direct*{R['ro_direct']} + ro_indirect*{R['ro_indirect']} pts_field
      from fp""")
    con.execute(f"create or replace temp table fp3 as select *, pts_bat+pts_bowl+pts_field+{R['xi']} pts from fp2")
    # match-level context (venue/first-innings totals/toss) for features
    con.execute("""create or replace temp table inn as
      select match_id, innings, any_value(batting_team) bt, sum(runs_total) total,
             count(*) filter (where player_out_id is not null and wicket_kind not in ('retired hurt','retired not out')) wk
      from d group by all""")
    con.execute(f"""create or replace temp table ctx as
      select tm.*, i1.bt bat_first_raw, i1.total inn1_total, i2.total inn2_total
      from tm left join inn i1 on i1.match_id=tm.match_id and i1.innings=1
              left join inn i2 on i2.match_id=tm.match_id and i2.innings=2""")
    con.execute(f"copy fp3 to '{OUT}/fp.parquet' (format parquet)")
    con.execute(f"copy ctx to '{OUT}/ctx.parquet' (format parquet)")
    # deliveries slim for matchup features (T20 only)
    con.execute(f"""copy (select d.match_id, tm.mdate, tm.gender, d.batter_id, d.bowler_id,
        (wides=0)::int ball, runs_batter runs,
        (player_out_id=batter_id and wicket_kind in {BOWLER_WKTS})::int out,
        (wicket_kind in {BOWLER_WKTS})::int bwk, over
      from d join tm using(match_id)) to '{OUT}/dl.parquet' (format parquet)""")
    print(con.execute(f"select gender, count(*), count(distinct match_id), avg(pts), quantile_cont(pts,[.5,.75,.9]) from '{OUT}/fp.parquet' group by 1").fetchall())


# ------------------------------------------------------------------ one-day (ODI + List-A) and multi-day (Test + first-class)
# Dream11's current OD and Test tables (dream11.com/cricket/fantasy/points-system, checked 18 Dec 2026). Batting and bowling
# bonuses are per innings (a Test player can score two 50-bonuses); fielding is per match.
FMT_RULES = {
    'OD': dict(fmts="('ODI','LISTA')", overs_ok="m.overs between 40 and 50", duck=-3, wkt=30, maiden=4, dot_per=3,
               hauls=[(6, 12), (5, 8), (4, 4)], catch3=4, econ_min=30, sr_min=20,
               econ="case when e<2.5 then 6 when e<3.5 then 4 when e<=4.5 then 2 when e>9 then -6 when e>8 then -4 when e>=7 then -2 else 0 end",
               sr="case when s>140 then 6 when s>120 then 4 when s>=100 then 2 when s<30 then -6 when s<40 then -4 when s<=50 then -2 else 0 end"),
    'MD': dict(fmts="('TEST','FC')", overs_ok="true", duck=-4, wkt=20, maiden=0, dot_per=0,
               hauls=[(6, 12), (5, 8), (4, 4)], catch3=0, econ_min=None, sr_min=None, econ=None, sr=None),
}
MILESTONES = "case when runs>=150 then 24 when runs>=125 then 20 when runs>=100 then 16 when runs>=75 then 12 when runs>=50 then 8 when runs>=25 then 4 else 0 end"


def build_fmt(con, fg):
    R = FMT_RULES[fg]
    con.execute(f"""create or replace temp table tm as
      select m.match_id, m.mdate, m.fmt, m.gender, m.event, m.team_type, n.venue_key,
             n.team1_c, n.team2_c, n.winner_c, n.toss_winner_c, m.toss_decision, m.team1, m.team2, m.result
      from matches m join match_norm n using(match_id) where m.fmt in {R['fmts']} and {R['overs_ok']}""")
    con.execute("create or replace temp table d as select d.* from deliveries d join tm using(match_id) where not coalesce(d.super_over,false)")
    con.execute("""create or replace temp table bati as
      select match_id, innings, batter_id player_id, sum(runs_batter) runs, count(*) filter (where wides=0) balls,
             count(*) filter (where runs_batter=4) fours, count(*) filter (where runs_batter=6) sixes from d group by all""")
    con.execute(f"""create or replace temp table outi as select match_id, innings, player_out_id player_id, max(wicket_kind) kind from d
      where player_out_id is not null and wicket_kind not in {NOT_OUT_KINDS} group by all""")
    con.execute(f"""create or replace temp table bowli as
      select match_id, innings, bowler_id player_id, count(*) filter (where wides=0 and noballs=0) balls,
        sum(runs_batter+wides+noballs) runs, count(*) filter (where wicket_kind in {BOWLER_WKTS}) wkts,
        count(*) filter (where wicket_kind in ('bowled','lbw')) bl,
        count(*) filter (where wides=0 and noballs=0 and runs_total=0) dots from d group by all""")
    con.execute("""create or replace temp table maidi as
      select match_id, innings, bowler_id player_id, count(*) maidens from (
        select match_id, innings, over, bowler_id, count(*) filter (where wides=0 and noballs=0) lb, sum(runs_batter+wides+noballs) r
        from d group by match_id, innings, over, bowler_id) where lb=6 and r=0 group by all""")
    sr = f"case when balls>={R['sr_min']} then (select {R['sr']} from (select 100.0*runs/balls s)) else 0 end" if R['sr'] else "0"
    haul = 'case ' + ' '.join(f"when wkts>={k} then {v}" for k, v in R['hauls']) + ' else 0 end'
    econ = f"case when balls>={R['econ_min']} then (select {R['econ']} from (select 6.0*runs/balls e)) else 0 end" if R['econ'] else "0"
    dots = f"floor(dots/{R['dot_per']})" if R['dot_per'] else "0"
    con.execute(f"""create or replace temp table bat_pts as select b.*, o.kind is not null dismissed,
        runs + 4*fours + 6*sixes + {MILESTONES} + case when o.kind is not null and runs=0 then {R['duck']} else 0 end + {sr} p
      from bati b left join outi o using(match_id, innings, player_id)""")
    con.execute(f"""create or replace temp table bowl_pts as select w.*, coalesce(mm.maidens,0) maidens,
        wkts*{R['wkt']} + bl*8 + {haul} + coalesce(mm.maidens,0)*{R['maiden']} + {dots} + {econ} p
      from bowli w left join maidi mm using(match_id, innings, player_id)""")
    con.execute("""create or replace temp table bat as select match_id, player_id, sum(runs) runs, sum(balls) balls, sum(fours) fours,
        sum(sixes) sixes, bool_or(dismissed) dismissed, sum(p) pts_bat, count(*) n_inn from bat_pts group by all""")
    con.execute("""create or replace temp table bowl as select match_id, player_id, sum(balls) balls, sum(runs) runs, sum(wkts) wkts,
        sum(bl) bl, sum(maidens) maidens, sum(p) pts_bowl from bowl_pts group by all""")
    con.execute("""create or replace temp table fld as
      with w as (select match_id, wicket_kind k, bowler_id, fielder_ids from d where wicket_kind in ('caught','caught and bowled','stumped','run out')),
      e as (select match_id, k, unnest(string_split(case when k='caught and bowled' then bowler_id else fielder_ids end, ',')) pid,
                   len(string_split(fielder_ids, ',')) nf from w where (k='caught and bowled') or coalesce(fielder_ids,'')<>'')
      select match_id, pid player_id, count(*) filter (where k in ('caught','caught and bowled')) catches,
        count(*) filter (where k='stumped') stumpings, count(*) filter (where k='run out' and nf=1) ro_direct,
        count(*) filter (where k='run out' and nf>1) ro_indirect from e group by all""")
    con.execute(f"""create or replace temp table fp3 as
      select tm.match_id, tm.mdate, tm.fmt, tm.gender, tm.event, tm.team_type, tm.venue_key,
        mp.team team_raw, case when mp.team=tm.team1 then tm.team1_c else tm.team2_c end team,
        case when mp.team=tm.team1 then tm.team2_c else tm.team1_c end opp, mp.player_id, mp.order_listed,
        coalesce(b.runs,0) runs, coalesce(b.balls,0) balls_faced, coalesce(b.fours,0) fours, coalesce(b.sixes,0) sixes,
        b.player_id is not null batted, coalesce(b.dismissed,false) dismissed,
        coalesce(w.balls,0) balls_bowled, coalesce(w.runs,0) runs_conceded, coalesce(w.wkts,0) wkts, coalesce(w.bl,0) bowled_lbw,
        coalesce(w.maidens,0) maidens, coalesce(f.catches,0) catches, coalesce(f.stumpings,0) stumpings,
        coalesce(f.ro_direct,0) ro_direct, coalesce(f.ro_indirect,0) ro_indirect,
        coalesce(b.pts_bat,0)::double pts_bat, coalesce(w.pts_bowl,0)::double pts_bowl,
        (coalesce(f.catches,0)*8 + case when coalesce(f.catches,0)>=3 then {R['catch3']} else 0 end + coalesce(f.stumpings,0)*12
          + coalesce(f.ro_direct,0)*12 + coalesce(f.ro_indirect,0)*6)::double pts_field
      from tm join match_players mp using(match_id)
      left join bat b on b.match_id=tm.match_id and b.player_id=mp.player_id
      left join bowl w on w.match_id=tm.match_id and w.player_id=mp.player_id
      left join fld f on f.match_id=tm.match_id and f.player_id=mp.player_id""")
    con.execute("create or replace temp table fp4 as select *, pts_bat+pts_bowl+pts_field+4 pts from fp3")
    con.execute("""create or replace temp table inn as select match_id, innings, any_value(batting_team) bt, sum(runs_total) total from d group by all""")
    con.execute("""create or replace temp table ctx as select tm.*, i1.bt bat_first_raw, i1.total inn1_total, i2.total inn2_total
      from tm left join inn i1 on i1.match_id=tm.match_id and i1.innings=1 left join inn i2 on i2.match_id=tm.match_id and i2.innings=2""")
    con.execute(f"copy fp4 to '{OUT}/fp.parquet' (format parquet)")
    con.execute(f"copy ctx to '{OUT}/ctx.parquet' (format parquet)")
    con.execute(f"""copy (select d.match_id, tm.mdate, tm.gender, d.batter_id, d.bowler_id, (wides=0)::int ball, runs_batter runs,
        (player_out_id=batter_id and wicket_kind in {BOWLER_WKTS})::int out, (wicket_kind in {BOWLER_WKTS})::int bwk, over
      from d join tm using(match_id)) to '{OUT}/dl.parquet' (format parquet)""")
    print(con.execute(f"select gender, count(*), count(distinct match_id), avg(pts), quantile_cont(pts,[.5,.75,.9]) from '{OUT}/fp.parquet' group by 1").fetchall())


if __name__ == '__main__':
    con = duckdb.connect(DB, read_only=True)
    fg = os.environ.get('PFMT', 'T20')
    build(con) if fg == 'T20' else build_fmt(con, fg)
