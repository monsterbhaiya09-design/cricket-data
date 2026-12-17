"""Export a compact offline SQLite DB (app.db) for the mobile app.
Run after matchups.py:  python engine/export_app.py [duckdb_path] [out_path] [styles_parquet]
Defaults: data/db/cricket.duckdb  ->  data/db/app.db
Players are keyed by an integer `pid` (surrogate for the Cricsheet player_id, which is also stored).
Tables: meta, players, scorecard (per match JSON: innings list {i,t,b,w,f,x,tot,dnb}), bat_career, bowl_career, teams, h2h, venues, venue_stats, venue_top, matches, pvp, bowl_top, bat_type
"""
import duckdb, sqlite3, os, sys, time, re, json, zlib

DB = sys.argv[1] if len(sys.argv) > 1 else 'data/db/cricket.duckdb'
OUT = sys.argv[2] if len(sys.argv) > 2 else 'data/db/app.db'
STY = sys.argv[3] if len(sys.argv) > 3 else 'data/static/player_styles.parquet'
t0 = time.time()
c = duckdb.connect(DB, read_only=True)
c.execute(f"create temp view sty as select * from read_parquet('{STY}')")
TEAM_ALIAS = {'Delhi Daredevils': 'Delhi Capitals', 'Kings XI Punjab': 'Punjab Kings',
              'Royal Challengers Bangalore': 'Royal Challengers Bengaluru', 'Rising Pune Supergiants': 'Rising Pune Supergiant'}
alias_sql = "case " + " ".join(f"when {{c}}='{k}' then '{v}'" for k, v in TEAM_ALIAS.items()) + " else {c} end"
def ta(col): return alias_sql.replace('{c}', col)

# competition label: international -> 'International'; club -> event with sponsor noise removed
COMP_RULES = [(r'.*\bt20 blast\b.*|^vitality blast.*', 'T20 Blast'),
              (r'.*county championship.*', 'County Championship'),
              (r'.*one-day cup.*', 'One-Day Cup')]
events = [r[0] for r in c.execute("select distinct event from matches where event is not null").fetchall()]
def comp(e):
    for pat, lab in COMP_RULES:
        if re.match(pat, e, re.I): return lab
    return e
c.execute("create temp table evmap(event varchar, comp varchar)")
c.executemany("insert into evmap values (?,?)", [(e, comp(e)) for e in events])

# base match view with canonical names
c.execute(f"""create temp table m as
select m.match_id, m.mdate, m.fmt, m.gender, m.team_type, m.event, m.overs, m.result, m.method,
  m.win_by_runs, m.win_by_wickets, m.player_of_match, m.toss_decision,
  n.venue_key, n.team1_c team1, n.team2_c team2, n.winner_c winner, n.toss_winner_c toss_winner,
  case when m.team_type='international' then 'International' else coalesce(e.comp, m.event, 'Other') end comp,
  m.team1 team1_raw, m.team2 team2_raw
from matches m join match_norm n using(match_id) left join evmap e on e.event=m.event""")

# ---------- players ----------
c.execute(f"""create temp table pm as
select mp.player_id, m.fmt, m.gender, m.team_type, m.mdate, {ta('mp.team')} team, m.match_id, m.event
from match_players mp join m using(match_id)""")
c.execute("""create temp table pl as
with intl as (select player_id, team, count(*) n from pm where team_type='international' group by all),
     clubs as (select player_id, team, count(*) n, max(mdate) last from pm where team_type='club' group by all),
     tot as (select player_id, count(distinct match_id) matches, max(mdate) last_date, any_value(gender) gender from pm group by all)
select t.player_id, coalesce(nullif(trim(regexp_replace(replace(s.source,'wikipedia:',''), '\\s*\\(.*\\)$', '')),''), p.full_name, p.name) name, p.name short_name, t.gender, t.matches, t.last_date,
  (select arg_max(team, n) from intl i where i.player_id=t.player_id) country,
  (select string_agg(team, ', ' order by last desc) from (select * from clubs cl where cl.player_id=t.player_id order by last desc limit 4)) teams,
  s.bat_hand, s.bowl_style_raw bowl_style, s.bowl_type,
  case when s.bowl_type='pace' then 'pace_'||coalesce(s.bowl_arm,'right') else s.bowl_type end bowl_group
from tot t left join players p using(player_id) left join sty s using(player_id)""")
c.execute("create temp table pid as select player_id, row_number() over (order by matches desc, player_id) pid from pl")

