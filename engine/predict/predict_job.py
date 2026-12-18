"""Predictions job (daily 06:00 IST + match-day refresh).

usage: python predict_job.py --mode daily|refresh --state STATE_DIR --models MODELS_DIR --out OUT_DIR
                             --people people.csv --names names.csv [--force]
Inputs: {PREDICT_DIR}/fp.parquet, ctx.parquet, dl.parquet (points.py), STYLES parquet, models/*.txt (train.py).
Writes: OUT/predictions.json (what the app downloads), STATE/player_map.csv (CricketData -> Cricsheet id),
        STATE/fixtures.json, STATE/usage.json, STATE/last_run.json. Prints CHANGED=1 when predictions changed.
Without CRICKETDATA_API_KEY: no API calls; already-tracked fixtures are still predicted (recent-XI pool).
"""
import os, sys, json, argparse, hashlib, datetime as dt
import numpy as np, pandas as pd

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cricapi import CricAPI
from fixtures import Fixtures, Known, parse_gmt, now_utc, reason
from namemap import NameMapper

SCHEMA = 1
GROUP_DIRS = {'T20': os.environ.get('PREDICT_DIR', '/tmp/predict'), 'OD': os.environ.get('PREDICT_DIR_OD', '/tmp/predict_OD'),
              'MD': os.environ.get('PREDICT_DIR_MD', '/tmp/predict_MD')}
FG_LABEL = {'T20': 'T20', 'OD': 'ODI / List-A', 'MD': 'Test / first-class'}
# v2.0 measured numbers (reports/final_model.md; walk-forward, last 987 decided men's T20s, model retrained before each block of 250)
BACKTEST = {'best_xi_hits': 6.55, 'best_xi_hits_se': 0.04, 'captain_top3': 0.32, 'captain_top1': 0.13, 'random_xi_hits': 5.5,
            'form_xi_hits': 6.2, 'spearman': 0.29, 'matches': 987, 'pre_toss_xi_hits': 6.3, 'with_batting_order_rho': 0.30,
            'pct_8plus': 0.22, 'pct_9plus': 0.06, 'ceiling_hits': 7.2,
            'banker_top3_30plus': 0.71, 'banker_top3_50plus': 0.50, 'avg_player_30plus': 0.51, 'avg_player_50plus': 0.32,
            'banker_top3_flop15': 0.17, 'avg_player_flop15': 0.31,
            'combo20_best_share': 0.81, 'combo20_ge80': 0.60, 'combo20_best_hits': 8.0, 'combo10_best_share': 0.79,
            'combo5_best_share': 0.76, 'random20_best_share': 0.77, 'random20_ge80': 0.31, 'single_share': 0.69}

# v2.1 (18 Dec 2026): walk-forward backtests per format group x gender (reports/coverage_formats/report_*.json;
# work/coverage/backtest.py: last N decided matches, model retrained before each block of 100, never sees the test match).
# hits = how many of the real top-11 fantasy scorers are in our Best XI (of 11); pre = before the toss (recent-XI pool).
FORMATS = {
    'T20_male': dict(label="Men's T20 (T20I + leagues)", points='Dream11 classic T20', measured=True, hits=6.55, se=0.04, pre_hits=6.3,
                     random=5.5, form=6.2, matches=987, combo20=8.0),
    'T20_female': dict(label="Women's T20", points='Dream11 classic T20', measured=True, hits=7.13, se=0.06, pre_hits=6.53, pre_se=0.07,
                       random=5.49, form=6.91, matches=500, period='Feb-Dec 2026'),
    'OD_male': dict(label="Men's ODI + List-A", points='Dream11 OD (current)', measured=True, hits=6.33, se=0.05, pre_hits=5.27, pre_se=0.07,
                    random=5.6, form=6.16, matches=500, period='Jul 2025-Dec 2026'),
    'OD_female': dict(label="Women's ODI + List-A", points='Dream11 OD (current)', measured=True, hits=6.61, se=0.06, pre_hits=5.83, pre_se=0.08,
                      random=5.37, form=6.51, matches=300, period='Sep 2024-Dec 2026'),
    'MD_male': dict(label="Men's Test + first-class", points='Dream11 Test (current)', measured=True, hits=6.3, se=0.07, pre_hits=5.28, pre_se=0.08,
                    random=5.41, form=6.15, matches=300, period='Nov 2025-Dec 2026', test_only_hits=6.18, test_only_matches=40),
    'MD_female': dict(label="Women's Test", points='Dream11 Test (current)', measured=False,
                      note="Only 25 women's Tests in our data - uses the men's Test model, accuracy not measured"),
    'proxy': dict(label='Cross-format proxy', measured=False,
                  note="No history in this format for these teams (e.g. Vijay Hazare, CSA 4-day): ranked from the teams' T20/other-format "
                       "record and rescaled to this format's points - accuracy not measured"),
}


