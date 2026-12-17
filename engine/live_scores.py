"""Live scores for the app: one small live.json on release data-latest, refreshed from CricketData.org.

usage: python engine/live_scores.py PREV_live.json OUT_DIR [--force]
  - decides from the previous live.json alone (no API call) whether a poll is due:
      * a tracked match was live at the last poll, or a tracked fixture is due to start   -> every ~15 min
        (every ~30 min once 24 polls were made today, so a long Test day cannot eat the budget)
      * otherwise a baseline poll every 4 h (fresh results / fixtures for the app)
  - one call to cricScore (1 credit: last 7 days + live + next 7 days). If cricScore is not usable,
    falls back to currentMatches pages (1 credit per 25 rows).
  - hard caps: LIVE_MAX credits/day for this job (default 35) and TOTAL_CAP for the whole key (default 95,
    checked with the server's own hitsToday). Predictions use their own cap (CRICAPI_BUDGET, 60) -> 60 + 35 <= 95.
Writes OUT_DIR/live.json and prints POLLED=1 when it fetched new data (the workflow uploads only then).
The API key comes from env CRICKETDATA_API_KEY and is never written or printed.
"""
import os, sys, re, json, time, datetime as dt, urllib.request, urllib.parse

UTC = dt.timezone.utc
BASE = 'https://api.cricapi.com/v1/'
LIVE_MAX = int(os.environ.get('LIVE_MAX', 35))
TOTAL_CAP = int(os.environ.get('TOTAL_CAP', 95))
FAST, SLOW, BASELINE_H = 14, 29, 4

LEAGUES = r'indian premier league|\bipl\b|big bash|\bbbl\b|\bwbbl\b|pakistan super league|\bpsl\b|caribbean premier|\bcpl\b|\bsa20\b|' \
          r'international league t20|\bilt20\b|major league cricket|bangladesh premier|\bbpl\b|lanka premier|\blpl\b|t20 blast|' \
          r'vitality blast|super smash|the hundred|women\'?s premier league|\bwpl\b|world cup|champions trophy|asia cup'
INTL = {'india', 'australia', 'england', 'south africa', 'new zealand', 'pakistan', 'sri lanka', 'west indies', 'bangladesh',
        'afghanistan', 'zimbabwe', 'ireland', 'netherlands', 'scotland', 'nepal', 'united arab emirates', 'uae', 'oman',
        'united states of america', 'usa', 'namibia', 'canada', 'papua new guinea'}
EXCLUDE = re.compile(r'\bu-?19\b|under[- ]19|under[- ]23|\bu-?23\b|softball|legends|masters|emerging|\bxi\b|unofficial|'
                     r'\ba\b team|\b[a-z]+ a\b(?= vs| \[)|warm-?up|practice', re.I)


def now():
    return dt.datetime.now(UTC)


def P(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace('Z', '')).replace(tzinfo=UTC)
    except Exception:
        return None


def iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def base_team(n):
    n = re.sub(r'\s*\[.*?\]\s*', '', n or '').strip()
    return re.sub(r'\s+women$', '', n, flags=re.I).strip()


def tracked(series, t1, t2, name=''):
    txt = f'{series} {name}'
    if EXCLUDE.search(txt) or EXCLUDE.search(t1 or '') or EXCLUDE.search(t2 or ''):
        return False
    if re.search(LEAGUES, txt, re.I):
        return True
    return base_team(t1).lower() in INTL and base_team(t2).lower() in INTL


class Api:
    def __init__(self, state):
        self.key = os.environ.get('CRICKETDATA_API_KEY', '').strip()
        self.st = state
        self.server_hits = None

    def get(self, ep, **params):
        if not self.key:
            return None
        if self.st['credits'] + 1 > LIVE_MAX or (self.server_hits is not None and self.server_hits + 1 > TOTAL_CAP):
            print(f'[live] budget stop before {ep} (job {self.st["credits"]}/{LIVE_MAX}, key {self.server_hits}/{TOTAL_CAP})')
            return None
        q = urllib.parse.urlencode(params)
        url = f'{BASE}{ep}?apikey={self.key}' + (f'&{q}' if q else '')
        d = None
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers={'User-Agent': 'cricket-data-live'}), timeout=30) as r:
                raw = r.read().decode('utf-8', 'replace')
            d = json.loads(raw)
        except Exception as e:   # never print e (may contain the url with the key)
            print(f'[live] {ep}: {type(e).__name__}')
        self.st['credits'] += 1
        self.st['by_endpoint'][ep] = self.st['by_endpoint'].get(ep, 0) + 1
        if isinstance(d, dict):
            d.pop('apikey', None)
            info = d.get('info') or {}
            if isinstance(info.get('hitsToday'), (int, float)):
                self.server_hits = int(info['hitsToday']); self.st['server_hits'] = self.server_hits
            if d.get('status') != 'success':
                print(f"[live] {ep}: status={d.get('status')} reason={str(d.get('reason') or '')[:120]}")
                return None
            return d
        return None


