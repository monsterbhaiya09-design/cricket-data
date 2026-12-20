"""Combined challenger features (reports/combined_v1, config FIELD+ELO+PHASE+TIPS+TIER+C4 = production LEAN 62 + 32 extra).

Challenger only: nothing in the production predict path uses this module unless a loaded model asks for one of EXTRA
(live.Predictor computes them on demand). Every value uses only matches dated STRICTLY before the match date: inclusive
running/rolling states per key, last row per date, attached with merge_asof(allow_exact_matches=False) - same rule as
features.py. Ported from the research builders work/ideas_v1/ifeat.py (PHASE, TIPS), work/community_v1/cfeat.py (FIELD, ELO),
work/hypothesis_v2/build.py + tiers.py (TIER, pooled across formats) and work/combined_v1/cframe.py (C4).

  S = build(fg, gender)       # states from {GROUP_DIRS}/fp|dl|ctx.parquet (+ the other groups' fp for the pooled tiers) + STYLES
  df = attach(df, S)          # df rows need match_id, mdate, player_id, team, opp, venue_key, fmt, pos_last5 -> adds EXTRA
"""
import os, numpy as np, pandas as pd, duckdb

FIELD = ['field_10_shr', 'field_car']
ELO = ['elo_diff', 'elo_opp']
PHASE = ['bat_pp_sr_shr', 'bat_death_sr_shr', 'bowl_pp_w24', 'bowl_death_w24', 'bowl_death_econ_shr', 'opp_pp_conc', 'opp_death_conc',
         'opp_pp_wlost', 'opp_death_wlost', 'pp_bat_x', 'death_bat_x', 'pp_bowl_x', 'death_bowl_x']
TIPS = ['death_bowl_share10', 'pp_bowl_share10', 'ppdeath_bowl_share10', 'bat_pp_share10', 'entry_over_med10']
TIER = ['pool_abs_raw', 'pool_abs_shr', 'pool_q_shr', 'pool_abs_shr_bat', 'pool_abs_shr_bowl', 'pool_batavg_shr', 'pool_bowlavg_shr',
        'pool_batratio', 'pool_bowlratio']
C4 = ['underdog_lo']
EXTRA = FIELD + ELO + PHASE + TIPS + TIER + C4          # column order = work/combined_v1/crun.py feats('FIELD+ELO+PHASE+TIPS+TIER+C4')
CONFIG = 'FIELD+ELO+PHASE+TIPS+TIER+C4'
VERSION = 'combined_v1'

PH = {'T20': (6, 15), 'OD': (10, 40), 'MD': (10, 80)}       # powerplay end / death start (0-based over)
SPIN = ['off_spin', 'leg_spin', 'left_arm_orthodox', 'left_wrist_spin', 'spin_other']


def group_dirs():
    # PREDICT_DIR_T20: ci_predict.sh overrides PREDICT_DIR per group while training the OD / MD models
    return {'T20': os.environ.get('PREDICT_DIR_T20', os.environ.get('PREDICT_DIR', '/tmp/predict')), 'OD': os.environ.get('PREDICT_DIR_OD', '/tmp/predict_OD'),
            'MD': os.environ.get('PREDICT_DIR_MD', '/tmp/predict_MD')}


def _asof(left, st, by, cols):
    """left rows (any index) <- st state strictly before left.mdate, returns DataFrame[cols] aligned to left.index"""
    l = left[by + ['mdate']].copy(); l['_i'] = np.arange(len(l)); l = l.sort_values('mdate')
    m = pd.merge_asof(l, st[by + ['mdate'] + cols].sort_values('mdate'), on='mdate', by=by, allow_exact_matches=False, direction='backward')
    m = m.sort_values('_i'); m.index = left.index
    return m[cols]


