"""Frozen prediction archive + actual fantasy points (prediction vs actual).

pred_archive.json (state dir; published as release assets pred_archive.json.gz + predictions_history.json):
  schema 3, one entry per match id, kept 60 days by start time. Each entry holds up to TWO snapshots in entry['v']:
    'pre'  : before the lineup (pre-toss: announced squad or each team's recent-XI pool) - Best XI, C/VC, bankers, 20 teams
    'post' : after the lineup (confirmed playing XIs, post-toss)
  each with its own publish timestamp ('snap'), lineup, players, combos and actual points ('act').
  kind  'live'     : snapshots PUBLISHED BEFORE THE SCHEDULED START. A snapshot is rewritten by every predictions run while
                     now < start (latest version of that variant wins) and never touched after the start.
                     A match with no post snapshot simply had no confirmed XI before the start.
        'live_v1'  : migrated from the v1 predictions_history.json (Best XI + C/VC only; the old code could write it up to
                     15 min after the start - the model still only used pre-match data).
        'backfill' : made AFTER the match by engine/predict/backfill.py with models trained only on matches before the
                     backfill window and features strictly before the match date ("Backfilled ... sirf pre-match data se").
                     post = the real XIs (known at the toss, no batting order), pre = recent-XI pools.
  act   actual Dream11 points (per format) from Cricsheet once the match is published there (src 'cricsheet', final).
        live.json only carries team totals and any CricketData scorecard costs credits, so there is no provisional source.
No API calls here: everything comes from predictions.json output and the Cricsheet points tables (fp.parquet).
"""
import os, json, gzip, datetime as dt
import numpy as np, pandas as pd

SCHEMA = 3
ACT_V = 3          # bump to recompute stored actuals after a change in how they are computed
KEEP_DAYS = 60
FNAME = 'pred_archive.json'
VARS = ('pre', 'post')
LABELS = {'live': 'Live prediction (match se pehle publish hua)',
          'live_v1': 'Live prediction (match se pehle publish hua; sirf Best XI + C/VC archive hua)',
          'backfill': 'Backfilled (match ke baad banaya, sirf pre-match data se)',
          'pre': 'Lineup se pehle', 'post': 'Lineup ke baad'}
PKEYS = ('n', 't', 'r', 'x', 'p', 'p3', 'lo', 'u', 'bk', 'up', 'xi', 'c', 'pid')
CKEYS = ('p', 'c', 'v', 'l', 'x', 'h', 'f')
META = ('id', 'start', 'name', 'series', 'venue', 'venue_key', 'tier', 'fmt', 'fg', 'gender', 'src_fg', 'proxy', 'acc', 'event',
        'team_type', 'toss', 'tc')
SNAPK = ('lineup', 'variant', 'xi_pts', 'batting_order', 'model_used')


def _now():
    return dt.datetime.now(dt.timezone.utc).replace(tzinfo=None)


def _iso(t):
    return t.strftime('%Y-%m-%dT%H:%M:%SZ')


def _ts(s):
    if not s:
        return None
    s = str(s).replace('Z', '')
    for f in ('%Y-%m-%dT%H:%M:%S', '%Y-%m-%dT%H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d'):
        try:
            return dt.datetime.strptime(s[:19] if 'T' in s or ' ' in s else s, f)
        except ValueError:
            continue
    return None


def _var_of(lineup, variant=None):
    return 'post' if (variant == 'post' or lineup == 'confirmed') else 'pre'


# ------------------------------------------------------------------ load / save
def _from_flat(v):
    """schema-2 (one snapshot) / v1 entry -> schema-3 entry"""
    snap = {k: v.get(k) for k in SNAPK}
    snap.update(snap=v.get('snap'), players=v.get('players', []), combos=v.get('combos', []))
    var = _var_of(v.get('lineup'), v.get('variant'))
    e = {k: v.get(k) for k in META}
    e.update(teams=v.get('teams', []), kind=v.get('kind', 'live'), v={var: snap})
    for k in ('cs_mid', 'bf'):
        if k in v:
            e[k] = v[k]
    return e