CODES = {'Adelaide Strikers': 'STR', 'Brisbane Heat': 'HEA', 'Hobart Hurricanes': 'HUR', 'Melbourne Renegades': 'REN',
         'Melbourne Stars': 'STA', 'Perth Scorchers': 'SCO', 'Sydney Sixers': 'SIX', 'Sydney Thunder': 'THU',
         'Chennai Super Kings': 'CSK', 'Mumbai Indians': 'MI', 'Royal Challengers Bengaluru': 'RCB', 'Kolkata Knight Riders': 'KKR',
         'Delhi Capitals': 'DC', 'Punjab Kings': 'PBKS', 'Rajasthan Royals': 'RR', 'Sunrisers Hyderabad': 'SRH',
         'Lucknow Super Giants': 'LSG', 'Gujarat Titans': 'GT', 'India': 'IND', 'Australia': 'AUS', 'England': 'ENG',
         'South Africa': 'SA', 'New Zealand': 'NZ', 'Pakistan': 'PAK', 'Sri Lanka': 'SL', 'West Indies': 'WI',
         'Bangladesh': 'BAN', 'Afghanistan': 'AFG', 'Zimbabwe': 'ZIM', 'Ireland': 'IRE'}


def short_name(t):
    if t in CODES:
        return CODES[t]
    w = [x for x in t.replace('-', ' ').split() if x[0].isalpha()]
    return ''.join(x[0] for x in w).upper()[:4] if len(w) >= 2 else t[:3].upper()


def load_map(state):
    p = os.path.join(state, 'player_map.csv')
    if os.path.exists(p):
        return pd.read_csv(p, dtype=str)
    return pd.DataFrame(columns=['api_id', 'api_name', 'team', 'player_id', 'cs_name', 'method', 'score', 'first_seen'])


def _rec(g):
    """compact record [matches, runs, balls, outs, balls_bowled, runs_conceded, wkts, avg_pts] from fp rows"""
    if not len(g):
        return None
    return [int(len(g)), int(g.runs.sum()), int(g.balls_faced.sum()), int(g.dismissed.sum()), int(g.balls_bowled.sum()),
            int(g.runs_conceded.sum()), int(g.wkts.sum()), round(float(g.pts.mean()), 1)]


def match_context(fp, f, pids):
    """Per-player context for THIS match from Cricsheet T20 history (men): competition record, at this venue,
    vs this opponent, last 10 T20 innings. Small (~150 B/player); the app adds PvP / vs bowling type from app.db."""
    out = {}
    if not pids:
        return out
    g = fp[fp.player_id.isin(pids)]
    g = g.sort_values(['mdate', 'match_id'], ascending=False)
    teams = f['teams']
    for pid, x in g.groupby('player_id', sort=False):
        team = x.team.iloc[0]
        opp = teams[1] if team == teams[0] else teams[0] if team == teams[1] else None
        comp = x[x.event == f['event']] if f.get('team_type') == 'club' and f.get('event') else x[x.fmt == f.get('fmt', 'T20I')]
        d = {'c': _rec(comp), 'v': _rec(x[x.venue_key == f.get('venue_key')]) if f.get('venue_key') else None,
             'o': _rec(x[x.opp == opp]) if opp else None,
             'f': [[round(float(r.pts)), int(r.runs), int(r.balls_faced), int(r.dismissed), int(r.wkts), int(r.runs_conceded), int(r.balls_bowled), int(r.batted)]
                   for r in x.head(10).itertuples()],
             'n': int(len(x))}
        out[pid] = {k: v for k, v in d.items() if v is not None}
    return out