# ------------------------------------------------------------------ PHASE + TIPS (ideas_v1/ifeat.py)
def _phase_states(fp, dl, sty, fg):
    pp, dth = PH[fg]
    con = duckdb.connect(config={'threads': 2})
    con.register('d0', dl); con.register('sty', sty[['player_id', 'bowl_type']].drop_duplicates('player_id'))
    pm = con.execute(f"""
     with d as (select l.* from d0 l),
     b as (select match_id, batter_id pid, sum(ball) filter (where over<{pp}) bpp_b, sum(runs) filter (where over<{pp}) bpp_r,
             sum(ball) filter (where over>={dth}) bdt_b, sum(runs) filter (where over>={dth}) bdt_r, min(over) entry_over from d group by all),
     w as (select match_id, bowler_id pid, sum(ball) filter (where over<{pp}) wpp_b, sum(runs) filter (where over<{pp}) wpp_r,
             sum(coalesce(bwk,0)) filter (where over<{pp}) wpp_w, sum(ball) filter (where over>={dth}) wdt_b,
             sum(runs) filter (where over>={dth}) wdt_r, sum(coalesce(bwk,0)) filter (where over>={dth}) wdt_w from d group by all)
     select coalesce(b.match_id, w.match_id) match_id, coalesce(b.pid, w.pid) player_id, b.* exclude (match_id, pid), w.* exclude (match_id, pid)
     from b full outer join w on b.match_id=w.match_id and b.pid=w.pid""").df()
    con.close()
    f = fp.merge(pm, on=['match_id', 'player_id'], how='left')
    num = [c for c in pm.columns if c not in ('match_id', 'player_id', 'entry_over')]
    f[num] = f[num].astype(float).fillna(0)
    f['entry_over'] = f.entry_over.astype(float)
    f = f.sort_values(['player_id', 'mdate', 'match_id']).reset_index(drop=True)
    g = f.groupby('player_id', sort=False)
    X = f[['player_id', 'mdate']].copy()
    r = lambda c, w: g[c].transform(lambda s: s.rolling(w, min_periods=1).sum())
    bb10 = r('balls_bowled', 10).replace(0, np.nan); bf10 = r('balls_faced', 10).replace(0, np.nan)
    X['pp_bowl_share10'] = r('wpp_b', 10) / bb10
    X['death_bowl_share10'] = r('wdt_b', 10) / bb10
    X['ppdeath_bowl_share10'] = X.pp_bowl_share10 + X.death_bowl_share10
    X['bat_pp_share10'] = r('bpp_b', 10) / bf10
    X['entry_over_med10'] = g.entry_over.transform(lambda s: s.rolling(10, min_periods=1).median())
    gl = f[f.mdate < '2020-01-01']
    rate = lambda n, d: gl[n].sum() / max(gl[d].sum(), 1)
    g_pp_rpb, g_dt_rpb = rate('bpp_r', 'bpp_b'), rate('bdt_r', 'bdt_b')
    g_wpp, g_wdt, g_dt_econ = rate('wpp_w', 'wpp_b'), rate('wdt_w', 'wdt_b'), rate('wdt_r', 'wdt_b')
    C = {c: g[c].cumsum() for c in ['bpp_b', 'bpp_r', 'bdt_b', 'bdt_r', 'wpp_b', 'wpp_w', 'wdt_b', 'wdt_w', 'wdt_r']}
    X['bat_pp_sr_shr'] = 100 * (C['bpp_r'] + 30 * g_pp_rpb) / (C['bpp_b'] + 30)
    X['bat_death_sr_shr'] = 100 * (C['bdt_r'] + 30 * g_dt_rpb) / (C['bdt_b'] + 30)
    X['bowl_pp_w24'] = 24 * (C['wpp_w'] + 60 * g_wpp) / (C['wpp_b'] + 60)
    X['bowl_death_w24'] = 24 * (C['wdt_w'] + 60 * g_wdt) / (C['wdt_b'] + 60)
    X['bowl_death_econ_shr'] = 6 * (C['wdt_r'] + 60 * g_dt_econ) / (C['wdt_b'] + 60)
    pcols = [c for c in X.columns if c not in ('player_id', 'mdate')]
    st = X.groupby(['player_id', 'mdate'], sort=False).tail(1).sort_values('mdate')
    # opposition phase weakness, team last 10 (bowling side: conceded; batting side: wickets lost)
    tm = f.groupby(['match_id', 'mdate', 'team'], as_index=False)[['wpp_b', 'wpp_r', 'wdt_b', 'wdt_r', 'wpp_w', 'wdt_w']].sum()
    tm = tm.sort_values(['team', 'mdate', 'match_id'])
    q = tm[['match_id', 'mdate', 'team']].copy()
    q['pp_conc'] = tm.wpp_r / tm.wpp_b.replace(0, np.nan); q['death_conc'] = tm.wdt_r / tm.wdt_b.replace(0, np.nan)
    oth = tm.rename(columns={'team': 'opp_t'})[['match_id', 'opp_t', 'wpp_w', 'wpp_b', 'wdt_w', 'wdt_b']]
    mt = f[['match_id', 'team', 'opp']].drop_duplicates(['match_id', 'team'])
    q = q.merge(mt, on=['match_id', 'team'], how='left').merge(oth, left_on=['match_id', 'opp'], right_on=['match_id', 'opp_t'], how='left')
    q['pp_wlost'] = q.wpp_w / q.wpp_b.replace(0, np.nan); q['death_wlost'] = q.wdt_w / q.wdt_b.replace(0, np.nan)
    q = q.sort_values(['team', 'mdate', 'match_id'])
    for c in ['pp_conc', 'death_conc', 'pp_wlost', 'death_wlost']:
        q[c + '10'] = q.groupby('team')[c].transform(lambda s: s.rolling(10, min_periods=1).mean())
    tq = q.drop(columns=['opp', 'opp_t']).groupby(['team', 'mdate']).tail(1).rename(columns={'team': 'opp', 'pp_conc10': 'opp_pp_conc', 'death_conc10': 'opp_death_conc',
                                                             'pp_wlost10': 'opp_pp_wlost', 'death_wlost10': 'opp_death_wlost'})
    OC = ['opp_pp_conc', 'opp_death_conc', 'opp_pp_wlost', 'opp_death_wlost']
    return dict(phase=st[['player_id', 'mdate'] + pcols], pcols=pcols, opp=tq[['opp', 'mdate'] + OC], ocols=OC)


