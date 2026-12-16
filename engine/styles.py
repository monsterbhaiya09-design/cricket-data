"""Batting hand + bowling style for players via Wikidata (ESPNcricinfo ID P2697 -> enwiki) + Wikipedia infobox.
Output: data/db/player_styles.parquet  (player_id, bat_hand, bowl_style_raw, bowl_type, bowl_arm, source)
Data: Wikipedia text is CC BY-SA 4.0 -> credit Wikipedia in the app.
"""
import csv, re, time, json, urllib.parse, urllib.request, duckdb, os
UA = {'User-Agent': 'cricket-app-research/0.1 (monste.rbh.ai@atomicmail.io)'}
wd = {}
for r in csv.DictReader(open('data/raw/wikidata_cricinfo.csv')):
    if r['article']:
        wd.setdefault(r['cid'], urllib.parse.unquote(r['article'].rsplit('/wiki/', 1)[1]).replace('_', ' '))
c = duckdb.connect('data/db/cricket.duckdb', read_only=True)
players = c.sql("select player_id, key_cricinfo from players where key_cricinfo is not null").fetchall()
want = {pid: wd[str(k)] for pid, k in players if str(k) in wd}
print('players with wiki', len(want), 'of', len(players))
CACHE = 'data/raw/wiki_infobox_cache.json'
cache = json.load(open(CACHE)) if os.path.exists(CACHE) else {}
titles = sorted(set(want.values()) - set(cache))
for i in range(0, len(titles), 50):
    batch = titles[i:i + 50]
    q = urllib.parse.urlencode({'action': 'query', 'prop': 'revisions', 'rvprop': 'content', 'rvslots': 'main', 'redirects': 1,
                                'format': 'json', 'formatversion': 2, 'titles': '|'.join(batch)})
    for attempt in range(4):
        try:
            d = json.load(urllib.request.urlopen(urllib.request.Request('https://en.wikipedia.org/w/api.php?' + q, headers=UA), timeout=60)); break
        except Exception as e:
            time.sleep(5 * (attempt + 1))
    else:
        continue
    norm = {x['to']: x['from'] for x in d['query'].get('normalized', [])}
    redir = {x['to']: x['from'] for x in d['query'].get('redirects', [])}
    for p in d['query']['pages']:
        t = p['title']; orig = norm.get(redir.get(t, t), redir.get(t, t))
        txt = p.get('revisions', [{}])[0].get('slots', {}).get('main', {}).get('content', '') if 'revisions' in p else ''
        def field(k):
            m = re.search(r'^\s*\|\s*' + k + r'\s*=(.*)$', txt, re.M)
            if not m: return ''
            v = re.sub(r'<ref[^>]*/>|<ref.*?</ref>|<!--.*?-->', '', m.group(1))
            v = re.sub(r'\[\[(?:[^\]|]*\|)?([^\]]*)\]\]', r'\1', v)
            v = re.sub(r'\{\{[^}]*\}\}', '', v)
            return v.split('|')[0].strip()
        cache[orig] = {'bat': field('batting'), 'bowl': field('bowling'), 'role': field('role')}
    if i % 1000 == 0:
        json.dump(cache, open(CACHE, 'w')); print(i, len(titles))
    time.sleep(0.3)
json.dump(cache, open(CACHE, 'w'))

def classify(b):
    s = b.lower()
    arm = 'left' if 'left' in s else ('right' if 'right' in s else None)
    if not s or s in ('-', '—', 'none', 'n/a'): return None, None
    if 'leg' in s and ('break' in s or 'spin' in s) or 'googly' in s: t = 'leg_spin'; arm = arm or 'right'
    elif 'chinaman' in s or ('wrist' in s and 'left' in s) or 'unorthodox' in s: t = 'left_wrist_spin'
    elif 'orthodox' in s or ('slow' in s and 'left' in s): t = 'left_arm_orthodox'
    elif 'off' in s and ('break' in s or 'spin' in s): t = 'off_spin'; arm = arm or 'right'
    elif 'fast' in s or 'medium' in s or 'pace' in s or 'seam' in s: t = 'pace'
    elif 'spin' in s: t = 'spin_other'
    else: t = None
    return t, arm
rows = []
for pid, title in want.items():
    v = cache.get(title)
    if not v: continue
    bat = v['bat'].lower()
    hand = 'left' if 'left' in bat else ('right' if 'right' in bat else None)
    t, arm = classify(v['bowl'])
    speed = None
    if t == 'pace':
        s = v['bowl'].lower()
        speed = 'fast' if re.search(r'\bfast\b', s) and 'medium' not in s else ('fast_medium' if 'fast' in s else 'medium')
    rows.append((pid, hand, v['bowl'], t, arm, speed, 'wikipedia:' + title))
con = duckdb.connect()
con.execute("create table s(player_id varchar, bat_hand varchar, bowl_style_raw varchar, bowl_type varchar, bowl_arm varchar, pace_speed varchar, source varchar)")
con.executemany("insert into s values (?,?,?,?,?,?,?)", rows)
con.execute("copy s to 'data/db/player_styles.parquet' (format parquet)")
print(con.sql("select count(*) n, count(bat_hand) bat, count(bowl_type) bowl from s"))
print(con.sql("select bowl_type, bowl_arm, count(*) from s group by all order by 3 desc"))