def load(state):
    p = os.path.join(state, FNAME)
    a = None
    try:
        a = json.load(open(p))
    except Exception:
        pass
    if a and a.get('schema') == SCHEMA:
        return a
    out = {'schema': SCHEMA, 'matches': {}}
    if a and a.get('schema') == 2:   # short-lived one-snapshot format (18 Dec 2026)
        for k, v in a.get('matches', {}).items():
            out['matches'][k] = _from_flat(v)
        print(f'[archive] migrated {len(out["matches"])} schema-2 entries')
        return out
    # one-time migration of the v1 file (Best XI + C/VC of each match, kept since 17 Dec 2026)
    try:
        h = json.load(open(os.path.join(state, 'predictions_history.json')))
        for k, v in h.get('matches', {}).items():
            if not v.get('players'):
                continue
            ps = [dict(n=x.get('n'), t=x.get('t', 0), r=x.get('r') or 'BAT', x=x.get('x'), p=x.get('p'), xi=True, c=x.get('c'), pid=x.get('pid'))
                  for x in v['players']]
            flat = dict(id=k, start=v['start'] if str(v['start']).endswith('Z') else v['start'] + 'Z', name=v.get('name'),
                        series=v.get('series'), teams=[dict(name=t, short='') for t in v.get('teams', [])], venue=v.get('venue'),
                        lineup=v.get('lineup'), variant=_var_of(v.get('lineup')), xi_pts=v.get('xi_pts'),
                        kind='live_v1', snap=None, players=ps, combos=[])
            out['matches'][k] = _from_flat(flat)
            for sn in out['matches'][k]['v'].values():
                sn['v1'] = True
        print(f'[archive] migrated {len(out["matches"])} v1 entries')
    except Exception:
        pass
    return out


def save(a, state, out_dir=None):
    """state/pred_archive.json (+ .gz for the app) and the v1-compatible predictions_history.json (app <= 2.0.1)."""
    t = _now()
    cut = t - dt.timedelta(days=KEEP_DAYS)
    a['matches'] = {k: v for k, v in a['matches'].items() if (_ts(v.get('start')) or t) >= cut}
    dedupe(a)
    a['track'] = track(a)
    a['updated'] = _iso(t)
    a['labels'] = LABELS
    s = json.dumps(a, separators=(',', ':'), ensure_ascii=False)
    for d in {state, out_dir or state}:
        open(os.path.join(d, FNAME), 'w').write(s)
        with gzip.open(os.path.join(d, FNAME + '.gz'), 'wb', compresslevel=9) as g:
            g.write(s.encode())
    v1 = {'schema': 1, 'updated': a['updated'], 'matches': {}}
    for k, v in a['matches'].items():
        if v['kind'] not in ('live', 'live_v1'):
            continue
        sn = v['v'].get('post') or v['v'].get('pre')
        v1['matches'][k] = dict(id=k, start=v['start'], name=v.get('name'), series=v.get('series'), teams=[x['name'] for x in v['teams']],
                                venue=v.get('venue'), lineup=sn.get('lineup'), xi_pts=sn.get('xi_pts'),
                                players=[dict(n=x['n'], t=x['t'], pid=x.get('pid'), x=x.get('x'), p=x.get('p'), c=x.get('c'), r=x.get('r'))
                                         for x in sn['players'] if x.get('xi')])
    for d in {state, out_dir or state}:
        json.dump(v1, open(os.path.join(d, 'predictions_history.json'), 'w'), separators=(',', ':'), ensure_ascii=False)
    return len(s)


def dedupe(a):
    """the same fixture under a hand-typed 'manual-' id and the CricketData id: keep the API one; take over missing snapshots."""
    ms = a['matches']
    seen = {}
    for k, v in sorted(ms.items(), key=lambda kv: (kv[0].startswith('manual-'), kv[1].get('kind') == 'backfill')):
        st = _ts(v.get('start'))
        key = frozenset(x['name'] for x in v.get('teams', []))
        dup = next((k2 for k2, (key2, st2) in seen.items() if key2 == key and st and st2 and abs((st - st2).total_seconds()) < 4 * 3600), None)
        if dup is not None:
            if v.get('kind') == ms[dup].get('kind'):
                for var, sn in v['v'].items():
                    ms[dup]['v'].setdefault(var, sn)
            del ms[k]
            continue
        seen[k] = (key, st)


# ------------------------------------------------------------------ snapshots
def snap_of(m, snap):
    """compact snapshot from one predictions.json match (drivers / context dropped)."""
    ps = [{k: p[k] for k in PKEYS if p.get(k) is not None} for p in m['players']]
    for p in ps:
        if not p.get('xi'):
            p.pop('xi', None)
    s = {k: m.get(k) for k in SNAPK}
    s.update(snap=_iso(snap), players=ps, combos=[{k: c[k] for k in CKEYS if k in c} for c in (m.get('combos') or [])])
    return s