# ------------------------------------------------------------------ FIELD (community_v1/cfeat.py T33)
def _roll_state(df, by, cols, w=None):
    df = df.sort_values(by + ['mdate', 'match_id']).reset_index(drop=True)
    g = df.groupby(by, sort=False)
    out = df[by + ['mdate']].copy()
    for c in cols:
        out[c] = g[c].cumsum() if w is None else g[c].transform(lambda s: s.rolling(w, min_periods=1).sum())
    out['n'] = g.cumcount() + 1 if w is None else g.cumcount().clip(upper=w - 1) + 1
    return out.groupby(by + ['mdate'], sort=False).last().reset_index()


def _field_states(fp):
    pm = fp.copy()
    pm['field'] = (pm.catches + pm.stumpings + pm.ro_direct + pm.ro_indirect).astype(float)
    lg = pm[pm.mdate < '2016-01-01'] if (pm.mdate < '2016-01-01').sum() > 20000 else pm[pm.mdate < '2020-01-01']
    return dict(car=_roll_state(pm, ['player_id'], ['field']), l10=_roll_state(pm, ['player_id'], ['field'], 10), L_fd=float(lg.field.mean()))


# ------------------------------------------------------------------ ELO (community_v1/cfeat.py T11; K=24, start 1500, ties 0.5, NR skipped)
def _elo_states(ctx):
    c = ctx.sort_values(['mdate', 'match_id']); R = {}; rows = []
    for d, day in c.groupby('mdate', sort=True):
        seen = set()
        for r in day.itertuples():
            for t in (r.team1_c, r.team2_c):
                if isinstance(t, str):
                    seen.add(t)
            if r.result == 'no result' or not isinstance(r.team1_c, str):
                continue
            r1, r2 = R.get(r.team1_c, 1500.0), R.get(r.team2_c, 1500.0); e1 = 1 / (1 + 10 ** ((r2 - r1) / 400))
            s1 = 0.5 if r.result == 'tie' or pd.isna(r.winner_c) else float(r.winner_c == r.team1_c)
            R[r.team1_c] = r1 + 24 * (s1 - e1); R[r.team2_c] = r2 - 24 * (s1 - e1)
        rows += [(t, d, R.get(t, 1500.0)) for t in seen]
    return pd.DataFrame(rows, columns=['team', 'mdate', 'elo'])
# the research loop took every match's pre-ratings before applying that day's results = the state after day d-1 used here.
# Teams with no earlier rated match start at 1500 (research: NaN only for matches missing from ctx).


# ------------------------------------------------------------------ TIER (hypothesis_v2/build.py + tiers.py, 'pool' scheme)
POOL = {'T20I': ['T20I', 'T20'], 'T20': ['T20I', 'T20'], 'ODI': ['ODI', 'LISTA', 'T20I', 'T20'], 'LISTA': ['ODI', 'LISTA', 'T20I', 'T20'],
        'TEST': ['TEST', 'FC', 'ODI', 'LISTA'], 'FC': ['TEST', 'FC', 'ODI', 'LISTA']}
