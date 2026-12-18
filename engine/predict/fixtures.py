"""Upcoming fixtures (every format, men and women), squads and toss/playing-XI from CricketData.org, with a persistent state.

State (STATE_DIR, persisted between GitHub Actions runs as release asset predict_state.tar.gz):
  fixtures.json   tracked matches {api_match_id: {...}} incl. squads, toss, XI
  skipped.json    fixtures we know of but cannot predict, with the reason the app shows {id: {code, why, ...}}
  learn.json      what we learned about the API (series_squad allowed? does match_squad after toss = XI?)
  api_cache/      raw responses (apikey stripped)
Discovery (v2.1, 18 Dec 2026): live.json (free: the live-scores job already paid 1 credit for cricScore) lists what the app
shows; currentMatches (5 credits, cached 3 h) gives series ids; series_info (1 credit per series, cached 20 h) gives venue,
hasSquad and matchType for every match of the series. series_info is only fetched for series with a match in the window,
soonest first, at most DISC_CAP credits per UTC day. Format groups: T20 (T20I/T20), OD (ODI/List-A), MD (Test/first-class).
"""
import os, re, json, datetime as dt
from difflib import SequenceMatcher

UTC = dt.timezone.utc
LEAGUES = [  # (regex on series name, Cricsheet event, tier) - men's and women's T20 leagues present in Cricsheet
    (r"women'?s premier league|\bwpl\b", "Women's Premier League", 'major'),
    (r"women'?s big bash|\bwbbl\b", "Women's Big Bash League", 'major'),
    (r"women'?s super smash", "Women's Super Smash", 'major'),
    (r"women'?s caribbean premier|\bwcpl\b", "Women's Caribbean Premier League", 'major'),
    (r'indian premier league|\bipl\b', 'Indian Premier League', 'IPL'),
    (r"big bash league|\bbbl\b", 'Big Bash League', 'major'),
    (r'pakistan super league|\bpsl\b', 'Pakistan Super League', 'major'),
    (r'caribbean premier league|\bcpl\b', 'Caribbean Premier League', 'major'),
    (r'\bsa20\b', 'SA20', 'major'),
    (r'international league t20|\bilt20\b', 'International League T20', 'major'),
    (r'major league cricket', 'Major League Cricket', 'major'),
    (r'bangladesh premier league|\bbpl\b', 'Bangladesh Premier League', 'major'),
    (r'lanka premier league|\blpl\b', 'Lanka Premier League', 'major'),
    (r'vitality blast|t20 blast', 'Vitality Blast Men', 'major'),
    (r'super smash', 'Super Smash', 'major'),
    (r'syed mushtaq ali', 'Syed Mushtaq Ali Trophy', 'domestic_ind'),
    (r'nepal premier league', 'Nepal Premier League', 'other_league'),
    (r'csa .*t20|pro20', 'CSA Pro20', 'other_league'),
]
WATCH_SEARCH = ['Indian Premier League', 'Big Bash League', 'Pakistan Super League', 'Caribbean Premier League', 'SA20',
                'International League T20', 'Major League Cricket', 'Bangladesh Premier League', 'Lanka Premier League',
                'Super Smash', 'Vitality Blast']
# formats/competitions we have no ball-by-ball data for at all (the app shows these with a reason instead of a prediction)
UNSUPPORTED = re.compile(r'softball|\bt10\b|ten10|super 90|\b90[- ]ball|the hundred|6ixty|\bsixty\b|indoor|legends|masters|veterans|'
                         r'\bu-?1[5-9]\b|under[- ]1[5-9]|\bu-?23\b|under[- ]23|warm-?up|practice', re.I)
WOMEN = re.compile(r"\bwomen\b|\bwbbl\b|\bwpl\b|\bwcpl\b|women's", re.I)
EXCLUDE = UNSUPPORTED   # kept for older callers
NOT_T20 = re.compile(r'\bODI\b|one[- ]day|world cup qualifier|50[- ]over|\btest\b', re.I)
TEAM_ALIAS = {'united states': 'United States of America', 'usa': 'United States of America', 'uae': 'United Arab Emirates',
              'royal challengers bangalore': 'Royal Challengers Bengaluru', 'kings xi punjab': 'Punjab Kings',
              'delhi daredevils': 'Delhi Capitals', 'png': 'Papua New Guinea', 'kerala': 'Keralam'}
FGS = ('T20', 'OD', 'MD')
FMT_CODE = {('T20', 'international'): 'T20I', ('T20', 'club'): 'T20', ('OD', 'international'): 'ODI', ('OD', 'club'): 'LISTA',
            ('MD', 'international'): 'TEST', ('MD', 'club'): 'FC'}