def entry(m, kind, snap):
    e = {k: m.get(k) for k in META}
    e['teams'] = [dict(name=t['name'], short=t.get('short') or '', api=t.get('api')) for t in m['teams']]
    e.update(kind=kind, v={_var_of(m.get('lineup'), m.get('variant')): snap_of(m, snap)})
    return e


def snapshot(a, matches, now=None):
    """store every prediction of this run whose match has not reached its scheduled start yet, as its pre- or post-lineup
    snapshot (the latest version of each variant before the start wins)."""
    now = now or _now()
    n = {'pre': 0, 'post': 0}
    for m in matches:
        st = _ts(m.get('start'))
        if st is None or now >= st:
            continue   # started (or unknown start): the archived pre-start snapshots stay frozen
        var = _var_of(m.get('lineup'), m.get('variant'))
        old = a['matches'].get(m['id'])
        if old and old.get('kind') == 'backfill':
            continue
        if not old or old.get('kind') != 'live':
            keep = old['v'] if old and old.get('kind') == 'live_v1' else {}
            old = entry(m, 'live', now)
            for var2, sn in keep.items():   # a migrated v1 snapshot of the other variant stays
                old['v'].setdefault(var2, dict(sn, v1=True))
            a['matches'][m['id']] = old
        else:
            for k in META:
                if k not in ('id', 'start') and m.get(k) is not None:
                    old[k] = m.get(k)
            old['start'] = m['start']
            old['teams'] = [dict(name=t['name'], short=t.get('short') or '', api=t.get('api')) for t in m['teams']]
            old['v'][var] = snap_of(m, now)
        n[var] += 1
    print(f'[archive] pre-start snapshots written: pre {n["pre"]}, post {n["post"]}; {len(a["matches"])} archived')


def same_day(st, d):
    """could a fixture starting at UTC time st be the Cricsheet match dated d (local date)? (same rule as _find_mid)"""
    if st is None:
        return False
    k = (d - st.date()).days
    return k == 0 or (k == 1 and st.hour >= 10) or (k == -1 and st.hour <= 11)


def merge_backfill(a, path):
    """add backfilled entries for matches with no live snapshot (never replaces a live one)."""
    try:
        bf = json.load(open(path))
    except Exception:
        return 0
    if bf.get('schema') != SCHEMA:
        print('[archive] pred_backfill.json has an old schema - ignored'); return 0
    n = 0
    live_keys = [(frozenset(x['name'] for x in v['teams']), _ts(v['start'])) for v in a['matches'].values() if v['kind'] != 'backfill']
    for k, v in bf.get('matches', {}).items():
        if k in a['matches']:
            continue
        key, st = frozenset(x['name'] for x in v['teams']), _ts(v['start'])
        if any(key == k2 and st and same_day(s2, st.date()) for k2, s2 in live_keys):
            continue
        a['matches'][k] = v; n += 1
    print(f'[archive] backfill entries added: {n}')
    return n


# ------------------------------------------------------------------ actuals
def fmt_key(v):
    fg = v.get('fg')
    if not fg:
        f = (v.get('fmt') or '').upper()
        fg = 'OD' if f in ('ODI', 'LISTA', 'ODM') else ('MD' if f in ('TEST', 'FC', 'MDM') else 'T20')
    g = v.get('gender') or ('female' if 'women' in (v.get('name') or '').lower() else 'male')
    return f'{fg}_{g}'


def _find_mid(v, ctx):
    """Cricsheet match for an archive entry: same two teams; Cricsheet's (local) date within the plausible offset of the UTC start."""
    if v.get('cs_mid'):
        return v['cs_mid']
    st = _ts(v.get('start'))
    if st is None or len(v.get('teams', [])) < 2:
        return None
    names = {v['teams'][0]['name'], v['teams'][1]['name']}
    c = ctx[(ctx.team1.isin(names)) & (ctx.team2.isin(names)) & (ctx.team1 != ctx.team2)]
    if not len(c):
        return None
    d0 = pd.Timestamp(st.date())
    allowed = [0]
    if st.hour >= 10:
        allowed.append(1)     # east of UTC: local date can be the next day
    if st.hour <= 11:
        allowed.append(-1)    # west of UTC (Americas): local date can be the previous day
    c = c[((c.mdate - d0).dt.days).isin(allowed)]
    if not len(c):
        return None
    c = c.assign(_d=(c.mdate - d0).dt.days.abs()).sort_values('_d')
    return str(c.match_id.iloc[0])