FMTS = ['T20I', 'T20', 'ODI', 'LISTA', 'TEST', 'FC']
SS = ['inns', 'dis', 'r', 'balls', 'conc', 'wk', 'm']
BT = {'T20': 12, 'OD': 24, 'MD': 36}; MINB = {'T20': 60, 'OD': 120, 'MD': 180}
GBAT = {'T20': 22.0, 'OD': 30.0, 'MD': 30.0}; GBOWL = {'T20': 28.0, 'OD': 35.0, 'MD': 35.0}
BOWL_CUT = {'T20': (18, 25, 32), 'OD': (25, 32, 40), 'MD': (25, 32, 40)}
KT = 3.0


def _tier_states(dirs):
    cols = ['match_id', 'mdate', 'fmt', 'gender', 'venue_key', 'player_id', 'order_listed', 'runs', 'batted', 'dismissed',
            'balls_bowled', 'runs_conceded', 'wkts']
    parts = []
    for g, d in dirs.items():
        p = f'{d}/fp.parquet'
        if os.path.exists(p):
            parts.append(pd.read_parquet(p, columns=cols).assign(fg=g))
    a = pd.concat(parts, ignore_index=True)
    a['match_id'] = a.match_id.astype(str); a['mdate'] = pd.to_datetime(a.mdate).astype('datetime64[ns]')
    a = a.drop_duplicates(['match_id', 'player_id']).sort_values(['mdate', 'match_id']).reset_index(drop=True)
    a['inns'] = a.batted.astype(float); a['dis'] = a.dismissed.astype(float); a['r'] = a.runs.astype(float)
    a['balls'] = a.balls_bowled.astype(float); a['conc'] = a.runs_conceded.fillna(0).astype(float); a['wk'] = a.wkts.astype(float); a['m'] = 1.0

    def state(keys):
        d = a.groupby(keys + ['mdate'], sort=False)[SS].sum().reset_index().sort_values('mdate')
        d[SS] = d.groupby(keys, sort=False)[SS].cumsum()
        return d
    V, C = state(['player_id', 'venue_key', 'fmt']), state(['player_id', 'fmt'])
    V = {f: V[V.fmt == f].drop(columns='fmt') for f in FMTS}; C = {f: C[C.fmt == f].drop(columns='fmt') for f in FMTS}
    # role inputs per (player, format group): balls/match, share of matches bowled, last-3 batting slot
    a['pos'] = np.where(a.batted, a.order_listed, np.maximum(a.order_listed, 8)).astype(float)
    a['bowled'] = (a.balls > 0).astype(float)
    a = a.sort_values(['player_id', 'fg', 'mdate', 'match_id']).reset_index(drop=True)
    g = a.groupby(['player_id', 'fg'], sort=False)
    R = a[['player_id', 'fg', 'mdate']].copy()
    R['_n'] = g.cumcount() + 1; R['_b'] = g.balls.cumsum(); R['_w'] = g.bowled.cumsum()
    R['pos3'] = g.pos.transform(lambda s: s.rolling(3, min_periods=1).mean())
    R = R.groupby(['player_id', 'fg', 'mdate'], sort=False).tail(1)
    R['bpm'] = R._b / R._n; R['bowl_frac'] = R._w / R._n
    return dict(V=V, C=C, role=R[['player_id', 'fg', 'mdate', 'bpm', 'bowl_frac', 'pos3']])