# ---------- batting career per fmt (+ IPL) ----------
c.execute("""create temp table bi as
select b.*, m.fmt, m.mdate, m.event, m.gender, m.team_type from bat_inn b join m using(match_id)""")
c.execute("""create temp table bo as
select b.*, m.fmt, m.mdate, m.event from bowl_inn b join m using(match_id)""")
def fmt_union(tbl):
    return f"select *, fmt f from {tbl} union all select *, 'IPL' f from {tbl} where event='Indian Premier League'"
c.execute("""create temp table mcount as
select player_id, f, count(distinct match_id) mat from (select player_id, match_id, fmt f from pm
 union all select player_id, match_id, 'IPL' from pm where event='Indian Premier League') group by all""")
bat_rows = c.execute(f"""
with b as ({fmt_union('bi')}),
agg as (select player_id, f, count(*) inns, sum(case when out then 0 else 1 end) no, sum(runs) runs, sum(balls) balls,
  max(runs) hs, sum(case when runs>=100 then 1 else 0 end) h100, sum(case when runs>=50 and runs<100 then 1 else 0 end) h50,
  sum(fours) fours, sum(sixes) sixes, sum(case when runs=0 and out then 1 else 0 end) ducks
  from b group by all),
hs as (select player_id, f, arg_max(case when out then cast(runs as varchar) else runs||'*' end, runs*2 + case when out then 0 else 1 end) hs_txt from b group by all),
form as (select player_id, f, list([runs::int, balls::int, case when out then 1 else 0 end] order by mdate desc, match_id desc)[1:10] fl from b group by all)
select pid.pid, a.f, coalesce(mc.mat,0), a.inns, a.no, a.runs, a.balls, hs.hs_txt, a.h100, a.h50, a.fours, a.sixes, a.ducks, form.fl
from agg a join pid using(player_id) join hs using(player_id,f) join form using(player_id,f) left join mcount mc using(player_id,f)
""").fetchall()
bowl_rows = c.execute(f"""
with b as ({fmt_union('bo')}),
agg as (select player_id, f, count(*) inns, sum(balls) balls, sum(runs) runs, sum(wkts) wkts, sum(dots) dots,
  sum(case when wkts>=4 and wkts<5 then 1 else 0 end) w4, sum(case when wkts>=5 then 1 else 0 end) w5,
  arg_max(wkts||'/'||runs, wkts*10000 - runs) best from b group by all),
form as (select player_id, f, list([wkts::int, runs::int, balls::int] order by mdate desc, match_id desc)[1:10] fl from b group by all)
select pid.pid, a.f, coalesce(mc.mat,0), a.inns, a.balls, a.runs, a.wkts, a.dots, a.best, a.w4, a.w5, form.fl
from agg a join pid using(player_id) join form using(player_id,f) left join mcount mc using(player_id,f)
where a.balls>0""").fetchall()
fld = dict(((r[0], r[1]), r[2]) for r in c.execute("""
select pid.pid, x.f, sum(catches+stumpings) from (select fi.*, m.fmt f from field_inn fi join m using(match_id)
 union all select fi.*, 'IPL' from field_inn fi join m using(match_id) where m.event='Indian Premier League') x join pid using(player_id) group by all""").fetchall())

# ---------- matches with innings scores ----------
inn = c.execute(f"""
select d.match_id, d.innings, {ta('any_value(d.batting_team)')} team, sum(d.runs_total) r,
  count(*) filter (where d.player_out_id is not null and coalesce(d.wicket_kind,'') not in ('retired hurt','retired not out'))
   + count(*) filter (where d.player2_out_id is not null) w,
  count(*) filter (where d.wides=0 and d.noballs=0) lb
from deliveries d group by 1,2 order by 1,2""").fetchall()
inns_by = {}
for mid, i, team, r, w, lb in inn:
    inns_by.setdefault(mid, []).append((i, team, int(r), int(w), int(lb)))