_DL = None


def team_compare(fp, teams, mdate, styles, n=10):
    """Team phase profile from each team's last n men's T20s before mdate (Cricsheet ball-by-ball):
    bat = runs per over scored in powerplay (1-6) / middle (7-15) / death (16-20); bowl = runs per over conceded;
    pace / spin = [economy, share of wickets] of the team's own bowlers. Small: ~120 B per match."""
    global _DL
    import features as F
    if _DL is None or _DL[0] != (F.OUT, F.GENDER):
        dl = pd.read_parquet(f'{F.OUT}/dl.parquet', columns=['match_id', 'mdate', 'gender', 'batter_id', 'bowler_id', 'ball', 'runs', 'bwk', 'over'])
        dl = dl[dl.gender == F.GENDER]; dl['mdate'] = pd.to_datetime(dl.mdate)
        _DL = ((F.OUT, F.GENDER), dl)
    pp, death = F.FG['pp'], F.FG['death']
    dl = _DL[1]
    spin = set(styles[styles.bowl_type.isin(['off_spin', 'leg_spin', 'left_arm_orthodox', 'left_wrist_spin', 'spin_other'])].player_id)
    pace = set(styles[styles.bowl_type.eq('pace')].player_id)
    out = []
    for t in teams:
        mids = fp[(fp.team == t) & (fp.mdate < mdate)].drop_duplicates('match_id').sort_values('mdate').match_id.tail(n)
        if not len(mids):
            out.append(None); continue
        side = fp[fp.match_id.isin(mids)][['match_id', 'player_id', 'team']]
        x = dl[dl.match_id.isin(mids)].merge(side.rename(columns={'player_id': 'batter_id', 'team': 'bt'}), on=['match_id', 'batter_id'], how='left')
        x['ph'] = np.select([x.over < pp, x.over < death], [0, 1], 2)
        def rpo(d):
            return [round(float(6 * g.runs.sum() / max(g.ball.sum(), 1)), 2) for _, g in d.groupby('ph')] if len(d) else []
        bat, bowl = x[x.bt == t], x[x.bt != t]
        def kind(ids):
            k = bowl[bowl.bowler_id.isin(ids)]
            if k.ball.sum() < 60:
                return None
            return [round(float(6 * k.runs.sum() / max(k.ball.sum(), 1)), 2), round(float(k.bwk.fillna(0).sum() / max(bowl.bwk.fillna(0).sum(), 1)), 3)]
        out.append(dict(n=int(len(mids)), bat=rpo(bat), bowl=rpo(bowl), pace=kind(pace), spin=kind(spin)))
    return out


def xi_order_ok(fp, players, mdate):
    """True when the announced XI lists look like batting order: per team, Spearman between list position and the
    players' average Cricsheet listing position in their last 5 T20s >= 0.5 (an alphabetical/random list fails)."""
    from scipy.stats import spearmanr
    h = fp[fp.mdate < mdate].sort_values('mdate').groupby('player_id').tail(5).groupby('player_id').order_listed.mean()
    for t, pl in players.items():
        x = [(k, h.get(p.get('pid'))) for k, p in enumerate(pl) if p.get('pid') in h.index]
        if len(pl) < 11 or len(x) < 8 or spearmanr([a for a, _ in x], [b for _, b in x]).correlation < 0.5:
            return False
    return True


