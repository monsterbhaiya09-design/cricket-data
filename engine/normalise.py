"""Adds canonical venue + team names to cricket.duckdb.
Tables: venues(venue_key, venue_name, city, n_matches), match_norm(match_id, venue_key, team1_c, team2_c, winner_c, toss_winner_c)
Run after stats.py.
"""
import duckdb, re
c = duckdb.connect('data/db/cricket.duckdb')
VENUE_ALIAS = {
    'feroz shah kotla': 'Arun Jaitley Stadium', 'm.chinnaswamy stadium': 'M Chinnaswamy Stadium',
    'sardar patel stadium': 'Narendra Modi Stadium', 'punjab cricket association stadium': 'Punjab Cricket Association IS Bindra Stadium',
    'punjab cricket association is bindra stadium': 'Punjab Cricket Association IS Bindra Stadium',
    'rajiv gandhi international stadium': 'Rajiv Gandhi International Stadium', 'ma chidambaram stadium': 'MA Chidambaram Stadium',
    'm.a. chidambaram stadium': 'MA Chidambaram Stadium', 'ma chidambaram stadium chepauk': 'MA Chidambaram Stadium',
    'dr dy patil sports academy': 'Dr DY Patil Sports Academy', 'dr. y.s. rajasekhara reddy aca-vdca cricket stadium': 'Dr YS Rajasekhara Reddy ACA-VDCA Cricket Stadium',
    'brabourne stadium': 'Brabourne Stadium', 'sheikh zayed stadium': 'Zayed Cricket Stadium', 'zayed cricket stadium': 'Zayed Cricket Stadium',
    'sydney cricket ground': 'Sydney Cricket Ground', 'bharat ratna shri atal bihari vajpayee ekana cricket stadium': 'Ekana Cricket Stadium',
    'ekana cricket stadium': 'Ekana Cricket Stadium', 'himachal pradesh cricket association stadium': 'HPCA Stadium',
    'maharashtra cricket association stadium': 'MCA Stadium', 'subrata roy sahara stadium': 'MCA Stadium',
}
CITY_ALIAS = {'bangalore': 'Bengaluru', 'bombay': 'Mumbai', 'madras': 'Chennai', 'calcutta': 'Kolkata', 'navi mumbai': 'Navi Mumbai',
              'mohali': 'Chandigarh', 'new chandigarh': 'Chandigarh', 'mullanpur': 'Chandigarh', 'pune': 'Pune'}
TEAM_ALIAS = {'Delhi Daredevils': 'Delhi Capitals', 'Kings XI Punjab': 'Punjab Kings', 'Royal Challengers Bangalore': 'Royal Challengers Bengaluru',
              'Rising Pune Supergiants': 'Rising Pune Supergiant'}

def key(s): return re.sub(r'[^a-z0-9]+', ' ', s.lower()).strip()
rows = c.execute("select match_id, venue, city, team1, team2, winner, toss_winner from matches").fetchall()
parsed = []
for mid, venue, city, t1, t2, w, tw in rows:
    venue = venue or 'Unknown'
    parts = [p.strip() for p in venue.split(',')]
    name = parts[0]
    vcity = city or (parts[-1] if len(parts) > 1 else None)
    k = key(name).replace(' ', '.') if False else key(name)
    name = VENUE_ALIAS.get(name.lower().rstrip('.'), VENUE_ALIAS.get(k, name.replace('M.Chinnaswamy', 'M Chinnaswamy')))
    if vcity: vcity = CITY_ALIAS.get(vcity.lower(), vcity)
    parsed.append([mid, name, vcity, t1, t2, w, tw])
# fill missing city with the most common city for that venue name
from collections import Counter, defaultdict
cc = defaultdict(Counter)
for p in parsed:
    if p[2]: cc[key(p[1])][p[2]] += 1
out = []
for mid, name, vcity, t1, t2, w, tw in parsed:
    if not vcity and cc[key(name)]: vcity = cc[key(name)].most_common(1)[0][0]
    vk = key(name) + '|' + key(vcity or '')
    a = lambda t: TEAM_ALIAS.get(t, t) if t else t
    out.append((mid, vk, name, vcity, a(t1), a(t2), a(w), a(tw)))
c.execute("create or replace table _mn(match_id varchar, venue_key varchar, venue_name varchar, city varchar, team1_c varchar, team2_c varchar, winner_c varchar, toss_winner_c varchar)")
c.executemany("insert into _mn values (?,?,?,?,?,?,?,?)", out)
c.execute("create or replace table venues as select venue_key, any_value(venue_name) venue_name, any_value(city) city, count(*) n_matches from _mn group by 1")
c.execute("create or replace table match_norm as select match_id, venue_key, team1_c, team2_c, winner_c, toss_winner_c from _mn")
c.execute("drop table _mn")
print(c.sql("select count(*) from venues"))
print(c.sql("select * from venues where regexp_matches(lower(venue_name),'wankhede|chinnaswamy|jaitley|eden gardens|modi') order by n_matches desc"))