def ov(lb): return f"{lb//6}.{lb%6}" if lb % 6 else f"{lb//6}"
mrows = c.execute("""select m.match_id, m.mdate::varchar, m.fmt, m.gender, m.comp, m.event, coalesce(v.venue_name,'Unknown'), v.city, m.team1, m.team2,
  m.winner, m.result, m.win_by_runs, m.win_by_wickets, m.method, pom.name, m.venue_key, m.toss_winner, m.toss_decision
from m left join venues v using(venue_key) left join pl pom on pom.player_id=m.player_of_match order by m.mdate desc""").fetchall()

# ---------- venue records ----------
# first/second innings totals per match (limited-overs only for avg/chase)
c.execute(f"""create temp table it as
select d.match_id, d.innings, {ta('any_value(d.batting_team)')} team, sum(d.runs_total) r from deliveries d group by 1,2""")
venue_rows = c.execute("""
with x as (select m.venue_key, m.fmt, m.gender, m.match_id, m.winner, m.result, m.method, m.mdate,
   i1.r r1, i1.team t1, i2.r r2, i2.team t2
   from m left join it i1 on i1.match_id=m.match_id and i1.innings=1 left join it i2 on i2.match_id=m.match_id and i2.innings=2)
select venue_key, fmt, gender, count(*) matches,
  round(avg(r1) filter (where method is null and result<>'no result'),1) avg1,
  round(avg(r2) filter (where method is null and result<>'no result'),1) avg2,
  count(*) filter (where result='win' and winner=t1) bat1_wins,
  count(*) filter (where result='win' and winner=t2 and fmt not in ('TEST','FC')) chase_wins,
  count(*) filter (where result='win' and fmt not in ('TEST','FC')) or_wins,
  max(greatest(coalesce(r1,0),coalesce(r2,0))) hi, min(r1) filter (where method is null and result='win') lo1,
  max(mdate)::varchar last
from x group by all""").fetchall()
c.execute("""create temp table vt as
select m.venue_key, m.fmt, m.gender, 'bat' kind, b.player_id, sum(b.runs) val, count(*) n from bat_inn b join m using(match_id) group by all
union all
select m.venue_key, m.fmt, m.gender, 'bowl', b.player_id, sum(b.wkts), count(*) from bowl_inn b join m using(match_id) group by all""")
vtop_rows = c.execute("""select venue_key, fmt, gender, kind, pid.pid, val, n from
 (select *, row_number() over (partition by venue_key, fmt, gender, kind order by val desc) rk from vt) join pid using(player_id) where rk<=5 and val>0""").fetchall()
vrows = c.execute("select venue_key, venue_name, city, n_matches from venues").fetchall()

# ---------- team H2H ----------
h2h_rows = c.execute("""
with x as (select fmt, gender, comp, least(team1,team2) ta, greatest(team1,team2) tb, winner, result, mdate, match_id from m where team1 is not null and team2 is not null),
y as (select * from x union all select fmt, gender, 'All', ta, tb, winner, result, mdate, match_id from x where comp<>'International')
select fmt, gender, comp, ta, tb, count(*) n, count(*) filter (where winner=ta) wa, count(*) filter (where winner=tb) wb,
  count(*) filter (where result='tie') ties, count(*) filter (where result in ('draw')) draws, count(*) filter (where result='no result') nr,
  max(mdate)::varchar last,
  list(coalesce(winner, upper(result)) order by mdate desc)[1:5] last5
from y group by all""").fetchall()
team_rows = c.execute("""select team, gender, team_type, count(*) n, max(mdate)::varchar last from
 (select team1 team, gender, team_type, mdate from m union all select team2, gender, team_type, mdate from m) where team is not null group by all""").fetchall()