def update_archive(state, out, matches, sty=None):
    """frozen pre-start snapshots + backfilled entries + actual points from Cricsheet (engine/predict/archive.py)."""
    import archive
    A = archive.load(state)
    archive.snapshot(A, matches)
    archive.merge_backfill(A, os.path.join(state, 'pred_backfill.json'))
    cut = (now_utc() - dt.timedelta(days=archive.KEEP_DAYS + 3)).strftime('%Y-%m-%d')
    groups = {}
    for fg, d in GROUP_DIRS.items():
        try:
            fp = pd.read_parquet(f'{d}/fp.parquet', columns=['match_id', 'mdate', 'gender', 'team', 'player_id', 'order_listed', 'balls_bowled', 'stumpings', 'pts'])
            ctx = pd.read_parquet(f'{d}/ctx.parquet', columns=['match_id', 'mdate', 'gender', 'team1', 'team2', 'result', 'winner_c'])
            for x in (fp, ctx):
                x['mdate'] = pd.to_datetime(x.mdate)
            groups[fg] = (fp[fp.mdate >= cut], ctx[ctx.mdate >= cut])
        except Exception as e:
            print(f'[archive] no {fg} points table: {e}')
    names = archive_names(sty)
    archive.compute_actuals(A, groups, names)
    try:   # daily post-mortem: patterns in what we got right / wrong ("Kya seekha" in the app)
        import learning
        L = learning.learn(A)
        A['learn'] = dict(updated=L['updated'], matches=L['matches'], bullets=L['bullets'], by_var=L['tables'].get('by_var'),
                          roles=L['tables'].get('roles'), missed=L['tables'].get('missed'))
        gate = None
        gp = os.path.join(state, 'model_gate.json')
        if os.path.exists(gp):
            gate = json.load(open(gp))
            A['learn']['model_gate'] = {k: v.get('decision') for k, v in gate.get('groups', {}).items()}
            A['learn']['model_gate_at'] = gate.get('checked_at')
        learning.write(state, L, os.environ.get('LEARN_MD'), gate)
        print('[learning]', ' | '.join(L['bullets']))
    except Exception as e:
        import traceback; traceback.print_exc()
    n = archive.save(A, state, out)
    print(f'[archive] saved {len(A["matches"])} matches, {n} B; track {json.dumps(A["track"]["all"])}')