def _tier_raw(df, T, fg):
    """pooled venue / career sums + role for df rows (strictly before mdate)."""
    out = pd.DataFrame(index=df.index)
    acc = {k: pd.DataFrame(0.0, index=df.index, columns=SS) for k in ('v', 'c')}
    for f in FMTS:
        use = df.fmt.map(lambda x: f in POOL.get(x, [])).astype(float).values
        if not use.any():
            continue
        acc['v'] += _asof(df, T['V'][f], ['player_id', 'venue_key'], SS).fillna(0).mul(use, axis=0)
        acc['c'] += _asof(df, T['C'][f], ['player_id'], SS).fillna(0).mul(use, axis=0)
    ren = {'r': 'runs', 'wk': 'wkts'}
    for k in ('v', 'c'):
        for s in SS:
            out[f'pool_{k}_{ren.get(s, s)}'] = acc[k][s].values
    rl = _asof(df.assign(fg=fg), T['role'], ['player_id', 'fg'], ['bpm', 'bowl_frac', 'pos3'])
    for c in rl.columns:
        out[c] = rl[c].values
    bt = BT[fg]
    bowls = (out.bpm >= bt) & (out.bowl_frac >= 0.5)
    slot = out.pos3 + 1
    out['role'] = np.where(out.bpm < bt / 2, 'batter', np.where(bowls & (slot >= 7), 'bowler', np.where(bowls, 'allrounder', 'other')))
    vi, vd, vr = out.pool_v_inns, out.pool_v_dis, out.pool_v_runs
    vb, vc, vw = out.pool_v_balls, out.pool_v_conc, out.pool_v_wkts
    cd, cr, cc, cw = out.pool_c_dis, out.pool_c_runs, out.pool_c_conc, out.pool_c_wkts
    cbat = np.where(cd >= 5, cr / cd.clip(lower=1), GBAT[fg]); cbowl = np.where(cw >= 5, cc / cw.clip(lower=1), GBOWL[fg])
    out['bat_raw'] = np.where(vi >= 3, vr / vd.clip(lower=1), np.nan)
    out['bat_shr'] = np.where(vi >= 1, (vr + KT * cbat) / (vd + KT), np.nan)
    out['bowl_raw'] = np.where(vb >= MINB[fg], vc / vw.clip(lower=0.5), np.nan)
    out['bowl_shr'] = np.where(vb >= 12, (vc + KT * cbowl) / (vw + KT), np.nan)
    out['own_bat'] = cbat; out['own_bowl'] = cbowl
    return out


def _abs_bat(a):
    return pd.Series(np.select([a >= 40, a >= 30, a >= 20, a < 20], [3, 2, 1, 0], np.nan), index=a.index).where(a.notna())


def _abs_bowl(a, fg):
    c1, c2, c3 = BOWL_CUT[fg]
    return pd.Series(np.select([a < c1, a < c2, a <= c3, a > c3], [3, 2, 1, 0], np.nan), index=a.index).where(a.notna())


def _qcuts(ref):
    ref = ref.dropna()
    return None if len(ref) < 50 else ref.quantile([0.2, 0.5, 0.8]).values


def _q_tier(a, q, higher_better):
    if q is None:
        return pd.Series(np.nan, index=a.index)
    if higher_better:
        t = np.select([a >= q[2], a >= q[1], a >= q[0]], [3, 2, 1], 0)
    else:
        t = np.select([a <= q[0], a <= q[1], a <= q[2]], [3, 2, 1], 0)
    return pd.Series(t, index=a.index).where(a.notna()).astype(float)


def _tier_cols(o):
    """o = _tier_raw output with q cut points in o.attrs -> the 9 TIER columns."""
    out = pd.DataFrame(index=o.index)
    role = o.role
    def comb(b, w):
        best = pd.concat([b, w], axis=1).max(axis=1)
        return np.where(role == 'batter', b, np.where(role == 'bowler', w, best))
    ab_r, aw_r = _abs_bat(o.bat_raw), _abs_bowl(o.bowl_raw, o.attrs['fg'])
    ab_s, aw_s = _abs_bat(o.bat_shr), _abs_bowl(o.bowl_shr, o.attrs['fg'])
    qb, qw = _q_tier(o.bat_shr, o.attrs['qbat'], True), _q_tier(o.bowl_shr, o.attrs['qbowl'], False)
    out['pool_abs_raw'] = comb(ab_r, aw_r)
    out['pool_abs_shr'] = comb(ab_s, aw_s)
    out['pool_q_shr'] = comb(qb, qw)
    out['pool_abs_shr_bat'] = ab_s; out['pool_abs_shr_bowl'] = aw_s
    out['pool_batavg_shr'] = o.bat_shr; out['pool_bowlavg_shr'] = o.bowl_shr
    out['pool_batratio'] = o.bat_shr / o.own_bat; out['pool_bowlratio'] = o.own_bowl / o.bowl_shr
    return out