# ---------- pvp + batter vs type ----------
pvp_rows = c.execute("""
select b.pid, w.pid, p.fmt_group, p.phase, p.balls, p.runs::int, p.outs::int, p.dots::int, p.fours::int, p.sixes::int,
  cast(round(p.est_sr*10) as int), cast(round(p.est_avg*10) as int), substr(p.confidence,1,1), year(p.last_date)
from pvp_model p join pid b on b.player_id=p.batter_id join pid w on w.player_id=p.bowler_id
where p.balls>=12 and (p.phase='ALL' or exists (select 1 from pvp_model a where a.batter_id=p.batter_id and a.bowler_id=p.bowler_id and a.gender=p.gender and a.fmt_group=p.fmt_group and a.phase='ALL' and a.balls>=30))
qualify row_number() over (partition by b.pid, w.pid, p.fmt_group, p.phase order by p.balls desc)=1""").fetchall()
type_rows = c.execute("""
select b.pid, t.fmt_group, t.phase, t.bowl_group, t.balls, t.runs::int, t.outs::int, t.dots::int, t.fours::int, t.sixes::int
from bat_vs_type t join pid b on b.player_id=t.batter_id where t.balls>=12
qualify row_number() over (partition by b.pid, t.fmt_group, t.phase, t.bowl_group order by t.balls desc)=1""").fetchall()

# ---------- full scorecards (one compact JSON row per match) ----------
KIND = {'caught': 'c', 'bowled': 'b', 'lbw': 'lbw', 'run out': 'ro', 'stumped': 'st', 'caught and bowled': 'cb',
        'hit wicket': 'hw', 'retired hurt': 'rh', 'retired not out': 'rh', 'retired out': 'rt', 'obstructing the field': 'obs',
        'handled the ball': 'hb', 'hit the ball twice': 'h2', 'timed out': 'to'}
c.execute("""create temp table outs as
select match_id, innings, player_out_id pid_out, wicket_kind kind, bowler_id, nullif(split_part(coalesce(fielder_ids,''), ',', 1),'') fielder
from deliveries where player_out_id is not null
union all select match_id, innings, player2_out_id, wicket2_kind, bowler_id, null from deliveries where player2_out_id is not null""")
sc_bat = c.execute("""
select b.match_id, b.innings, bp.pid, b.runs::int, b.balls::int, b.fours::int, b.sixes::int, o.kind, wp.pid, fp.pid, b.pos::int
from bat_inn b join pid bp on bp.player_id=b.player_id
left join (select * from outs qualify row_number() over (partition by match_id, innings, pid_out order by kind)=1) o
  on o.match_id=b.match_id and o.innings=b.innings and o.pid_out=b.player_id
left join pid wp on wp.player_id=o.bowler_id left join pid fp on fp.player_id=o.fielder
order by b.match_id, b.innings, b.pos""").fetchall()
sc_bowl = c.execute("""
with ov as (select match_id, innings, bowler_id, over, sum(runs_batter+wides+noballs) r, count(*) filter (where wides=0 and noballs=0) lb
  from deliveries group by all),
mo as (select match_id, innings, bowler_id, count(*) filter (where r=0 and lb>=6) maidens, min(over) first_over from ov group by all),
bw as (select match_id, innings, bowler_id, sum(case when wides>0 then 1 else 0 end) wd, sum(case when noballs>0 then 1 else 0 end) nb from deliveries group by all)
select b.match_id, b.innings, p.pid, b.balls::int, coalesce(mo.maidens,0)::int, b.runs::int, b.wkts::int, bw.wd::int, bw.nb::int
from bowl_inn b join pid p using(player_id)
left join mo on mo.match_id=b.match_id and mo.innings=b.innings and mo.bowler_id=b.player_id
left join bw on bw.match_id=b.match_id and bw.innings=b.innings and bw.bowler_id=b.player_id
order by b.match_id, b.innings, mo.first_over""").fetchall()
sc_fow = c.execute("""
with d as (select match_id, innings, ball_seq, over, runs_total, wides, noballs, player_out_id, player2_out_id, wicket_kind,
   sum(runs_total) over w cum, sum(case when wides=0 and noballs=0 then 1 else 0 end) over w lb from deliveries
   window w as (partition by match_id, innings order by over, ball_seq rows unbounded preceding))
select match_id, innings, cum::int, lb::int, p.pid from d join pid p on p.player_id=d.player_out_id
where player_out_id is not null and coalesce(wicket_kind,'') not in ('retired hurt','retired not out')
order by match_id, innings, over, ball_seq""").fetchall()
sc_x = c.execute("""select match_id, innings, any_value(batting_team), sum(byes)::int, sum(legbyes)::int, sum(wides)::int, sum(noballs)::int, sum(penalty)::int,
  sum(runs_total)::int, count(*) filter (where wides=0 and noballs=0)::int from deliveries group by all order by 1,2""").fetchall()