def archive_names(sty=None):
    names = {}
    try:
        pc = os.environ.get('PEOPLE_CSV')
        if pc and os.path.exists(pc):
            pe = pd.read_csv(pc, usecols=['identifier', 'name'])
            names = dict(zip(pe.identifier, pe.name))
    except Exception:
        pass
    if sty is not None and 'source' in sty:
        w = sty[sty.source.fillna('').str.startswith('wikipedia:')]
        names.update(dict(zip(w.player_id, w.source.str[10:].str.replace(r'\s*\(.*\)$', '', regex=True))))
    return names


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--mode', default='daily'); ap.add_argument('--state', required=True)
    ap.add_argument('--models', required=True); ap.add_argument('--out', required=True)
    ap.add_argument('--people', required=True); ap.add_argument('--names', default='')
    ap.add_argument('--force', action='store_true'); ap.add_argument('--days', type=int, default=4)
    ap.add_argument('--live', default='', help="live.json of the live-scores job (what the app shows; free fixture list)")
    ap.add_argument('--data-version', default='')
    a = ap.parse_args()
    os.makedirs(a.state, exist_ok=True); os.makedirs(a.out, exist_ok=True)
    ctxs = {}
    for k, p in GROUP_DIRS.items():
        if os.path.exists(f'{p}/ctx.parquet'):
            c = pd.read_parquet(f'{p}/ctx.parquet'); c['mdate'] = pd.to_datetime(c.mdate); ctxs[k] = c
    api = CricAPI(a.state)
    fx = Fixtures(a.state, api, Known(ctxs), days=a.days, live_json=a.live)
    fx.prune()
    last = {}
    try:
        last = json.load(open(os.path.join(a.state, 'last_run.json')))
    except Exception:
        pass
    disc_age = (now_utc() - parse_gmt(last['discovered'])).total_seconds() / 3600 if last.get('discovered') else 1e9
    if a.mode == 'daily' or disc_age > 20:
        fx.discover(); last['discovered'] = now_utc().strftime('%Y-%m-%dT%H:%M:%S')
        fx.fetch_squads(reserve=30 if a.mode == 'daily' else 12)
    else:
        fx.discover(spend=False)   # free: new fixtures / resolved TBC teams from live.json and the API cache
    if a.mode == 'refresh':
        fx.fetch_squads(reserve=12)   # squads announced since the morning
        fx.update_toss()
    fx.add_manual(os.path.join(os.path.dirname(os.path.abspath(__file__)), 'manual_fixtures.json'))
    fx.save(); api.save()
    ups = fx.upcoming()
    print('\n'.join(fx.log))
    print(f'[api] calls this run: {api.calls}; hits today {api.hits_today()} / budget {api.budget}')

    # ------------------------------------------------ change detection (refresh: skip heavy work if nothing new)
    sig_src = json.dumps([[f['id'], f.get('squad_src'), bool(f.get('xi')), f.get('toss'), f['start'], f['teams']] for f in ups], default=str) \
        + json.dumps(sorted(fx.skipped)) + a.data_version + SCHEMA_TAG
    sig = hashlib.sha1(sig_src.encode()).hexdigest()[:16]
    pred_f = os.path.join(a.out, 'predictions.json')
    if not a.force and last.get('sig') == sig and a.mode == 'refresh':
        print('no change since last run'); print('CHANGED=0')
        json.dump(last, open(os.path.join(a.state, 'last_run.json'), 'w'), indent=1)
        return

    # ------------------------------------------------ predict per data group (format group x gender)
    import features as F
    from live import Predictor, best_xi, infer_role
    import combos as CB
    sty = pd.read_parquet(os.environ.get('STYLES'))
    disp = {}
    if 'source' in sty:
        w = sty[sty.source.fillna('').str.startswith('wikipedia:')]
        disp = dict(zip(w.player_id, w.source.str[10:].str.replace(r'\s*\(.*\)$', '', regex=True)))
    pmap = load_map(a.state)
    known_ids = {r.api_id: r for r in pmap.itertuples() if isinstance(r.api_id, str)}
    stats, new_rows = {'players': 0, 'mapped': 0, 'by_method': {}}, []
    prev = {}
    try:
        prev = {m['id']: m for m in json.load(open(os.path.join(a.out, 'prev_predictions.json'))).get('matches', []) if m.get('fg')}
    except Exception:
        pass
    groups = {}
    for f in ups:
        groups.setdefault((f.get('src_fg', 'T20'), f.get('gender', 'male')), []).append(f)
    matches, skipped_now, gsig_all = [], {}, {}
    means = {}
    for (src, gender), fl in sorted(groups.items()):
        key = f'{src}_{gender}'
        gsig = hashlib.sha1((json.dumps([[f['id'], f.get('squad_src'), bool(f.get('xi')), f.get('toss'), f['start'], f['teams'], f.get('fg')]
                                         for f in fl], default=str) + a.data_version + SCHEMA_TAG).encode()).hexdigest()[:16]
        gsig_all[key] = gsig
        if a.mode == 'refresh' and not a.force and last.get('group_sig', {}).get(key) == gsig and all(f['id'] in prev for f in fl):
            matches += [prev[f['id']] for f in fl]
            print(f'[{key}] unchanged: reused {len(fl)} predictions'); continue
        if os.environ.get('ONLY_GROUPS') and key not in os.environ['ONLY_GROUPS'].split(','):
            matches += [prev[f['id']] for f in fl if f['id'] in prev]; continue   # testing aid
        mdir = models_for(a.models, src, gender)
        if mdir is None:
            for f in fl:
                skipped_now[f['id']] = dict(id=f['id'], name=f['name'], series=f['series'], start=f['start'], code='no_model',
                                            why=reason('no_model'), fg=f.get('fg'), women=gender == 'female')
            print(f'[{key}] no models - {len(fl)} fixtures skipped'); continue
        F.configure(src, gender, GROUP_DIRS[src])
        try:
            pred = Predictor(mdir)
        except Exception as e:
            print(f'[{key}] predictor failed: {type(e).__name__}: {e}'); continue
        print(f'[{key}] {len(fl)} fixtures, data until {pred.last_date.date()}, models {mdir}')
        nm = NameMapper(a.people, a.names, pred.fp[['player_id', 'team', 'mdate', 'gender']], sty, gender=gender)
        fixtures = []
        for f in fl:
            g = build_players(f, pred, nm, known_ids, stats, new_rows, disp)
            if g is None:
                miss = f.get('missing_teams') or [t for t in f['teams']]
                skipped_now[f['id']] = dict(id=f['id'], name=f['name'], series=f['series'], start=f['start'], code='no_data',
                                            why=reason('no_data', ' aur '.join(miss)), fg=f.get('fg'), women=gender == 'female')
                print('skip (no players):', f['name']); continue
            fixtures.append(g)
        res = pred.predict(fixtures) if fixtures else {}
        for f in fixtures:
            try:
                m = output_match(f, res.get(f['id']), pred, sty, CB, best_xi, infer_role, key, means)
            except Exception as e:
                print('output failed:', f['name'], type(e).__name__, e); m = None
            if m is not None:
                matches.append(m)
        del pred
    if new_rows:
        nr = pd.DataFrame(new_rows)
        pmap = pd.concat([pmap, nr]).drop_duplicates(['api_id', 'api_name', 'team'], keep='last')
        pmap.to_csv(os.path.join(a.state, 'player_map.csv'), index=False)
    matches.sort(key=lambda m: m['start'])
    have = {m['id'] for m in matches}
    skipped = [v for k, v in {**fx.skipped, **skipped_now}.items() if k not in have]
    skipped.sort(key=lambda v: str(v.get('start') or ''))
    out = dict(schema=SCHEMA, version=int(now_utc().strftime('%Y%m%d%H%M')), generated=now_utc().strftime('%Y-%m-%dT%H:%M:%SZ'),
               data_until=data_until(), mode=a.mode, api_key=bool(api.key),
               model=dict(name='LightGBM x5 seeds, lean v2.1 (per format group x gender; Dream11 points per format)', version='2.1', backtest=BACKTEST,
                          formats=FORMATS,
                          trained_until=json.load(open(os.path.join(a.models, 'meta.json'))).get('post_reg', {}).get('trained_until')
                          if os.path.exists(os.path.join(a.models, 'meta.json')) else None),
               matches=matches, skipped=skipped,
               coverage=dict(predicted=len(matches), skipped=len(skipped),
                             by_code={c: sum(1 for v in skipped if v['code'] == c) for c in sorted({v['code'] for v in skipped})}))
    json.dump(out, open(pred_f, 'w'), separators=(',', ':'), ensure_ascii=False)
    try:
        os.environ.setdefault('PEOPLE_CSV', a.people)
        update_archive(a.state, a.out, matches, sty)
    except Exception as e:
        import traceback; traceback.print_exc()
        print('archive update failed:', e)
    rate = round(stats['mapped'] / stats['players'], 3) if stats['players'] else None
    last.update(sig=sig, generated=out['generated'], matches=len(matches), name_match=dict(stats, rate=rate),
                api_hits_today=api.hits_today(), api_calls_run=api.calls, group_sig=gsig_all, skipped=len(skipped))
    hist = last.get('history', [])[-60:]
    hist.append(dict(t=out['generated'], mode=a.mode, matches=len(matches), skipped=len(skipped), hits=api.hits_today(), name_rate=rate))
    last['history'] = hist
    json.dump(last, open(os.path.join(a.state, 'last_run.json'), 'w'), indent=1, default=str)
    print(f"predictions: {len(matches)} matches, {len(skipped)} with a reason, {sum(len(m['players']) for m in matches)} players, "
          f"name match {stats['mapped']}/{stats['players']} ({rate}), size {os.path.getsize(pred_f)} B")
    print('CHANGED=1')