# ------------------------------------------------------------------ public
def build(fg, gender, dirs=None, styles=None):
    dirs = dirs or group_dirs()
    d = dirs[fg]
    styles = styles or os.environ.get('STYLES', 'data/static/player_styles.parquet')
    fp = pd.read_parquet(f'{d}/fp.parquet'); fp = fp[fp.gender == gender].copy()
    dl = pd.read_parquet(f'{d}/dl.parquet'); dl = dl[dl.gender == gender].copy()
    ctx = pd.read_parquet(f'{d}/ctx.parquet'); ctx = ctx[ctx.gender == gender].copy()
    sty = pd.read_parquet(styles)
    for x in (fp, dl, ctx):
        x['match_id'] = x.match_id.astype(str); x['mdate'] = pd.to_datetime(x.mdate).astype('datetime64[ns]')
    fp = fp.drop_duplicates(['match_id', 'player_id'])
    for c in ['runs', 'balls_faced', 'balls_bowled', 'runs_conceded', 'wkts', 'pts']:
        fp[c] = fp[c].astype(float).fillna(0)
    S = dict(fg=fg, gender=gender)
    S.update(_phase_states(fp, dl, sty, fg))
    S['field'] = _field_states(fp)
    S['elo'] = _elo_states(ctx)
    S['tier'] = _tier_states(dirs)
    # quantile cut points (pool_q_shr): this group's own rows before 2025-01-01, as in the research (no look-ahead into 2025+)
    ref = fp[fp.mdate < '2025-01-01'][['match_id', 'mdate', 'player_id', 'venue_key', 'fmt']].reset_index(drop=True)
    o = _tier_raw(ref, S['tier'], fg)
    S['qbat'] = _qcuts(o.bat_shr[o.role != 'bowler']); S['qbowl'] = _qcuts(o.bowl_shr[o.role != 'batter'])
    return S


def attach(df, S):
    """returns df (same index/rows) + EXTRA columns."""
    out = df.copy()
    k = out[['match_id', 'mdate', 'player_id', 'team', 'opp', 'venue_key', 'fmt']].copy()
    k['match_id'] = k.match_id.astype(str); k['mdate'] = pd.to_datetime(k.mdate).astype('datetime64[ns]')
    ph = _asof(k, S['phase'], ['player_id'], S['pcols'])
    oc = _asof(k, S['opp'], ['opp'], S['ocols'])
    for c in S['pcols']:
        out[c] = ph[c].values
    for c in S['ocols']:
        out[c] = oc[c].values
    out['pp_bat_x'] = out.bat_pp_share10 * out.bat_pp_sr_shr * out.opp_pp_conc
    out['death_bat_x'] = (1 - out.bat_pp_share10) * out.bat_death_sr_shr * out.opp_death_conc
    out['pp_bowl_x'] = out.pp_bowl_share10 * out.bowl_pp_w24 * out.opp_pp_wlost
    out['death_bowl_x'] = out.death_bowl_share10 * out.bowl_death_w24 * out.opp_death_wlost
    fs = S['field']
    car = _asof(k, fs['car'], ['player_id'], ['field', 'n']); l10 = _asof(k, fs['l10'], ['player_id'], ['field', 'n'])
    out['field_10_shr'] = ((l10.field + 15 * fs['L_fd']) / (l10.n + 15)).values
    out['field_car'] = (car.field / car.n).values
    e = S['elo']
    et = _asof(k, e, ['team'], ['elo']).elo.fillna(1500.0)
    eo = _asof(k.rename(columns={'team': '_t', 'opp': 'team'}), e, ['team'], ['elo']).elo.fillna(1500.0)
    out['elo_opp'] = eo.values
    out['elo_diff'] = (et - eo).values
    elo_p = 1 / (1 + 10 ** (-out.elo_diff / 400))
    pos = out.pos_last5 if 'pos_last5' in out else pd.Series(np.nan, index=out.index)
    out['underdog_lo'] = np.where(elo_p.isna() | pos.isna(), np.nan, ((elo_p <= 0.40) & (pos >= 6)).astype(float))
    o = _tier_raw(k, S['tier'], S['fg'])
    o.attrs.update(fg=S['fg'], qbat=S['qbat'], qbowl=S['qbowl'])
    t = _tier_cols(o)
    for c in TIER:
        out[c] = t[c].values
    for c in EXTRA:
        out[c] = pd.to_numeric(out[c], errors='coerce').astype(float)
    return out


def feats():
    from common import LEAN
    return list(LEAN) + [c for c in EXTRA if c not in LEAN]