sc_xi = c.execute("""select mp.match_id, mp.team, p.pid from match_players mp join pid p using(player_id) order by mp.match_id, mp.team, mp.order_listed""").fetchall()
scard = {}
def _inn(mid, i):
    m = scard.setdefault(mid, {})
    return m.setdefault(i, {'b': [], 'w': [], 'f': []})
for mid, i, p, r, b, f4, f6, kind, wp, fp, pos in sc_bat:
    row = [p, r, b, f4, f6]
    if kind:
        row += [KIND.get(kind, kind[:3])] + ([wp] if kind in ('caught', 'bowled', 'lbw', 'stumped', 'caught and bowled', 'hit wicket') else [0]) + ([fp] if fp and kind in ('caught', 'run out', 'stumped') else [])
    _inn(mid, i)['b'].append(row)
for mid, i, p, balls, md, r, w, wd, nb in sc_bowl:
    _inn(mid, i)['w'].append([p, balls, md, r, w, wd, nb])
for mid, i, cum, lb, p in sc_fow:
    _inn(mid, i)['f'].append([cum, lb, p])
for mid, i, team, by, lby, wd, nb, pen, tot, lb in sc_x:
    d = _inn(mid, i); d['t'] = team; d['x'] = [by, lby, wd, nb, pen]; d['tot'] = [tot, lb]
xi = {}
for mid, team, p in sc_xi:
    xi.setdefault(mid, {}).setdefault(team, []).append(p)
sc_rows = []
for mid, inns in scard.items():
    out = []
    for i in sorted(inns):
        d = inns[i]
        batted = {r[0] for r in d['b']}
        team_xi = xi.get(mid, {}).get(d.get('t'), [])
        if not team_xi:  # renamed team: pick the XI that contains the batters
            for t, ps in xi.get(mid, {}).items():
                if batted & set(ps): team_xi = ps; break
        d['dnb'] = [p for p in team_xi if p not in batted]
        d['i'] = i
        out.append(d)
    sc_rows.append((mid, json.dumps(out, separators=(',', ':'))))
mdate_of = dict(c.execute("select match_id, mdate::varchar from m").fetchall())
_d = c.execute("select (max(mdate) - interval 365 day)::date from m").fetchone()[0]
# app.db keeps the last 12-15 months of scorecards; the boundary moves once a quarter so the archive changes rarely
SC_FROM = f"{_d.year}-{((_d.month - 1) // 3) * 3 + 1:02d}-01"
sc_new = [r for r in sc_rows if (mdate_of.get(r[0]) or '') >= SC_FROM]
sc_old = [r for r in sc_rows if (mdate_of.get(r[0]) or '') < SC_FROM]
print(f"scorecards: {len(sc_new)} in app.db, {len(sc_old)} archive")
# ---------- venue pace vs spin profile ----------
vtype_rows = c.execute("""
select m.venue_key, m.fmt, m.gender, case when s.bowl_type='pace' then 'pace' else 'spin' end kind,
  count(*) filter (where d.wides=0 and d.noballs=0) balls, sum(d.runs_batter + d.wides + d.noballs)::int runs,
  count(*) filter (where d.wicket_kind in ('bowled','caught','lbw','stumped','caught and bowled','hit wicket')) wkts,
  count(distinct d.match_id) n
from deliveries d join m using(match_id) join sty s on s.player_id=d.bowler_id
where s.bowl_type is not null group by all""").fetchall()
players = c.execute("""select pid.pid, pl.player_id, pl.name, pl.short_name, pl.gender, pl.country, pl.teams, pl.bat_hand, pl.bowl_style, pl.bowl_group, pl.matches, pl.last_date::varchar
from pl join pid using(player_id)""").fetchall()
last_match = c.execute("select max(mdate)::varchar, count(*) from m").fetchone()
print(f"queried in {time.time()-t0:.0f}s")