FULL = {'India', 'Australia', 'England', 'South Africa', 'New Zealand', 'Pakistan', 'Sri Lanka', 'West Indies',
        'Bangladesh', 'Afghanistan', 'Zimbabwe', 'Ireland'}
DISC_CAP = int(os.environ.get('DISC_CAP', 22))   # discovery credits per UTC day (currentMatches 5 + series_info ~1 per series)


def now_utc():
    return dt.datetime.now(UTC)


def parse_gmt(s):
    try:
        return dt.datetime.fromisoformat(str(s).replace('Z', '')).replace(tzinfo=UTC)
    except Exception:
        return None


def is_not_t20(f):
    """legacy (v2.0 skipped non-T20 fixtures); now every fixture carries its format group"""
    if f.get('fg'):
        return False
    return bool(NOT_T20.search(f.get('series', '') + ' ' + f.get('name', ''))) and not re.search(r'T20', f.get('series', ''), re.I)


TOSS_CAP = int(os.environ.get('TOSS_CAP', 15))   # match_info credits per UTC day for toss / XI checks


def toss_worth(f, by_endpoint=None):
    if by_endpoint is not None and by_endpoint.get('match_info', 0) >= TOSS_CAP:
        return False
    return bool(f.get('has_squad')) or f.get('tier') in ('IPL', 'T20I_full', 'major')


def norm(s):
    return re.sub(r'[^a-z0-9]+', ' ', (s or '').lower()).strip()


def clean_team(n):
    n = re.sub(r'\s*\[.*?\]\s*', '', n or '').strip()
    return re.sub(r'\s+(women|w)$', '', n, flags=re.I).strip()


def detect_fg(hint, name, series):
    """format group from the names first (CricketData tags 50-over qualifiers 't20' and leaves many matchTypes blank)"""
    txt = f'{name or ""} {series or ""}'
    if re.search(r'\bTests?\b|first[- ]class|four[- ]day|three[- ]day|\b[345][- ]day|sheffield shield|county championship|ranji|plunket|quaid|'
                 r'duleep|intercontinental cup', txt, re.I):
        return 'MD'
    if re.search(r'\bODIs?\b|one[- ]day|list[- ]a|50[- ]overs?|vijay hazare|world cup qualifier|world cup league|marsh cup|ford trophy|'
                 r'super ?50|challenge league|heyhoe flint', txt, re.I) and not re.search(r'T20', txt, re.I):
        return 'OD'
    h = (hint or '').lower()
    if h in ('test', 'odi', 't20'):
        return {'test': 'MD', 'odi': 'OD', 't20': 'T20'}[h]
    if re.search(r'T20|twenty20|smash|blast|big bash|premier league|\bsa20\b|\bilt20\b|mushtaq|pro20', txt, re.I):
        return 'T20'
    return None


def classify(series_name):
    n = series_name or ''
    for rx, ev, tier in LEAGUES:
        if re.search(rx, n, re.I):
            return ev, tier
    return None, None


class Known:
    """teams/venues present in our (Cricsheet) data per format group x gender x team type (last 4 years)."""
    def __init__(self, ctxs):
        if not isinstance(ctxs, dict):
            ctxs = {'T20': ctxs}
        self.pool, self.venues = {}, {}
        for fg, ctx in ctxs.items():
            if ctx is None or not len(ctx):
                continue
            recent = ctx[ctx.mdate >= ctx.mdate.max() - dt.timedelta(days=4 * 365)]
            for (g, tt), x in recent.groupby(['gender', 'team_type']):
                self.pool[(fg, g, tt)] = set(x[['team1_c', 'team2_c']].stack())
                if tt != 'international':
                    for ev, y in x.groupby('event'):
                        self.pool[(fg, g, 'ev', ev)] = set(y[['team1_c', 'team2_c']].stack())
            for k, v in ctx.groupby('venue_key').size().items():
                self.venues[k] = self.venues.get(k, 0) + int(v)
        # legacy attributes (men's T20)
        self.intl = self.pool.get(('T20', 'male', 'international'), set())
        self.club = {k[3]: v for k, v in self.pool.items() if k[:3] == ('T20', 'male', 'ev')}

    def _find(self, a, pool):
        for t in pool:
            if norm(t) == norm(a):
                return t
        for t in pool:   # Cricsheet disambiguates some names: 'Hyderabad (India)'
            if '(' in t and norm(re.sub(r'\s*\(.*\)\s*$', '', t)) == norm(a):
                return t
        best = max(pool, key=lambda t: SequenceMatcher(None, norm(t), norm(a)).ratio(), default=None)
        if best and SequenceMatcher(None, norm(best), norm(a)).ratio() >= 0.86:
            return best
        return None

    def team(self, api_name, event=None, fg='T20', gender='male', team_type=None):
        a = clean_team(api_name)
        a = TEAM_ALIAS.get(norm(a), a)
        if team_type == 'international' or (team_type is None and event is None):
            return self._find(a, self.pool.get((fg, gender, 'international'), set()))
        if event and (fg, gender, 'ev', event) in self.pool:
            hit = self._find(a, self.pool[(fg, gender, 'ev', event)])
            if hit:
                return hit
        return self._find(a, self.pool.get((fg, gender, 'club'), set()))

    def venue(self, api_venue):
        if not api_venue:
            return None
        parts = [p.strip() for p in api_venue.split(',')]
        name, city = parts[0], (parts[-1] if len(parts) > 1 else '')
        k = norm(name) + '|' + norm(city)
        if k in self.venues:
            return k
        cands = [(SequenceMatcher(None, norm(name), v.split('|')[0]).ratio() + (0.15 if city and norm(city) == v.split('|')[-1] else 0), -self.venues[v], v)
                 for v in self.venues]
        if not cands:
            return None
        s, _, v = max(cands)
        return v if s >= 0.95 else None