def _role_from_match(r, fg):
    q = {'T20': 12, 'OD': 24, 'MD': 36}.get(fg, 12)
    if r.stumpings > 0:
        return 'WK'
    if r.balls_bowled >= q and r.order_listed <= 6:
        return 'AR'
    if r.balls_bowled >= q:
        return 'BOWL'
    return 'BAT'


def _snap_act(sn, pts, allp, names, hteam=None):
    """actual points of one snapshot: per player, hits/11, C/VC, bankers, each team's score."""
    ps = sn['players']
    pids = [p.get('pid') for p in ps]
    topset = {x['pid'] for x in allp[:11]}
    cand_idx = {pid: i for i, pid in enumerate(pids) if pid}
    a_list = [None if (pid is None or pid not in pts) else round(pts[pid]) for pid in pids]
    pa = lambda i: 0.0 if i is None or pids[i] not in pts else float(pts[pids[i]])
    xi = [i for i, p in enumerate(ps) if p.get('xi')]
    hits = sum(1 for i in xi if pids[i] in topset)
    ci = next((i for i, p in enumerate(ps) if p.get('c') == 'C'), None)
    vi = next((i for i, p in enumerate(ps) if p.get('c') == 'VC'), None)
    xi_score = sum(pa(i) for i in xi) + pa(ci) + 0.5 * pa(vi) if len(xi) == 11 else None
    bks = [[i, a_list[i], bool(a_list[i] is not None and a_list[i] >= 30)] for _, i in sorted((p['bk'], i) for i, p in enumerate(ps) if p.get('bk'))]
    csc, chits = [], []
    for c in sn.get('combos') or []:
        if not (len(c.get('p', [])) == 11 and all(0 <= j < len(ps) for j in c['p'])):
            csc.append(None); chits.append(None); continue
        csc.append(round(sum(pa(j) for j in c['p']) + pa(c['c']) + 0.5 * pa(c['v']), 1))
        chits.append(sum(1 for j in c['p'] if pids[j] in topset))
    best = max([s for s in csc if s is not None], default=None)
    # why we missed the hindsight-best team's players: not in our candidate pool, or ranked below our Best XI (rank by exp)
    order = sorted(range(len(ps)), key=lambda i: -(ps[i].get('x') or 0))
    rank = {pids[i]: r + 1 for r, i in enumerate(order) if pids[i]}
    xiset = {pids[i] for i in xi}
    missed = []
    for x in hteam or []:
        if x['pid'] in xiset:
            continue
        if x['pid'] not in cand_idx:
            missed.append([names.get(x['pid'], x['pid']), x['t'], round(x['pts']), 'not_in_pool', None])
        else:
            missed.append([names.get(x['pid'], x['pid']), x['t'], round(x['pts']), 'ranked', rank.get(x['pid'])])
    flops = [[i, a_list[i], round(ps[i].get('x') or 0)] for i in xi if a_list[i] is None or a_list[i] < 15]
    return dict(missed=missed, flops=flops, a=a_list, hits=hits if len(xi) == 11 else None, n_xi=len(xi),
                top=[[cand_idx.get(x['pid'], -1), round(x['pts'])] + ([names.get(x['pid'], x['pid']), x['t']] if x['pid'] not in cand_idx else [])
                     for x in allp[:11]],
                c=[ci, a_list[ci] if ci is not None else None], vc=[vi, a_list[vi] if vi is not None else None],
                xi_score=round(xi_score, 1) if xi_score is not None else None, bk=bks,
                combos=csc, combo_hits=chits, best20=best, best20_i=csc.index(best) if best is not None else None,
                best20_hits=max([h for h in chits if h is not None], default=None),
                avg20=round(float(np.mean([s for s in csc if s is not None])), 1) if any(s is not None for s in csc) else None,
                extra=[[names.get(x['pid'], x['pid']), x['t'], round(x['pts']), x['r'], x['pid']] for x in allp if x['pid'] not in cand_idx])