# ---------- write sqlite ----------
if os.path.exists(OUT): os.remove(OUT)
s = sqlite3.connect(OUT)
s.executescript("""
pragma page_size=4096; pragma journal_mode=off; pragma synchronous=off;
create table meta(k text primary key, v text);
create table players(pid integer primary key, player_id text, name text, short_name text, gender text, country text, teams text,
  bat_hand text, bowl_style text, bowl_group text, matches int, last_date text, search text);
create table bat_career(pid int, fmt text, mat int, inns int, no int, runs int, balls int, hs text, h100 int, h50 int, fours int, sixes int, ducks int, form text, catches int, primary key(pid,fmt)) without rowid;
create table bowl_career(pid int, fmt text, mat int, inns int, balls int, runs int, wkts int, dots int, best text, w4 int, w5 int, form text, primary key(pid,fmt)) without rowid;
create table teams(team text, gender text, team_type text, n int, last text);
create table h2h(fmt text, gender text, comp text, ta text, tb text, n int, wa int, wb int, ties int, draws int, nr int, last text, last5 text);
create table venues(vid integer primary key, venue_key text, name text, city text, n int);
create table venue_stats(vid int, fmt text, gender text, matches int, avg1 real, avg2 real, bat1_wins int, chase_wins int, lo_results int, hi int, lo1 int, last text);
create table venue_top(vid int, fmt text, gender text, kind text, pid int, val int, n int, primary key(vid,fmt,gender,kind,pid)) without rowid;
create table matches(mid text primary key, date text, fmt text, gender text, comp text, event text, venue text, city text, team1 text, team2 text,
  winner text, result text, margin text, pom text, vid int, inns text, toss text) without rowid;
create table pvp(bat int, bowl int, fmt text, phase text, balls int, runs int, outs int, dots int, fours int, sixes int, est_sr10 int, est_avg10 int, conf text, last_year int, primary key(bat,bowl,fmt,phase)) without rowid;
create table scorecard(mid text primary key, sc text);
create table venue_type(vid int, fmt text, gender text, kind text, balls int, runs int, wkts int, n int);
create table bat_type(pid int, fmt text, phase text, bowl_group text, balls int, runs int, outs int, dots int, fours int, sixes int, primary key(pid,fmt,phase,bowl_group)) without rowid;
""")
s.executemany("insert into players values (?,?,?,?,?,?,?,?,?,?,?,?,?)",
              [p + (f"{(p[2] or '').lower()} {(p[3] or '').lower()}",) for p in players])
s.executemany("insert into bat_career values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
              [r[:13] + (json.dumps(r[13], separators=(',', ':')), fld.get((r[0], r[1]), 0)) for r in bat_rows])
s.executemany("insert into bowl_career values (?,?,?,?,?,?,?,?,?,?,?,?)",
              [r[:11] + (json.dumps(r[11], separators=(',', ':')),) for r in bowl_rows])
s.executemany("insert into teams values (?,?,?,?,?)", team_rows)
s.executemany("insert into h2h values (?,?,?,?,?,?,?,?,?,?,?,?,?)", [r[:12] + (json.dumps(r[12]),) for r in h2h_rows])
vid = {}
for i, (k, n, city, cnt) in enumerate(sorted(vrows, key=lambda r: -r[3]), 1):
    vid[k] = i