# ------------------------------------------------------------------ normalisers
def split_team(s):
    m = re.match(r'^(.*?)\s*\[(.+?)\]\s*$', s or '')
    return (m.group(1).strip(), m.group(2).strip()) if m else ((s or '').strip(), '')


def fix_fmt(d):
    """CricketData sometimes tags 50-over games 't20' or leaves matchType empty: trust the name / overs bowled."""
    name = f"{d.get('name') or ''} {d.get('series') or ''}"
    fmt = d.get('fmt') or ''
    if re.search(r'\bTest\b', name) or '&' in ''.join(t.get('score') or '' for t in d['teams']):
        fmt = 'test' if re.search(r'\bTest\b', name) or fmt == 'test' else fmt
    elif re.search(r'\bODI\b|One[- ]Day|World Cup Qualifier|50[- ]over', name, re.I) and not re.search(r'T20', name):
        fmt = 'odi'
    elif re.search(r'T20|T10|Hundred', name):
        fmt = fmt or 't20'
    overs = [float(x) for t in d['teams'] for x in re.findall(r'\((\d+(?:\.\d)?)\)', t.get('score') or '')]
    if fmt in ('t20', '') and overs and max(overs) > 20.5:
        fmt = 'odi' if max(overs) <= 50 else 'test'
    d['fmt'] = fmt
    return d


def from_cricscore(m):
    t1, s1 = split_team(m.get('t1')); t2, s2 = split_team(m.get('t2'))
    ms = (m.get('ms') or '').lower()
    ms = 'live' if ms == 'live' else 'result' if ms == 'result' else 'fixture'
    return fix_fmt(dict(id=m.get('id'), series=m.get('series') or '', fmt=(m.get('matchType') or '').lower(), start=(m.get('dateTimeGMT') or '') + 'Z',
                ms=ms, status=m.get('status') or '',
                teams=[dict(name=t1, short=s1, img=m.get('t1img'), score=m.get('t1s') or ''),
                       dict(name=t2, short=s2, img=m.get('t2img'), score=m.get('t2s') or '')]))


def _ov(o):
    return ('%g' % o) if isinstance(o, (int, float)) else str(o)


def from_current(m):
    teams = m.get('teams') or ['', '']
    info = {t.get('name'): t for t in (m.get('teamInfo') or [])}
    out = []
    for t in teams[:2]:
        sc = []
        for s in m.get('score') or []:
            inn = (s.get('inning') or '').lower()
            if inn.startswith(t.lower()) and not inn.startswith(f'{t.lower()},'):
                sc.append(f"{s.get('r')}/{s.get('w')} ({_ov(s.get('o'))})")
        out.append(dict(name=t, short=(info.get(t) or {}).get('shortname') or '', img=(info.get(t) or {}).get('img'), score=' & '.join(sc)))
    ms = 'fixture' if not m.get('matchStarted') else ('result' if m.get('matchEnded') else 'live')
    parts = [x.strip() for x in m.get('name', '').split(',')]
    series = ', '.join(parts[2:]) if len(parts) >= 3 else (parts[-1] if len(parts) == 2 else '')
    return fix_fmt(dict(id=m.get('id'), series=series, name=m.get('name'), fmt=(m.get('matchType') or '').lower(), start=(m.get('dateTimeGMT') or '') + 'Z',
                ms=ms, status=m.get('status') or '', venue=m.get('venue'), teams=out))


# ------------------------------------------------------------------ main
def decide(prev, st, t):
    if st['credits'] >= LIVE_MAX:
        return None, f'daily live budget used ({st["credits"]}/{LIVE_MAX})'
    last = P(st.get('last')) if st.get('last') else None
    if last is None or not prev.get('live') and not prev.get('upcoming') and not prev.get('recent'):
        return 'first', 'no previous data'
    age = (t - last).total_seconds() / 60
    interval = FAST if st['polls'] < 24 else SLOW
    if st.get('cs_fail', 0) >= 3:
        interval = max(interval, SLOW)   # currentMatches fallback costs several credits per poll
    live_now = [m for m in prev.get('live', []) if m.get('tracked')]
    due = [m for m in prev.get('upcoming', []) if m.get('tracked') and P(m['start']) and
           P(m['start']) - dt.timedelta(minutes=5) <= t <= P(m['start']) + dt.timedelta(minutes=60)]
    if (live_now or due) and age >= interval - 1:
        return 'live', f'{len(live_now)} live / {len(due)} due, last poll {age:.0f} min ago (interval {interval})'
    if age >= BASELINE_H * 60 - 2:
        return 'baseline', f'baseline refresh, last poll {age / 60:.1f} h ago'
    return None, f'nothing due (live {len(live_now)}, due {len(due)}, last poll {age:.0f} min ago)'