def compute_actuals(a, groups, names=None, force=False):
    """groups: {fg: (fp, ctx)} Cricsheet points tables (fp.pts = Dream11 points of that format incl. +4 for playing)."""
    import combos as CB
    names = names or {}
    done = 0
    for k, v in a['matches'].items():
        act = v.get('act') or {}
        if act.get('src') == 'cricsheet' and act.get('v') == ACT_V and not force and all('act' in sn for sn in v['v'].values()):
            continue
        key = fmt_key(v); fg, gender = key.split('_')
        if fg not in groups:
            continue
        fp, ctx = groups[fg]
        ctx = ctx[ctx.gender == gender]
        mid = _find_mid(v, ctx)
        if mid is None:
            continue
        cr = ctx[ctx.match_id.astype(str) == mid].iloc[0]
        g = fp[fp.match_id.astype(str) == mid]
        if len(g) < 18:
            continue
        tnames = [x['name'] for x in v['teams']]
        side = {tnames[0]: 0, tnames[1]: 1}
        if cr.result == 'no result':
            v['act'] = dict(src='cricsheet', v=ACT_V, mid=mid, nr=True)
            for sn in v['v'].values():
                sn['act'] = dict(nr=True)
            done += 1; continue
        pts = {r.player_id: float(r.pts) for r in g.itertuples()}
        crole = {}
        for sn in v['v'].values():
            for p in sn['players']:
                if p.get('pid') and p.get('r'):
                    crole.setdefault(p['pid'], p['r'])
        allp = [dict(pid=r.player_id, t=side.get(r.team, 0 if r.team == g.team.iloc[0] else 1), pts=float(r.pts),
                     r=crole.get(r.player_id) or _role_from_match(r, fg)) for r in g.itertuples()]
        allp.sort(key=lambda x: -x['pts'])
        hk, hind = CB.hindsight_best(np.array([x['pts'] for x in allp]), [x['r'] for x in allp], np.array([x['t'] for x in allp]))
        hind = round(hind, 1) if hind == hind else None
        hteam = [allp[j] for j in hk] if hk else []
        v['act'] = dict(src='cricsheet', v=ACT_V, mid=mid, hind=hind, hind_names=[names.get(x['pid'], x['pid']) for x in hteam[:2]],
                        hind_team=[[names.get(x['pid'], x['pid']), x['t'], x['r'], round(x['pts']), x['pid']] for x in hteam],
                        winner=cr.winner_c if isinstance(cr.winner_c, str) else None)
        for sn in v['v'].values():
            o = _snap_act(sn, pts, allp, names, hteam)
            o['share'] = round(o['best20'] / hind, 3) if o['best20'] is not None and hind else None
            o['xi_share'] = round(o['xi_score'] / hind, 3) if o['xi_score'] is not None and hind else None
            sn['act'] = o
        done += 1
    print(f'[archive] actuals computed for {done} matches')
    return done


# ------------------------------------------------------------------ track record
def _stats(sns):
    acts = [s['act'] for s in sns if s.get('act') and s['act'].get('hits') is not None]
    if not acts:
        return None
    h = [x['hits'] for x in acts]
    c = [x['c'][1] or 0 for x in acts if x.get('c') and x['c'][0] is not None]
    bk = [b[2] for x in acts for b in x.get('bk', [])]
    sh = [x['share'] for x in acts if x.get('share') is not None]
    bh = [x['best20_hits'] for x in acts if x.get('best20_hits') is not None]
    return dict(n=len(h), hits=round(float(np.mean(h)), 2), se=round(float(np.std(h, ddof=1) / np.sqrt(len(h))), 2) if len(h) > 1 else None,
                c_pts=round(float(np.mean(c)), 1) if c else None, bk=round(float(np.mean(bk)), 3) if bk else None, bk_n=len(bk),
                share=round(float(np.mean(sh)), 3) if sh else None, best20_hits=round(float(np.mean(bh)), 2) if bh else None,
                n_combos=sum(1 for x in acts if x.get('best20') is not None))


def track(a):
    """{all: {kind: {pre, post}}, by_fmt: {fmt: {kind: {pre, post}}}, missing_post: {kind: n}}; kind live (incl. live_v1) | backfill"""
    es = [v for v in a['matches'].values() if v.get('act', {}).get('src') == 'cricsheet' and not v['act'].get('nr')]
    kind = lambda e: 'backfill' if e['kind'] == 'backfill' else 'live'
    out = {'all': {}, 'by_fmt': {}, 'missing_post': {}}
    for kd in ('live', 'backfill'):
        ks = [e for e in es if kind(e) == kd]
        out['all'][kd] = {var: _stats([e['v'][var] for e in ks if var in e['v']]) for var in VARS}
        out['missing_post'][kd] = sum(1 for e in ks if 'post' not in e['v'])
        for fk in sorted({fmt_key(e) for e in ks}):
            fe = [e for e in ks if fmt_key(e) == fk]
            out['by_fmt'].setdefault(fk, {})[kd] = {var: _stats([e['v'][var] for e in fe if var in e['v']]) for var in VARS}
    return out