SCHEMA_TAG = 'v2.1'


def data_until():
    import features as F
    d = []
    for k, p in GROUP_DIRS.items():
        try:
            d.append(str(pd.read_parquet(f'{p}/ctx.parquet', columns=['mdate']).mdate.max())[:10])
        except Exception:
            pass
    return max(d) if d else None


def models_for(root, src, gender):
    import glob
    key = f'{src}_{gender}'
    cands = [root] if key == 'T20_male' else [os.path.join(root, key)] + ([os.path.join(root, 'MD_male')] if key == 'MD_female' else [])
    for c in cands:
        if glob.glob(os.path.join(c, '*_reg*.txt')):
            return c
    return None


def mean_pts(fp, cache, key):
    if key not in cache:
        x = fp[fp.mdate >= fp.mdate.max() - pd.Timedelta(days=3 * 365)]
        cache[key] = float(x.pts.mean()) if len(x) else 1.0
    return cache[key]


def build_players(f, pred, nm, known_ids, stats, new_rows, disp):
    """candidates per team: confirmed XI > announced squad > recent-XI pool (+ priors for new players)."""
    cs_names = nm.cs_name
    players, lineup = {}, None
    if f.get('xi') and f.get('squads'):
        lineup = 'confirmed'
        for t in f['teams']:
            sq = {p['name']: p for p in f['squads'].get(t, [])}
            players[t] = [sq.get(n, {'name': n}) for n in f['xi'][t]]
    elif f.get('xi'):
        lineup = 'confirmed'; players = {t: [{'name': n} for n in f['xi'][t]] for t in f['teams']}
    elif f.get('squads'):
        lineup = 'squad'; players = {t: list(f['squads'][t]) for t in f['teams']}
    else:
        lineup = 'recent'
    mdate = pd.Timestamp(f['start'][:10])
    if lineup != 'recent':
        for t in f['teams']:
            for p in players[t]:
                k = known_ids.get(p.get('api_id')) if p.get('api_id') else None
                if k is not None and isinstance(k.player_id, str) and k.team == t:
                    p['pid'], how = k.player_id, k.method
                else:
                    pid, how, sc = nm.match(p['name'], t)
                    p['pid'] = pid
                    new_rows.append(dict(api_id=p.get('api_id') or '', api_name=p['name'], team=t, player_id=pid or '',
                                         cs_name=cs_names.get(pid, '') if pid else '', method=how, score=sc,
                                         first_seen=now_utc().strftime('%Y-%m-%d')))
                stats['players'] += 1; stats['mapped'] += bool(p.get('pid'))
                stats['by_method'][how] = stats['by_method'].get(how, 0) + 1
    else:
        ev = pred.fp[(pred.fp.event == f['event']) & (pred.fp.mdate < mdate) & pred.fp.team.isin(f['teams'])] \
            if f.get('team_type') == 'club' else pred.fp.iloc[0:0]
        last_team = ev.sort_values('mdate').groupby('player_id').team.last().to_dict()
        for t in f['teams']:
            pool = pred.recent_pool(t, mdate)
            players[t] = [{'name': disp.get(pid) or cs_names.get(pid, pid), 'pid': pid, 'role': None} for pid in pool
                          if last_team.get(pid, t) == t]
    if any(len(players.get(t, [])) < 11 for t in f['teams']) and lineup != 'recent':
        for t in f['teams']:   # thin squad from the API: top up with recent XI regulars
            have = {p.get('pid') for p in players[t]}
            for pid in pred.recent_pool(t, mdate):
                if pid not in have and len(players[t]) < 15:
                    players[t].append({'name': disp.get(pid) or cs_names.get(pid, pid), 'pid': pid})
    if any(len(players.get(t, [])) == 0 for t in f['teams']):
        return None
    if lineup != 'recent' and all(not any(p.get('pid') for p in players[t]) for t in f['teams']):
        return None   # nobody in either squad has a record: nothing to rank on
    g = dict(f); g['players'] = players; g['lineup'] = lineup
    g['variant'] = 'post' if lineup == 'confirmed' else 'pre'
    g['xi_ordered'] = bool(lineup == 'confirmed' and xi_order_ok(pred.fp, players, mdate))
    return g