s.executemany("insert into venues values (?,?,?,?,?)", [(vid[k], k, n, city, cnt) for k, n, city, cnt in vrows])
s.executemany("insert into venue_stats values (?,?,?,?,?,?,?,?,?,?,?,?)", [(vid.get(r[0]),) + r[1:] for r in venue_rows])
s.executemany("insert into venue_top values (?,?,?,?,?,?,?)", [(vid.get(r[0]),) + r[1:] for r in vtop_rows])
mout = []
for (mid, date, fmt, g, compn, ev, ven, city, t1, t2, w, res, wr, ww, meth, pom, vk, tw, td) in mrows:
    if res == 'win':
        margin = f"won by {wr} runs" if wr else (f"won by {ww} wkts" if ww else "won")
        if meth: margin += f" ({meth})"
    else:
        margin = res
    ins = [[t, r, wk, ov(lb)] for (_, t, r, wk, lb) in inns_by.get(mid, [])]
    toss = f"{tw} chose to {td}" if tw else None
    mout.append((mid, date, fmt, g, compn, ev, ven, city, t1, t2, w, res, margin, pom, vid.get(vk), json.dumps(ins, separators=(',', ':')), toss))
s.executemany("insert into matches values (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)", mout)
s.executemany("insert into pvp values (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", pvp_rows)
s.executemany("insert into bat_type values (?,?,?,?,?,?,?,?,?,?)", type_rows)
s.executemany("insert into scorecard values (?,?)", sc_new)
s.executemany("insert into venue_type values (?,?,?,?,?,?,?,?)", [(vid.get(r[0]),) + tuple(r[1:]) for r in vtype_rows if vid.get(r[0])])
import datetime
meta = {'built_at': datetime.datetime.now(datetime.timezone.utc).strftime('%Y-%m-%dT%H:%MZ'), 'last_match': last_match[0], 'n_matches': str(last_match[1]),
        'n_players': str(len(players)), 'schema': '1', 'sc_from': SC_FROM, 'sc_old': str(len(sc_old)),
        'credits': 'Ball-by-ball data: Cricsheet (cricsheet.org, ODC-By). Player styles: Wikipedia (CC BY-SA 4.0).',
        'note': 'Afghanistan matches after Oct 2023 are missing (withheld by Cricsheet).'}
s.executemany("insert into meta values (?,?)", list(meta.items()))
s.executescript("""
create index players_matches on players(matches desc);
create table bowl_top(bowl int, fmt text, bat int, balls int, runs int, outs int, conf text, primary key(bowl, fmt, bat)) without rowid;
insert into bowl_top select bowl, fmt, bat, balls, runs, outs, conf from
  (select *, row_number() over (partition by bowl, fmt order by balls desc) rk from pvp where phase='ALL') where rk<=10;
create index h2h_ta on h2h(ta, tb);
create index h2h_tb on h2h(tb);
create index matches_date on matches(date desc);
create index matches_vid on matches(vid, date desc);
create index vs_vid on venue_stats(vid);
create index vt_vid on venue_type(vid);
create index teams_n on teams(n desc);
analyze;
""")
s.commit(); s.execute("vacuum"); s.close()
# archive of older scorecards (separate file next to OUT)
OLD = os.path.join(os.path.dirname(os.path.abspath(OUT)), 'scorecards_old.db')
if os.path.exists(OLD): os.remove(OLD)
o = sqlite3.connect(OLD)
o.executescript("pragma page_size=4096; pragma journal_mode=off; create table scorecard_z(mid text primary key, z blob); create table meta(k text primary key, v text);")
o.executemany("insert into scorecard_z values (?,?)", [(m, zlib.compress(j.encode(), 9)) for m, j in sorted(sc_old)])
# pids are rebuilt every day, so the archive carries its own pid -> name/player_id table
o.execute("create table names(pid integer primary key, name text, player_id text)")
o.executemany("insert into names values (?,?,?)", [(pp[0], pp[2], pp[1]) for pp in players])
o.executemany("insert into meta values (?,?)", [('sc_to', SC_FROM), ('n', str(len(sc_old)))])
o.commit(); o.execute("vacuum"); o.close()
print(f"wrote {OLD}: {os.path.getsize(OLD)/1e6:.1f} MB")
print(f"wrote {OUT}: {os.path.getsize(OUT)/1e6:.1f} MB in {time.time()-t0:.0f}s; players={len(players)} matches={len(mout)} pvp={len(pvp_rows)} bat_type={len(type_rows)}")