def _load(p, default):
    try:
        return json.load(open(p))
    except Exception:
        return default


REASONS = {
    'unsupported': "Format/competition hamare data mein nahi hai ({x}) - prediction nahi banegi",
    'no_data': "Data nahi hai: {x} ke players ka koi record hamare data (Cricsheet) mein nahi hai",
    'tbc': "Teams abhi decide nahi hui (TBC) - teams aate hi prediction aayegi",
    'format_unknown': "Format pata nahi chala (CricketData ne format nahi diya) - agli update mein",
    'later': "Prediction match se ~3-4 din pehle aayegi",
    'started': "Match shuru ho chuka tha jab yeh list mein aaya - pre-match prediction nahi hai",
    'no_model': "Is format ka model abhi ready nahi hai",
}


def reason(code, x=''):
    return REASONS.get(code, code).format(x=x)


class Fixtures:
    def __init__(self, state_dir, api, known, days=4, live_json=None):
        self.dir, self.api, self.known, self.days = state_dir, api, known, days
        self.f = os.path.join(state_dir, 'fixtures.json')
        self.lf = os.path.join(state_dir, 'learn.json')
        self.sf = os.path.join(state_dir, 'skipped.json')
        self.fx = _load(self.f, {})
        self.learn = _load(self.lf, {})
        self.skipped = _load(self.sf, {})
        self.live_json = live_json
        self.log = []
        for k in [k for k, f in self.fx.items() if not f.get('fg') and is_not_t20(f)]:
            self.fx.pop(k)   # v2.0 records of 50-over games
        for f in self.fx.values():   # v2.0 records (men's T20 only)
            f.setdefault('fg', 'T20'); f.setdefault('src_fg', 'T20'); f.setdefault('gender', 'male'); f.setdefault('proxy', False)
            f.setdefault('target_fmt', f.get('fmt')); f.setdefault('missing_teams', [])
        now = now_utc()
        self.skipped = {k: v for k, v in self.skipped.items() if (parse_gmt(v.get('start') or '') or now) >= now - dt.timedelta(hours=12)}

    def save(self):
        json.dump(self.fx, open(self.f, 'w'), indent=1, default=str)
        json.dump(self.learn, open(self.lf, 'w'), indent=1)
        json.dump(self.skipped, open(self.sf, 'w'), indent=1, default=str)

    def skip(self, m, code, x=''):
        self.skipped[m['id']] = dict(id=m['id'], name=m.get('name') or ' vs '.join(m.get('teams') or []), series=m.get('series_name') or m.get('series', ''),
                                     start=m.get('dateTimeGMT') or m.get('start'), code=code, why=reason(code, x),
                                     women=bool(m.get('_women')), fg=m.get('_fg'))

    # ------------------------------------------------------------ discovery
    def _disc_spent(self):
        u = self.api.usage.get('by_endpoint', {})
        return u.get('series_info', 0) + u.get('currentMatches', 0) + u.get('series', 0)

    def _from_live(self):
        """matches the app shows (live.json from the live-scores job) as cricapi-like dicts; no credits."""
        out = {}
        try:
            L = json.load(open(self.live_json)) if self.live_json else {}
        except Exception:
            L = {}
        for kind in ('upcoming', 'live'):
            for m in L.get(kind, []) or []:
                teams = [t.get('name') for t in m.get('teams') or []]
                st = m.get('start') or ''
                notstarted = kind == 'upcoming' or re.search(r'starts at|not started', m.get('status') or '', re.I)
                out[m['id']] = dict(id=m['id'], name=m.get('name') or ' vs '.join(teams), series_name=m.get('series') or '',
                                    dateTimeGMT=st.replace('Z', ''), matchType=m.get('fmt') or '', teams=teams, venue=m.get('venue'),
                                    teamInfo=[dict(name=t.get('name'), shortname=t.get('short'), img=t.get('img')) for t in m.get('teams') or []],
                                    matchStarted=not notstarted, _women=bool(m.get('women')), _src='live')
        return out

    def _series_fmt(self, series):
        """format of a series from the finished/live matches of the same series in live.json (all one format) or None"""
        try:
            L = json.load(open(self.live_json)) if self.live_json else {}
        except Exception:
            return None
        f = {(m.get('fmt') or '') for k in ('recent', 'live') for m in L.get(k, []) or [] if m.get('series') == series and m.get('fmt')}
        return f.pop() if len(f) == 1 else None

    def discover(self, spend=True):
        """refresh the list of tracked fixtures; every candidate ends up in fixtures.json or skipped.json.
        spend=False (match-day refresh): live.json + whatever is in the API cache, no credits."""
        now = now_utc()
        api_get = self.api.get
        if not spend:
            api_get = lambda ep, max_age_h=None, **p: self.api.cached(ep, p, None)
        lo, hi = now - dt.timedelta(hours=5), now + dt.timedelta(days=self.days)
        cands = self._from_live()
        series_ids = {}
        if self.api.enabled or not spend:
            # 1) currentMatches pages (cached 3 h): series ids + venue + hasSquad for matches around now
            off, total = 0, 1
            while off < total and off < 200:
                d = api_get('currentMatches', max_age_h=3, offset=off)
                if not d or d.get('status') != 'success':
                    break
                total = (d.get('info') or {}).get('totalRows', 0) or 0
                for m in d.get('data') or []:
                    sname = m.get('name', '').split(',')[-1].strip()
                    if m.get('series_id'):
                        series_ids.setdefault(m['series_id'], sname)
                    c = cands.get(m.get('id'), {})
                    cands[m['id']] = {**m, **{k: v for k, v in c.items() if k.startswith('_') or (k == 'teams' and v and not any('tbc' in norm(t) for t in v))},
                                      'series_name': c.get('series_name') or sname}
                off += 25
            # 2) watch-listed leagues (weekly search) - catches a league that starts in the next days
            today = now.date()
            for term in WATCH_SEARCH:
                d = self.api.cached('series', dict(offset=0, search=term), 24 * 7)   # v2.1: no spend (live.json lists the next 7 days)
                for s in (d or {}).get('data') or []:
                    yrs = [int(y) for y in re.findall(r'20\d\d', s.get('name', ''))]
                    sd = parse_gmt(s.get('startDate', '') + 'T00:00:00') if re.match(r'\d{4}-\d\d-\d\d', s.get('startDate', '')) else None
                    if yrs and max(yrs) >= today.year - 1 and sd and today - dt.timedelta(days=80) <= sd.date() <= today + dt.timedelta(days=self.days):
                        series_ids.setdefault(s['id'], s.get('name', ''))
            # 3) series_info for series with a match in the window, soonest first, capped per day
            first = {}
            for m in cands.values():
                t0 = parse_gmt(m.get('dateTimeGMT', ''))
                if m.get('series_id') and t0 and lo <= t0 <= hi:
                    first[m['series_id']] = min(first.get(m['series_id'], t0), t0)
            by_name = {v: k for k, v in series_ids.items()}
            for m in cands.values():   # live.json rows carry only the series name
                t0 = parse_gmt(m.get('dateTimeGMT', ''))
                sid = m.get('series_id') or by_name.get(m.get('series_name'))
                if sid and t0 and lo <= t0 <= hi:
                    first[sid] = min(first.get(sid, t0), t0)
            for sid in sorted(set(series_ids) | set(first), key=lambda k: first.get(k, hi + dt.timedelta(days=30))):
                fresh = self.api.cached('series_info', dict(offset=0, id=sid), 20)
                stale_tbc = fresh is not None and any(
                    lo <= (parse_gmt(x.get('dateTimeGMT', '')) or lo - dt.timedelta(1)) <= hi and any('tbc' in norm(t) for t in x.get('teams') or [])
                    for x in (fresh.get('data') or {}).get('matchList') or [])
                if fresh is None and sid not in first:
                    continue   # no match of this series in the window: don't spend
                if not spend:
                    d = self.api.cached('series_info', dict(offset=0, id=sid), None)
                elif fresh is None or (stale_tbc and self.api.cached('series_info', dict(offset=0, id=sid), 4) is None):
                    if self._disc_spent() + 1 > DISC_CAP:
                        self.log.append(f'discovery: daily cap {DISC_CAP} reached, series {series_ids.get(sid, sid)} from cache/live.json only')
                        d = self.api.cached('series_info', dict(offset=0, id=sid), None)
                    else:
                        d = self.api.get('series_info', max_age_h=None if stale_tbc else 20, offset=0, id=sid)
                else:
                    d = fresh
                if not d or d.get('status') != 'success':
                    continue
                info = (d.get('data') or {}).get('info') or {}
                for m in (d.get('data') or {}).get('matchList') or []:
                    c = cands.get(m.get('id'), {})
                    teams = c.get('teams') if c.get('teams') and not any('tbc' in norm(t) for t in c['teams']) else m.get('teams')
                    cands[m['id']] = {**m, **{k: v for k, v in c.items() if k.startswith('_')}, 'teams': teams or [],
                                      'series_name': info.get('name') or c.get('series_name') or series_ids.get(sid, ''), 'series_id': sid,
                                      'teamInfo': m.get('teamInfo') or c.get('teamInfo') or []}
        else:
            self.log.append('no API key: discovery from live.json only')
        added = 0
        for m in cands.values():
            t0 = parse_gmt(m.get('dateTimeGMT', ''))
            if not t0 or m.get('matchEnded'):
                continue
            if t0 < lo:
                if m.get('_src') == 'live' and m['id'] not in self.fx and t0 >= now - dt.timedelta(days=5):
                    self.skip(m, 'started')   # already live when it reached our list: no pre-match prediction
                continue
            if t0 > hi:
                if t0 <= now + dt.timedelta(days=8):
                    self.skip(m, 'later')
                continue
            rec = self.resolve(m)
            if rec is None:
                self.fx.pop(m['id'], None)
                continue
            if rec.get('match_started') and m['id'] not in self.fx:
                self.skip(m, 'started'); continue
            old = self.fx.get(m['id'], {})
            for k in ('squads', 'toss', 'xi', 'squad_src', 'xi_src', 'status_checks', 'squad_tried', 'post_toss_squad_done'):
                if k in old:
                    rec[k] = old[k]
            if old.get('teams') and old['teams'] != rec['teams']:
                for k in ('squads', 'xi', 'squad_src', 'xi_src', 'squad_tried'):
                    rec.pop(k, None)   # teams changed (TBC resolved / swapped): squads no longer valid
            if m['id'] not in self.fx:
                added += 1
            rec['has_squad'] = rec['has_squad'] or bool(old.get('has_squad'))
            self.fx[m['id']] = {**old, **rec}
            self.skipped.pop(m['id'], None)
        self.log.append(f'discovery: {len(cands)} candidates, {len(series_ids)} series, {added} new fixtures, {len(self.fx)} tracked, '
                        f'{len(self.skipped)} with a reason; discovery credits today {self._disc_spent()}/{DISC_CAP}')

    def resolve(self, m):
        """cricapi match -> fixture record (format group, gender, canonical teams, source data group) or None (+ reason)."""
        name, sname = m.get('name', ''), m.get('series_name', '')
        teams = m.get('teams') or []
        women = bool(m.get('_women')) or bool(WOMEN.search(f"{sname} {' '.join(teams)}"))
        gender = 'female' if women else 'male'
        m['_women'] = women
        txt = f'{name} {sname} {" ".join(teams)}'
        x = UNSUPPORTED.search(txt)
        if x:
            self.skip(m, 'unsupported', x.group(0)); return None
        fg = detect_fg(m.get('matchType'), name, sname) or detect_fg(self._series_fmt(sname), '', '')
        m['_fg'] = fg
        if len(teams) != 2 or any(norm(t) in ('tbc', 'tba', 'tbd') or 'winner' in norm(t) or 'loser' in norm(t) for t in teams):
            self.skip(m, 'tbc'); return None
        if fg is None:
            self.skip(m, 'format_unknown'); return None
        ev, tier = classify(sname)
        # source data group: this format if both teams have history in it, else another format (proxy), else partial
        src = None
        for sfg in (fg,) + tuple(x for x in FGS if x != fg):
            ci = [self.known.team(t, None, sfg, gender, 'international') for t in teams]
            if all(ci):
                src, ct, tt = sfg, ci, 'international'; break
            cc = [self.known.team(t, ev, sfg, gender, 'club') for t in teams]
            if all(cc) and not any(ci):
                src, ct, tt = sfg, cc, 'club'; break
        partial = None
        if src is None:
            for sfg in (fg,) + tuple(x for x in FGS if x != fg):
                for tt in ('international', 'club'):
                    c = [self.known.team(t, ev if tt == 'club' else None, sfg, gender, tt) for t in teams]
                    if any(c):
                        partial = (sfg, [ci or clean_team(t) for ci, t in zip(c, teams)], tt, [t for ci, t in zip(c, teams) if not ci]); break
                if partial:
                    break
            if partial is None:
                self.skip(m, 'no_data', ' aur '.join(clean_team(t) for t in teams)); return None
            src, ct, tt, missing = partial
        if tt == 'international':
            event = re.sub(r',?\s*20\d\d(-\d\d)?$', '', sname).strip()
            tier = 'T20I_full' if all(c in FULL for c in ct) else 'T20I_assoc'
        else:
            event = ev or re.sub(r',?\s*20\d\d(-\d\d)?$', '', sname).strip()
            tier = tier or 'other_league'
        nm = m.get('name') or ''
        if 'tbc' in norm(nm.split(',')[0]):   # series list still says 'Tbc vs Tbc' but live.json has the teams
            nm = f"{teams[0]} vs {teams[1]}" + (nm[nm.index(','):] if ',' in nm else '')
        rec = dict(id=m['id'], name=nm, series=sname, series_id=m.get('series_id'), start=m.get('dateTimeGMT'),
                   venue_raw=m.get('venue'), venue_key=self.known.venue(m.get('venue')), api_teams=teams, teams=ct,
                   fmt=FMT_CODE[(src, tt)], target_fmt=FMT_CODE[(fg, tt)], fg=fg, src_fg=src, proxy=src != fg, gender=gender,
                   team_type=tt, event=event, tier=tier, match_started=bool(m.get('matchStarted')),
                   match_ended=bool(m.get('matchEnded')), has_squad=bool(m.get('hasSquad')),
                   missing_teams=partial[3] if partial else [],
                   team_img={ti.get('name'): ti.get('img') for ti in m.get('teamInfo') or []},
                   team_short={ti.get('name'): ti.get('shortname') for ti in m.get('teamInfo') or []})
        return rec

    def _mk(self, m, sname, sid, ev, tier):
        teams = m['teams']
        if ev:   # league
            ct = [self.known.team(t, ev) for t in teams]
            fmt, team_type, event = 'T20', 'club', ev
        else:    # T20I only when both are international sides in our data
            ct = [self.known.team(t) for t in teams]
            if not all(ct) and not re.search(r't20i', sname + ' ' + m.get('name', ''), re.I):
                return None
            fmt, team_type, event = 'T20I', 'international', re.sub(r',?\s*20\d\d(-\d\d)?$', '', sname).strip()
            full = {'India', 'Australia', 'England', 'South Africa', 'New Zealand', 'Pakistan', 'Sri Lanka', 'West Indies',
                    'Bangladesh', 'Afghanistan', 'Zimbabwe', 'Ireland'}
            tier = 'T20I_full' if all(c in full for c in ct) else 'T20I_assoc'
        if not all(ct):
            return None
        return dict(id=m['id'], name=m.get('name'), series=sname, series_id=sid, start=m.get('dateTimeGMT'),
                    venue_raw=m.get('venue'), venue_key=self.known.venue(m.get('venue')), api_teams=teams, teams=ct,
                    fmt=fmt, team_type=team_type, event=event, tier=tier, match_started=bool(m.get('matchStarted')),
                    match_ended=bool(m.get('matchEnded')), has_squad=bool(m.get('hasSquad')),
                    team_img={ti.get('name'): ti.get('img') for ti in m.get('teamInfo') or []},
                    team_short={ti.get('name'): ti.get('shortname') for ti in m.get('teamInfo') or []})

    def add_manual(self, path):
        """fixtures typed in by hand (manual_fixtures.json: [{series, teams:[a,b], start (UTC ISO), venue}]) - used when the
        API key is missing or a league is not in the API; dropped when the API lists the same match."""
        try:
            rows = json.load(open(path))
        except Exception:
            return
        now = now_utc(); n = 0
        api = [f for f in self.fx.values() if not f.get('manual')]
        for r in rows:
            t0 = parse_gmt(r.get('start', ''))
            if not t0 or not (now - dt.timedelta(hours=5) <= t0 <= now + dt.timedelta(days=self.days)):
                continue
            ev, tier = classify(r.get('series', ''))
            mid = 'manual-' + t0.strftime('%Y%m%d%H%M') + '-' + norm(r['teams'][0]).replace(' ', '')[:12] + '-' + norm(r['teams'][1]).replace(' ', '')[:12]
            dup = any(sorted(f['teams']) == sorted(self.known.team(t, ev) or t for t in r['teams'])
                      and abs((parse_gmt(f['start']) - t0).total_seconds()) < 12 * 3600 for f in api)
            if dup:
                self.fx.pop(mid, None); continue
            m = dict(id=mid, name=r.get('name') or f"{r['teams'][0]} vs {r['teams'][1]}, {r.get('series', '')}", matchType='t20',
                     dateTimeGMT=t0.strftime('%Y-%m-%dT%H:%M:%S'), venue=r.get('venue'), teams=r['teams'], teamInfo=[])
            m['series_name'] = r.get('series', '')
            rec = self.resolve(m)
            if rec is None:
                continue
            rec['manual'] = True
            old = self.fx.get(mid, {})
            self.fx[mid] = {**old, **rec}; n += 1
        if n:
            self.log.append(f'manual fixtures: {n} in window')

    def prune(self):
        now = now_utc()
        for k in list(self.fx):
            t0 = parse_gmt(self.fx[k].get('start', ''))
            if t0 is None or t0 < now - dt.timedelta(hours=10):
                del self.fx[k]

    def upcoming(self):
        now = now_utc()
        out = [f for f in self.fx.values() if parse_gmt(f['start']) and parse_gmt(f['start']) >= now - dt.timedelta(hours=5)
               and not f.get('match_ended') and not is_not_t20(f)]
        return sorted(out, key=lambda f: f['start'])

    # ------------------------------------------------------------ squads
    @staticmethod
    def _players(team_obj):
        out = []
        for p in team_obj.get('players') or []:
            if not p.get('name'):
                continue
            flags = {k: v for k, v in p.items() if re.search(r'play|xi|sub|bench|impact', k, re.I)}
            out.append(dict(api_id=p.get('id'), name=p['name'], role=p.get('role'), bat=p.get('battingStyle'),
                            bowl=p.get('bowlingStyle'), country=p.get('country'), img=p.get('playerImg'), flags=flags))
        return out

    def _assign(self, f, team_lists, src):
        """team_lists: list of (api team name, players). -> f['squads'] {canonical team: players}"""
        sq = {}
        for tname, pl in team_lists:
            for api_t, ct in zip(f['api_teams'], f['teams']):
                if norm(tname) == norm(api_t) or SequenceMatcher(None, norm(tname), norm(api_t)).ratio() >= 0.85 \
                        or (f['team_short'].get(api_t) and norm(tname) == norm(f['team_short'][api_t])):
                    sq[ct] = pl
        if len(sq) == 2:
            f['squads'], f['squad_src'] = sq, src
            return True
        return False

    def fetch_squads(self, reserve=24):
        """one squad per match (series_squad covers every match of a series when the plan allows it)."""
        prio = {'IPL': 0, 'T20I_full': 1, 'major': 2, 'T20I_assoc': 3}
        todo = [f for f in self.upcoming() if not f.get('squads') and not f.get('match_started') and not f.get('manual')]
        # soonest first (12-hour buckets), then competition priority
        todo.sort(key=lambda f: (int(((parse_gmt(f['start']) or now_utc()) - now_utc()).total_seconds() // 43200), prio.get(f['tier'], 9), f['start']))
        done_series = {}
        for f in todo:
            if not self.api.enabled:
                break
            tried = parse_gmt(f.get('squad_tried', '')) if f.get('squad_tried') else None
            if tried and now_utc() - tried < dt.timedelta(hours=6):
                continue   # not announced at the last try: retry at most every 6 h
            if not f.get('has_squad'):
                self.log.append(f"squads: {f['name']}: API reports no squad yet (hasSquad false) - no credits spent, recent-XI pool")
                continue   # match_squad returns data:[] for 10 credits when hasSquad is false (seen 18 Dec: 5 x 10 credits wasted)
            t0 = parse_gmt(f['start'])
            if t0 - now_utc() > dt.timedelta(hours=40):
                continue   # squads are usually announced late; don't spend credits days ahead
            if self.api.hits_today() + 10 > self.api.budget - reserve:
                self.log.append(f"squads: budget reserve reached, {f['name']} uses recent-XI pool")
                continue
            ok = False
            if self.learn.get('series_squad', True) is not False:
                d = done_series.get(f['series_id']) or self.api.get('series_squad', max_age_h=48, id=f['series_id'])
                done_series[f['series_id']] = d
                if d and d.get('status') == 'success' and d.get('data'):
                    self.learn['series_squad'] = True
                    ok = self._assign(f, [(t.get('teamName', ''), self._players(t)) for t in d['data']], 'series_squad')
                elif d is not None:
                    self.learn['series_squad'] = False
                    self.learn['series_squad_reason'] = str(d.get('reason') or d.get('status'))[:200]
            if not ok:
                d = self.api.get('match_squad', max_age_h=48, id=f['id'])
                if d and d.get('status') == 'success' and d.get('data'):
                    ok = self._assign(f, [(t.get('teamName', ''), self._players(t)) for t in d['data']], 'match_squad')
                    self._schema('match_squad', d)
            f['squad_tried'] = now_utc().strftime('%Y-%m-%dT%H:%M:%S')
            self.log.append(f"squads: {f['name']} -> {f.get('squad_src') if ok else 'not available'}")

    def _schema(self, ep, d):
        try:
            data = d.get('data')
            if isinstance(data, list) and data and isinstance(data[0], dict):
                pk = sorted({k for t in data for p in (t.get('players') or []) for k in p})
                self.learn.setdefault('schema', {})[ep] = {'team_keys': sorted(data[0].keys()), 'player_keys': pk}
            elif isinstance(data, dict):
                self.learn.setdefault('schema', {})[ep] = {'keys': sorted(data.keys())}
        except Exception:
            pass

    # ------------------------------------------------------------ toss + XI (match-day refresh)
    def toss_window(self, f, now=None):
        now = now or now_utc()
        t0 = parse_gmt(f['start'])
        return t0 - dt.timedelta(minutes=75) <= now <= t0 + dt.timedelta(minutes=40)

    def update_toss(self):
        n = 0
        for f in self.upcoming():
            if f.get('manual') or f.get('xi') or not self.toss_window(f) or not self.api.enabled:
                continue
            if f.get('status_checks', 0) >= 5:
                continue
            if not toss_worth(f, self.api.usage.get('by_endpoint', {})):
                continue   # 1 credit per check: only matches whose XI can arrive (squad listed) or top competitions, capped per day
            if f.get('toss') and (f.get('post_toss_squad_done') or self.learn.get('post_toss_squad_useful') is False):
                continue   # toss known and no XI source left to try
            d = self.api.get('match_info', max_age_h=None, offset=0, id=f['id'])
            f['status_checks'] = f.get('status_checks', 0) + 1
            n += 1
            if not d or d.get('status') != 'success':
                continue
            m = d.get('data') or {}
            self._schema('match_info', d)
            f['match_started'] = bool(m.get('matchStarted')); f['match_ended'] = bool(m.get('matchEnded'))
            if 'hasSquad' in m:
                f['has_squad'] = bool(m.get('hasSquad'))
            tw = m.get('tossWinner')
            if tw:
                ct = next((c for a, c in zip(f['api_teams'], f['teams']) if norm(a) == norm(tw) or SequenceMatcher(None, norm(a), norm(tw)).ratio() > 0.85), None)
                f['toss'] = dict(winner=ct, winner_raw=tw, choice=(m.get('tossChoice') or '').lower())
            # playing XI inside match_info (if the API ever exposes it)
            xi = self._xi_from_obj(m, f)
            if xi:
                f['xi'], f['xi_src'] = xi, 'match_info'
            elif f.get('toss') and not f.get('post_toss_squad_done') and (self.learn.get('post_toss_squad_useful') is True or (
                    self.learn.get('post_toss_squad_useful') is None and self.learn.get('post_toss_squad_tries', 0) < 3)):
                f['post_toss_squad_done'] = True
                if f.get('has_squad') and self.api.hits_today() + 10 <= self.api.budget:
                    d2 = self.api.get('match_squad', max_age_h=None, id=f['id'])
                    if d2 and d2.get('status') == 'success' and d2.get('data'):
                        self._schema('match_squad', d2)
                        lists = [(t.get('teamName', ''), self._players(t)) for t in d2['data']]
                        xi = self._xi_from_lists(lists, f)
                        tries = self.learn.get('post_toss_squad_tries', 0) + 1
                        self.learn['post_toss_squad_tries'] = tries
                        if xi:
                            f['xi'], f['xi_src'] = xi, 'match_squad_post_toss'
                            self.learn['post_toss_squad_useful'] = True
                        elif tries >= 3 and not self.learn.get('post_toss_squad_useful'):
                            self.learn['post_toss_squad_useful'] = False
            self.log.append(f"toss check {f['name']}: toss={f.get('toss')}, xi={'yes' if f.get('xi') else 'no'}")
        return n

    def _xi_from_lists(self, lists, f):
        tmp = dict(f); tmp['team_short'] = f.get('team_short', {})
        xi = {}
        for tname, pl in lists:
            flagged = [p for p in pl if any(str(v).lower() in ('true', '1', 'yes', 'playing') for k, v in p['flags'].items()
                                            if not re.search(r'sub|bench', k, re.I))]
            chosen = flagged if 11 <= len(flagged) <= 12 else (pl if 11 <= len(pl) <= 12 else None)
            if chosen:
                for api_t, ct in zip(f['api_teams'], f['teams']):
                    if norm(tname) == norm(api_t) or SequenceMatcher(None, norm(tname), norm(api_t)).ratio() >= 0.85:
                        xi[ct] = [p['name'] for p in chosen]
        return xi if len(xi) == 2 else None

    def _xi_from_obj(self, m, f):
        for k, v in m.items():
            if re.search(r'playing|xi|lineup', k, re.I) and isinstance(v, list) and len(v) == 2 and all(isinstance(t, dict) for t in v):
                lists = [(t.get('teamName') or t.get('name') or '', self._players(t)) for t in v]
                return self._xi_from_lists(lists, f)
        return None