def main():
    prev_p, out_dir = sys.argv[1], sys.argv[2]
    force = '--force' in sys.argv
    os.makedirs(out_dir, exist_ok=True)
    try:
        prev = json.load(open(prev_p))
    except Exception:
        prev = {}
    t = now()
    st = dict(prev.get('poll') or {})
    if st.get('date') != t.strftime('%Y-%m-%d'):
        hist = dict(list((st.get('history') or {}).items())[-14:])
        if st.get('date'):
            hist[st['date']] = {'polls': st.get('polls', 0), 'credits': st.get('credits', 0)}
        st = {'date': t.strftime('%Y-%m-%d'), 'polls': 0, 'credits': 0, 'by_endpoint': {}, 'last': st.get('last'),
              'cs_fail': st.get('cs_fail', 0), 'history': hist}
    st.setdefault('by_endpoint', {})
    why, msg = decide(prev, st, t)
    if force and not why:
        why, msg = 'forced', 'forced by input'
    print('[live]', msg)
    api = Api(st)
    if not why or not api.key:
        if not api.key:
            print('[live] no CRICKETDATA_API_KEY - skipping')
        print('POLLED=0'); return
    items, source = None, None
    if st.get('cs_fail', 0) < 3 or st['polls'] % 8 == 0:   # retry cricScore now and then even after failures
        d = api.get('cricScore')
        rows = (d or {}).get('data')
        if isinstance(rows, list) and rows and isinstance(rows[0], dict) and 't1' in rows[0]:
            items, source = [from_cricscore(m) for m in rows if m.get('id')], 'cricScore'
            st['cs_fail'] = 0
        else:
            st['cs_fail'] = st.get('cs_fail', 0) + 1
    if items is None:
        items, off, total = [], 0, 1
        while off < total and off < 150:
            d = api.get('currentMatches', offset=off)
            if not d:
                break
            total = (d.get('info') or {}).get('totalRows', 0) or 0
            items += [from_current(m) for m in d.get('data') or [] if m.get('id')]
            off += 25
        source = 'currentMatches' if items else None
    if not items:
        print('[live] no data fetched'); st['last'] = iso(t)   # do not hammer a failing API: wait one interval
        prev['poll'] = st
        json.dump(prev, open(os.path.join(out_dir, 'live.json'), 'w'), separators=(',', ':'), ensure_ascii=False)
        print('POLLED=1'); return
    st['polls'] += 1; st['last'] = iso(t); st['source'] = source
    seen, live, recent, upcoming = set(), [], [], []
    for m in items:
        if m['id'] in seen:
            continue
        seen.add(m['id'])
        m['tracked'] = tracked(m['series'], m['teams'][0]['name'], m['teams'][1]['name'], m.get('name', ''))
        m['women'] = bool(re.search(r'\bwomen\b|\bwbbl\b|\bwpl\b', f"{m['series']} {m['teams'][0]['name']} {m['teams'][1]['name']}", re.I))
        s = P(m['start'])
        if m['ms'] == 'live':
            live.append(m)
        elif m['ms'] == 'result':
            if s and t - s <= dt.timedelta(days=4):
                recent.append(m)
        else:
            if s and s - t <= dt.timedelta(days=7) and s >= t - dt.timedelta(hours=12):
                upcoming.append(m)
    key = lambda m: (not m['tracked'], m['start'])
    live.sort(key=key)
    recent.sort(key=lambda m: (not m['tracked'], m['start']), reverse=False)
    recent = sorted([m for m in recent if m['tracked']], key=lambda m: m['start'], reverse=True) + \
        sorted([m for m in recent if not m['tracked']], key=lambda m: m['start'], reverse=True)[:25]
    upcoming = sorted([m for m in upcoming if m['tracked']], key=lambda m: m['start']) + \
        sorted([m for m in upcoming if not m['tracked']], key=lambda m: m['start'])[:15]
    out = dict(schema=1, updated=iso(t), source=source, why=why,
               interval_min=FAST if st['polls'] < 24 else SLOW, live=live, recent=recent, upcoming=upcoming, poll=st)
    json.dump(out, open(os.path.join(out_dir, 'live.json'), 'w'), separators=(',', ':'), ensure_ascii=False)
    print(f"[live] {source}: {len(live)} live ({sum(m['tracked'] for m in live)} tracked), {len(recent)} recent, {len(upcoming)} upcoming; "
          f"credits today {st['credits']}/{LIVE_MAX}, key hits {st.get('server_hits')}")
    print('POLLED=1')


if __name__ == '__main__':
    main()