def output_match(f, d, pred, sty, CB, best_xi, infer_role, key, means):
    import features as F
    if d is None or not len(d):
        return None
    d = d.copy()
    scale = 1.0
    if f.get('proxy'):
        # ranked on the source format; points rescaled to the target format's average (men/women, last 3 years)
        tfp = os.path.join(GROUP_DIRS[f['fg']], 'fp.parquet')
        try:
            if ('t', f['fg'], f['gender']) not in means:
                x = pd.read_parquet(tfp, columns=['mdate', 'gender', 'pts']); x = x[x.gender == f['gender']]; x['mdate'] = pd.to_datetime(x.mdate)
                means[('t', f['fg'], f['gender'])] = mean_pts(x, {}, 0)
            scale = means[('t', f['fg'], f['gender'])] / mean_pts(pred.fp, means, key)
        except Exception as e:
            print('scale failed', e)
    d['role_api'] = d['meta_role']
    d['role'] = [r if isinstance(r, str) else infer_role(row) for r, (_, row) in zip(d.meta_role, d.iterrows())]
    xi = best_xi(d)
    cap = xi[:2]
    d = d.sort_values('exp_pts', ascending=False)
    bank = d.banker.rank(ascending=False, method='first') if d.banker.notna().any() else pd.Series(99, index=d.index)
    upr = d.q90.rank(ascending=False, method='first') if d.q90.notna().any() else pd.Series(99, index=d.index)
    ps = []
    for i, r in d.iterrows():
        pid = r['player_id'] if not str(r['player_id']).startswith('x_') else None
        o = dict(n=r['meta_name'], t=int(r['meta_ti']), r=r['role'], ri=not isinstance(r['role_api'], str), x=round(float(r['exp_pts']) * scale, 1),
                 p=int(round(100 * float(r['p50']))) if pd.notna(r['p50']) else 0, xi=i in xi,
                 c='C' if cap and i == cap[0] else ('VC' if len(cap) > 1 and i == cap[1] else None),
                 pid=pid, h=bool(pd.notna(r.get('career_raw'))), m=int(r.get('n_prev') or 0), d=r['meta_drivers'])
        if pd.notna(r.get('p30')):
            o.update(p3=int(round(100 * float(r['p30']))), lo=int(round(100 * float(r['p_lt15']))), u=round(float(r['q90']) * scale))
            if bank[i] <= 3:
                o['bk'] = int(bank[i])
            if upr[i] <= 3:
                o['up'] = int(upr[i])
        ps.append(o)
    teams = []
    try:
        dk = key if key != 'MD_female' else 'MD_male'
        T = CB.build(d.exp_pts.values, (d.bb_last3.fillna(0) >= 6).astype(int).values, list(d.role), d.meta_ti.astype(int).values,
                     n_teams=20, seed=int(hashlib.md5(f['id'].encode()).hexdigest()[:6], 16), variant=f['variant'], dist_key=dk)
        teams = [dict(p=t['p'], c=t['c'], v=t['vc'], l=t['label'][0], x=round(t['exp'] * scale, 1), h=round(t['p90'] * scale, 1),
                      f=round(t['p25'] * scale, 1)) for t in T]
    except Exception as e:
        print('combos failed:', f['name'], e)
    toss = f.get('toss')
    tc = None
    if F.PFMT != 'MD':
        try:
            tc = team_compare(pred.fp, f['teams'], pd.Timestamp(f['start'][:10]), sty)
        except Exception as e:
            print('team_compare failed:', e)
    cx = match_context(pred.fp, f, [x['pid'] for x in ps if x['pid']])
    for x in ps:
        if x['pid'] and x['pid'] in cx:
            x['cx'] = cx[x['pid']]
    acc = 'proxy' if f.get('proxy') else key
    return dict(
        id=f['id'], name=f['name'], series=f['series'], start=f['start'] + 'Z' if not f['start'].endswith('Z') else f['start'],
        venue=f.get('venue_raw'), venue_known=bool(f.get('venue_key')), venue_key=f.get('venue_key'), tier=f['tier'],
        fmt=f.get('target_fmt') or f['fmt'], fg=f.get('fg', 'T20'), gender=f.get('gender', 'male'), src_fg=f.get('src_fg', 'T20'),
        src_fmt=f['fmt'], proxy=bool(f.get('proxy')), acc=acc, scale=round(scale, 2),
        event=f.get('event'), team_type=f.get('team_type'),
        teams=[dict(name=t, api=at, short=f.get('team_short', {}).get(at) or short_name(t), img=f.get('team_img', {}).get(at))
               for t, at in zip(f['teams'], f['api_teams'])],
        lineup=f['lineup'], variant=f['variant'], toss=dict(winner=toss.get('winner'), choice=toss.get('choice')) if toss else None,
        started=bool(f.get('match_started')), xi_pts=round(float(d.loc[xi, 'exp_pts'].sum()) * scale, 1), players=ps, combos=teams, tc=tc,
        model_used=str(d.meta_model.iloc[0]), batting_order=bool(f.get('xi_ordered')))


if __name__ == '__main__':
    main()
