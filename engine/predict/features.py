"""Point-in-time (no leakage) features for T20 fantasy prediction.

Every feature for a match on date D is computed only from matches with date < D (strict; same-day
matches are never used). Implementation: build *inclusive* running state tables (after each match)
and attach them with merge_asof(allow_exact_matches=False) on date.

Two candidate sets:
  post : the announced XI/XII of both teams (lineup known at toss). Adds toss/bat-first + lineup-relative
         features and matchups vs the ACTUAL opposition XI.
  pre  : "squad" proxy = everyone who played for the team in its previous 5 matches (no real squads in
         Cricsheet). Non-playing candidates get 0 points. Matchups vs the opposition's pool weighted by
         selection probability. No toss info.
Outputs: {OUT}/feat_post.parquet, {OUT}/feat_pre.parquet
"""
import os, warnings, numpy as np, pandas as pd, duckdb
warnings.filterwarnings("ignore")

OUT = os.environ.get('PREDICT_DIR', '/tmp/predict')
FOUT = os.environ.get('FEAT_OUT', OUT)   # feature tables (per gender when several are built from one PREDICT_DIR)
STY = os.environ.get('STYLES', 'data/static/player_styles.parquet')
DUCK_TMP = os.environ.get('DUCK_TMP', '/tmp/duck')
MEM = os.environ.get('DUCK_MEM', '2500MB')
GENDER = os.environ.get('GENDER', 'male')
PFMT = os.environ.get('PFMT', 'T20')   # format group: T20 | OD (ODI + List-A) | MD (Test + first-class)
# per format group: runs/ball and bowler-dismissals/ball priors, powerplay end / death start (0-based over), full bowling quota
# (balls), venue 1st-innings par prior, prior mean points, prior balls per wicket
FG_ALL = {'T20': dict(rpb=1.25, opb=0.055, pp=6, death=15, quota=24, par=160, pts=30.0, bpw=20, role_bb=12, econ=1.3, label='T20'),
      'OD': dict(rpb=0.90, opb=0.036, pp=10, death=40, quota=60, par=260, pts=50.0, bpw=36, role_bb=24, econ=0.90, label='one-day'),
      'MD': dict(rpb=0.55, opb=0.020, pp=10, death=80, quota=120, par=330, pts=90.0, bpw=60, role_bb=36, econ=0.55, label='multi-day')}
FG = FG_ALL[PFMT]
G_RPB, G_OPB = FG['rpb'], FG['opb']   # global runs/ball and bowler-dismissals/ball priors


def configure(pfmt, gender, out=None):
    """switch the module to another format group / gender in one process (predict_job runs several groups)"""
    global PFMT, FG, G_RPB, G_OPB, GENDER, OUT, FOUT
    PFMT, GENDER = pfmt, gender
    FG = FG_ALL[pfmt]; G_RPB, G_OPB = FG['rpb'], FG['opb']
    if out:
        OUT = FOUT = out
MIN_DATE = pd.Timestamp('2014-01-01')  # candidate rows kept from here (history uses everything)
K_R, K_O = 30, 60            # shrinkage strengths (balls), same as engine/matchups.py

FULL = {'India', 'Australia', 'England', 'South Africa', 'New Zealand', 'Pakistan', 'Sri Lanka',
        'West Indies', 'Bangladesh', 'Afghanistan', 'Zimbabwe', 'Ireland'}
MAJOR = {'Indian Premier League': 'IPL', 'Big Bash League': 'major', 'Pakistan Super League': 'major',
         'Caribbean Premier League': 'major', 'SA20': 'major', 'International League T20': 'major',
         'Major League Cricket': 'major', 'Bangladesh Premier League': 'major', 'Lanka Premier League': 'major',
         'Vitality Blast': 'major', 'Vitality Blast Men': 'major', 'NatWest T20 Blast': 'major',
         'Super Smash': 'major', 'Syed Mushtaq Ali Trophy': 'domestic_ind'}


def tier(ev, tt, t1, t2):
    if tt == 'international':
        return 'T20I_full' if (t1 in FULL and t2 in FULL) else 'T20I_assoc'
    if ev in MAJOR:
        return MAJOR[ev]
    if isinstance(ev, str) and ('Blast' in ev or 'T20 Cup' in ev):
        return 'major'
    return 'other_league'


def asof(left, right, by, cols, prefix=''):
    """attach right's state (strictly before left.mdate) for keys `by`."""
    r = right[by + ['mdate'] + cols].sort_values('mdate')
    if prefix:
        r = r.rename(columns={c: prefix + c for c in cols})
    l = left.reset_index().sort_values('mdate')
    m = pd.merge_asof(l, r, on='mdate', by=by, allow_exact_matches=False, direction='backward')
    return m.set_index('index').sort_index()


def cum_state(df, keys, vals, prefix):
    """inclusive running count/sums per key group, df sorted by mdate."""
    df = df.sort_values(['mdate', 'match_id'])
    g = df.groupby(keys, sort=False)
    st = df[keys + ['mdate']].copy()
    st[prefix + 'n'] = g.cumcount() + 1
    for v in vals:
        st[prefix + v + '_sum'] = g[v].cumsum()
    # collapse same-day duplicates: keep last row per key+date
    st = st.groupby(keys + ['mdate'], sort=False).tail(1)
    return st


import resource, time
T0=time.time()
def log(*a):
    print(f"[{time.time()-T0:6.1f}s rss={resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/1e6:.2f}GB]", *a, flush=True)


def load_inputs(con):
    fp = con.execute(f"select * from '{OUT}/fp.parquet' where gender='{GENDER}'").df()
    ctx = con.execute(f"select * from '{OUT}/ctx.parquet' where gender='{GENDER}'").df()
    sty = pd.read_parquet(STY)
    sty['bowl_group'] = np.where(sty.bowl_type.eq('pace'), 'pace_' + sty.bowl_arm.fillna('right'), sty.bowl_type.fillna('unknown'))
    sty['spin'] = sty.bowl_type.isin(['off_spin', 'leg_spin', 'left_arm_orthodox', 'left_wrist_spin', 'spin_other'])
    for d in (fp, ctx):
        d['mdate'] = pd.to_datetime(d['mdate'])
    for c in ['runs', 'pts_bat']:
        fp[c] = fp[c].astype(float)
    fp = fp.sort_values(['mdate', 'match_id', 'team', 'order_listed']).reset_index(drop=True)
    return fp, ctx, sty


def build_states(con, fp, ctx, sty):
    """running (inclusive) state tables from history; attach with asof() strictly before a date."""
    log('# ---------------- phase usage')
    # ---------------- phase usage per player-match (for role features) ----------------
    ph = con.execute(f"""select match_id, pid player_id, sum(bat_pp) bat_pp, sum(bat_death) bat_death, sum(bowl_pp) bowl_pp, sum(bowl_death) bowl_death from (
        select match_id, batter_id pid, sum(ball) filter (where over<{FG['pp']}) bat_pp, sum(ball) filter (where over>={FG['death']}) bat_death, 0 bowl_pp, 0 bowl_death from '{OUT}/dl.parquet' where gender='{GENDER}' group by all
        union all
        select match_id, bowler_id, 0, 0, count(*) filter (where over<{FG['pp']}), count(*) filter (where over>={FG['death']}) from '{OUT}/dl.parquet' where gender='{GENDER}' group by all) group by all""").df()
    fp = fp.merge(ph, on=['match_id', 'player_id'], how='left')
    for c in ['bat_pp', 'bat_death', 'bowl_pp', 'bowl_death']:
        fp[c] = fp[c].fillna(0).astype(float)
    fp['bowled'] = (fp.balls_bowled > 0).astype(float)
    fp['wk_act'] = (fp.stumpings > 0).astype(float)
    fp['perf50'] = (fp.pts >= 50).astype(float)
    fp['bat_pos'] = fp.order_listed.astype(float)
    fp['dismissed_f'] = fp.dismissed.astype(float)
    fp['bowl_wkts'] = fp.wkts.astype(float)
    # 12-man lists (impact player): Cricsheet lists the odd player first -> adjusted position (sub = 9)
    nlist = fp.groupby(['match_id', 'team']).player_id.transform('size')
    fp['team12'] = (nlist == 12).astype(float)
    fp['imp'] = ((nlist == 12) & (fp.order_listed == 0)).astype(float)
    fp['pos_adj'] = np.where(nlist == 12, np.where(fp.order_listed == 0, 9, fp.order_listed - 1), fp.order_listed).astype(float)
    fp['bat_pos_eff'] = np.where(fp.batted == 1, fp.pos_adj, np.maximum(fp.pos_adj, 8)).astype(float)
    fp['four'] = (fp.balls_bowled >= FG['quota']).astype(float)

    log('# ---------------- player running state')
    # ---------------- player running state ----------------
    vals = ['pts', 'pts_bat', 'pts_bowl', 'pts_field', 'runs', 'balls_faced', 'dismissed_f', 'bowl_wkts', 'balls_bowled',
            'runs_conceded', 'bowled', 'bat_pp', 'bat_death', 'bowl_pp', 'bowl_death', 'wk_act', 'perf50', 'catches']
    fps = fp.sort_values(['mdate', 'match_id']).copy()
    st = cum_state(fps, ['player_id'], vals, 'c_')
    g = fps.groupby('player_id', sort=False)
    st2 = fps[['player_id', 'mdate']].copy()
    for k in (3, 5, 10):
        st2[f'form{k}'] = g['pts'].transform(lambda s: s.rolling(k, min_periods=1).mean())
    st2['form_ewm'] = g['pts'].transform(lambda s: s.ewm(halflife=5, min_periods=1).mean())
    st2['runs_form10'] = g['runs'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    st2['wkts_form10'] = g['bowl_wkts'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    st2['pos_last5'] = g['bat_pos'].transform(lambda s: s.rolling(5, min_periods=1).mean())
    st2['bowled_last5'] = g['bowled'].transform(lambda s: s.rolling(5, min_periods=1).mean())
    st2['balls_bowled_last5'] = g['balls_bowled'].transform(lambda s: s.rolling(5, min_periods=1).mean())
    st2['pts_sd10'] = g['pts'].transform(lambda s: s.rolling(10, min_periods=3).std())
    st2['last_date'] = fps['mdate']
    # v2 role features (inclusive rolling here; asof() attaches them strictly before the match date)
    st2['bb_last1'] = fps['balls_bowled'].astype(float)
    st2['bb_last3'] = g['balls_bowled'].transform(lambda s: s.rolling(3, min_periods=1).mean())
    st2['pos_last1'] = fps['bat_pos_eff']
    st2['pos_last3'] = g['bat_pos_eff'].transform(lambda s: s.rolling(3, min_periods=1).mean())
    st2['bowled4_rate5'] = g['four'].transform(lambda s: s.rolling(5, min_periods=1).mean())
    st2['keeper_recent'] = (g['stumpings'].transform(lambda s: s.rolling(10, min_periods=1).sum()) > 0).astype(float)
    st2['imp_rate10'] = g['imp'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    st2 = st2.groupby(['player_id', 'mdate'], sort=False).tail(1)
    log('# rolling 365-day')
    # rolling 365-day mean (time based)
    r365 = (fps.set_index('mdate').groupby('player_id')['pts'].rolling('365D').agg(['mean', 'count'])
            .reset_index().rename(columns={'mean': 'form365', 'count': 'n365'}))
    r365 = r365.groupby(['player_id', 'mdate']).tail(1)
    st_fmt = cum_state(fps, ['player_id', 'fmt'], ['pts'], 'fmt_')
    st_ev = cum_state(fps, ['player_id', 'event'], ['pts'], 'ev_')
    st_ven = cum_state(fps, ['player_id', 'venue_key'], ['pts', 'runs', 'bowl_wkts'], 'ven_')
    st_opp = cum_state(fps, ['player_id', 'opp'], ['pts', 'runs', 'bowl_wkts'], 'opp_')

    log('# ---------------- team / venue')
    # ---------------- team / venue running state (match level) ----------------
    ctx['tier'] = [tier(e, t, a, b) for e, t, a, b in zip(ctx.event, ctx.team_type, ctx.team1_c, ctx.team2_c)]
    ctx['bat_first'] = np.where(ctx.bat_first_raw == ctx.team1, ctx.team1_c, np.where(ctx.bat_first_raw == ctx.team2, ctx.team2_c, None))
    tm_rows = []
    for a, b in (('team1_c', 'team2_c'), ('team2_c', 'team1_c')):
        t = ctx[['match_id', 'mdate', 'venue_key', a, b, 'bat_first', 'inn1_total', 'inn2_total', 'winner_c']].rename(columns={a: 'team', b: 'opp'})
        bf = t.bat_first == t.team
        t['scored'] = np.where(bf, t.inn1_total, t.inn2_total)
        t['conceded'] = np.where(bf, t.inn2_total, t.inn1_total)
        t['won'] = (t.winner_c == t.team).astype(float)
        tm_rows.append(t)
    tmr = pd.concat(tm_rows).sort_values(['mdate', 'match_id'])
    gt = tmr.groupby('team', sort=False)
    tst = tmr[['team', 'mdate']].copy()
    tst['team_scored10'] = gt['scored'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    tst['team_conceded10'] = gt['conceded'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    tst['team_win10'] = gt['won'].transform(lambda s: s.rolling(10, min_periods=1).mean())
    tst = tst.groupby(['team', 'mdate']).tail(1)
    t12 = fp.groupby(['match_id', 'team', 'mdate']).team12.max().reset_index().sort_values(['mdate', 'match_id'])
    t12 = t12.groupby(['team', 'mdate']).tail(1).rename(columns={'team12': 'team12_last'})[['team', 'mdate', 'team12_last']]
    tv = cum_state(tmr.assign(one=1.0), ['team', 'venue_key'], ['one'], 'tv_')[['team', 'venue_key', 'mdate', 'tv_n']]
    tn = cum_state(tmr.assign(one=1.0), ['team'], ['one'], 'tn_')[['team', 'mdate', 'tn_n']]
    # venue: first-innings par, chase win rate, pace vs spin wickets share
    vw = con.execute(f"select match_id, bowler_id, sum(bwk) w from '{OUT}/dl.parquet' where gender='{GENDER}' and bwk=1 group by all").df()
    vw = vw.merge(sty[['player_id', 'spin', 'bowl_type']], left_on='bowler_id', right_on='player_id', how='left')
    vw['spin_w'] = np.where(vw.spin.eq(True), vw.w, 0)
    vw['pace_w'] = np.where(vw.bowl_type.eq('pace'), vw.w, 0)
    vw = vw.groupby('match_id')[['spin_w', 'pace_w']].sum().reset_index()
    vc = ctx[['match_id', 'mdate', 'venue_key', 'inn1_total', 'bat_first', 'winner_c']].merge(vw, on='match_id', how='left').fillna({'spin_w': 0, 'pace_w': 0})
    vc['chase_won'] = ((vc.winner_c.notna()) & (vc.winner_c != vc.bat_first)).astype(float)
    vc['inn1'] = vc.inn1_total.astype(float)
    vst = cum_state(vc, ['venue_key'], ['inn1', 'spin_w', 'pace_w', 'chase_won'], 'v_')
    vst['venue_par'] = (vst.v_inn1_sum + 10 * FG['par']) / (vst.v_n + 10)
    vst['venue_spin_share'] = (vst.v_spin_w_sum + 20 * 0.35) / (vst.v_spin_w_sum + vst.v_pace_w_sum + 20)
    vst['venue_chase_win'] = (vst.v_chase_won_sum + 5 * 0.5) / (vst.v_n + 5)
    vst = vst[['venue_key', 'mdate', 'v_n', 'venue_par', 'venue_spin_share', 'venue_chase_win']]
    ctx2 = ctx.set_index('match_id')
    return dict(fp=fp, ctx=ctx, ctx2=ctx2, sty=sty, st=st, st2=st2, r365=r365, st_fmt=st_fmt, st_ev=st_ev, st_ven=st_ven,
                st_opp=st_opp, tst=tst, tv=tv, tn=tn, vst=vst, t12=t12)


def attach(name, df, S):
    """attach point-in-time features to candidate rows (name: 'post' = known XI, 'pre' = pool weighted by sel5)."""
    st, st2, r365, st_fmt, st_ev, st_ven, st_opp = S['st'], S['st2'], S['r365'], S['st_fmt'], S['st_ev'], S['st_ven'], S['st_opp']
    tst, tv, tn, vst, ctx2, sty = S['tst'], S['tv'], S['tn'], S['vst'], S['ctx2'], S['sty']
    df = df.reset_index(drop=True)
    df = asof(df, st, ['player_id'], [c for c in st.columns if c.startswith('c_')])
    df = asof(df, st2, ['player_id'], [c for c in st2.columns if c not in ('player_id', 'mdate')])
    df = asof(df, r365, ['player_id'], ['form365', 'n365'])
    df = asof(df, st_fmt, ['player_id', 'fmt'], ['fmt_n', 'fmt_pts_sum'])
    df = asof(df, st_ev, ['player_id', 'event'], ['ev_n', 'ev_pts_sum'])
    df = asof(df, st_ven, ['player_id', 'venue_key'], ['ven_n', 'ven_pts_sum', 'ven_runs_sum', 'ven_bowl_wkts_sum'])
    df = asof(df, st_opp, ['player_id', 'opp'], ['opp_n', 'opp_pts_sum', 'opp_runs_sum', 'opp_bowl_wkts_sum'])
    df = asof(df, tst, ['team'], ['team_scored10', 'team_conceded10', 'team_win10'])
    o = tst.rename(columns={'team': 'opp', 'team_scored10': 'opp_scored10', 'team_conceded10': 'opp_conceded10', 'team_win10': 'opp_win10'})
    df = asof(df, o, ['opp'], ['opp_scored10', 'opp_conceded10', 'opp_win10'])
    df = asof(df, tv, ['team', 'venue_key'], ['tv_n'])
    df = asof(df, tn, ['team'], ['tn_n'])
    df = asof(df, vst, ['venue_key'], ['v_n', 'venue_par', 'venue_spin_share', 'venue_chase_win'])
    # derived
    n = df.c_n.fillna(0)
    df['n_prev'] = n
    gm = FG['pts']  # prior mean points
    df['career_pts'] = (df.c_pts_sum.fillna(0) + 5 * gm) / (n + 5)
    df['career_raw'] = df.c_pts_sum / n.replace(0, np.nan)
    for v in ['pts_bat', 'pts_bowl', 'pts_field']:
        df['career_' + v] = df['c_' + v + '_sum'] / n.replace(0, np.nan)
    df['bat_avg'] = df.c_runs_sum / df.c_dismissed_f_sum.clip(lower=1)
    df['bat_sr'] = 100 * (df.c_runs_sum + 30 * G_RPB) / (df.c_balls_faced_sum.fillna(0) + 30)
    df['balls_faced_pm'] = df.c_balls_faced_sum / n.replace(0, np.nan)
    df['balls_bowled_pm'] = df.c_balls_bowled_sum / n.replace(0, np.nan)
    df['bowl_frac'] = df.c_bowled_sum / n.replace(0, np.nan)
    df['bowl_econ'] = 6 * (df.c_runs_conceded_sum.fillna(0) + 60 * FG['econ']) / (df.c_balls_bowled_sum.fillna(0) + 60)
    df['wkts_pm'] = df.c_bowl_wkts_sum / n.replace(0, np.nan)
    df['bowl_sr_wkt'] = (df.c_balls_bowled_sum.fillna(0) + 60 * FG['bpw']) / (df.c_bowl_wkts_sum.fillna(0) + 60 / FG['bpw'] * 3)
    df['pp_bat_share'] = df.c_bat_pp_sum / df.c_balls_faced_sum.replace(0, np.nan)
    df['death_bat_share'] = df.c_bat_death_sum / df.c_balls_faced_sum.replace(0, np.nan)
    df['pp_bowl_share'] = df.c_bowl_pp_sum / df.c_balls_bowled_sum.replace(0, np.nan)
    df['death_bowl_share'] = df.c_bowl_death_sum / df.c_balls_bowled_sum.replace(0, np.nan)
    df['wk_flag'] = (df.c_wk_act_sum.fillna(0) > 0).astype(float)
    df['catches_pm'] = df.c_catches_sum / n.replace(0, np.nan)
    df['perf50_rate'] = (df.c_perf50_sum.fillna(0) + 5 * 0.25) / (n + 5)
    df['days_since'] = (df.mdate - df.last_date).dt.days
    df['fmt_pts'] = (df.fmt_pts_sum.fillna(0) + 5 * df.career_pts) / (df.fmt_n.fillna(0) + 5)
    df['ev_pts'] = (df.ev_pts_sum.fillna(0) + 5 * df.career_pts) / (df.ev_n.fillna(0) + 5)
    # venue/opp record, shrunk toward career (K=5 matches) and as delta vs career
    df['ven_n'] = df.ven_n.fillna(0); df['opp_n'] = df.opp_n.fillna(0)
    df['ven_pts'] = (df.ven_pts_sum.fillna(0) + 5 * df.career_pts) / (df.ven_n + 5)
    df['ven_pts_delta'] = df.ven_pts - df.career_pts
    df['ven_pts_raw'] = df.ven_pts_sum / df.ven_n.replace(0, np.nan)
    df['opp_pts'] = (df.opp_pts_sum.fillna(0) + 5 * df.career_pts) / (df.opp_n + 5)
    df['opp_pts_delta'] = df.opp_pts - df.career_pts
    df['opp_pts_raw'] = df.opp_pts_sum / df.opp_n.replace(0, np.nan)
    df['form_vs_career'] = df.form10 - df.career_pts
    df['ev_pts_k20'] = (df.ev_pts_sum.fillna(0) + 20 * df.career_pts) / (df.ev_n.fillna(0) + 20)
    df['debut'] = (n == 0).astype(float); df['lowexp'] = (n < 5).astype(float)
    df['top_x_par'] = (df.pos_last3 <= 2).astype(float) * (df.venue_par - FG['par'])
    df['home_share'] = df.tv_n.fillna(0) / df.tn_n.replace(0, np.nan)
    df['home'] = (df.home_share >= 0.25).astype(float)
    df['tier'] = df.match_id.map(ctx2['tier'])
    df['is_t20i'] = (df.fmt == 'T20I').astype(float)
    df['is_assoc'] = (df.tier == 'T20I_assoc').astype(float)
    if 'result' in ctx2:
        df['nr'] = (df.match_id.map(ctx2['result']) == 'no result').astype(float)
    # styles
    s = sty.set_index('player_id')
    df['bowl_group'] = df.player_id.map(s.bowl_group).fillna('unknown')
    df['is_spinner'] = df.player_id.map(s.spin).fillna(False).astype(float)
    df['is_pacer'] = df.player_id.map(s.bowl_type).eq('pace').astype(float)
    df['left_bat'] = df.player_id.map(s.bat_hand).eq('left').astype(float)
    df['spin_x_venue'] = np.where(df.is_spinner == 1, df.venue_spin_share, np.where(df.is_pacer == 1, 1 - df.venue_spin_share, np.nan))
    if name == 'post':
        df['team12'] = (df.groupby(['match_id', 'team']).player_id.transform('size') == 12).astype(float)
        if 'xi_pos' not in df:   # training rows: position in the Cricsheet team sheet (~ batting order)
            df['xi_pos'] = df.set_index(['match_id', 'player_id']).index.map(S['fp'].set_index(['match_id', 'player_id']).pos_adj.to_dict()) \
                if 'pos_adj' in S['fp'] else np.nan
            df['xi_pos'] = df.xi_pos.astype(float)
        tw = df.match_id.map(ctx2.toss_winner_c); bf = df.match_id.map(ctx2.bat_first)
        df['toss_won'] = (tw == df.team).astype(float)
        df['bat_first'] = np.where(bf.isna(), np.nan, (bf == df.team).astype(float))
        # lineup-relative: typical position rank within own XI, share of team's expected overs
        df['pos_rank'] = df.groupby(['match_id', 'team'])['pos_last5'].rank(method='first')
        bb = df.balls_bowled_last5.fillna(0)
        df['exp_bowl_share'] = bb / df.assign(b=bb).groupby(['match_id', 'team'])['b'].transform('sum').replace(0, np.nan)
        df['bowl_rank'] = df.assign(b=bb).groupby(['match_id', 'team'])['b'].rank(ascending=False, method='first')
    else:
        df = asof(df, S['t12'], ['team'], ['team12_last'])
        df['team12'] = df.team12_last.fillna(0.0)
        w = df.sel5
        df['pos_rank'] = df.groupby(['match_id', 'team'])['pos_last5'].rank(method='first')
        bb = df.balls_bowled_last5.fillna(0) * w
        df['exp_bowl_share'] = bb / df.assign(b=bb).groupby(['match_id', 'team'])['b'].transform('sum').replace(0, np.nan)
        df['bowl_rank'] = df.assign(b=bb).groupby(['match_id', 'team'])['b'].rank(ascending=False, method='first')
    return df


def main():
    con = con_()
    fp, ctx, sty = load_inputs(con)
    S = build_states(con, fp, ctx, sty)
    fp, ctx, ctx2 = S['fp'], S['ctx'], S['ctx2']
    log('# ---------------- candidate sets')
    # ---------------- candidate sets ----------------
    ctx2 = ctx.set_index('match_id')
    post = fp[['match_id', 'mdate', 'player_id', 'team', 'opp', 'fmt', 'event', 'venue_key', 'pts', 'pts_bat', 'pts_bowl',
               'pts_field', 'runs', 'bowl_wkts', 'balls_bowled', 'balls_faced']].copy()
    post['played'] = 1.0
    # pre: pool = players in team's previous 5 matches (strictly before)
    tmatch = fp[['match_id', 'mdate', 'team']].drop_duplicates().sort_values(['mdate', 'match_id'])
    tmatch['k'] = tmatch.groupby('team').cumcount()
    xi = fp[['match_id', 'team', 'player_id']]
    tm_k = tmatch.set_index(['team', 'k'])['match_id']
    rows = []
    for lag in range(1, 6):
        t = tmatch.copy(); t['k2'] = t.k - lag
        t = t[t.k2 >= 0]
        t['prev_mid'] = tm_k.reindex(list(zip(t.team, t.k2))).values
        p = t[['match_id', 'mdate', 'team', 'prev_mid']].merge(xi.rename(columns={'match_id': 'prev_mid'}), on=['prev_mid', 'team'])
        p['lag'] = lag
        rows.append(p[['match_id', 'mdate', 'team', 'player_id', 'lag']])
    pool = pd.concat(rows)
    pool = pool.groupby(['match_id', 'mdate', 'team', 'player_id']).agg(sel5=('lag', 'size'), last_lag=('lag', 'min')).reset_index()
    pool['sel5'] = pool.sel5 / 5.0
    mo = fp[['match_id', 'team', 'opp']].drop_duplicates()
    pool = pool.merge(mo, on=['match_id', 'team'])
    pm = fp[['match_id', 'player_id', 'fmt', 'event', 'venue_key', 'pts', 'pts_bat', 'pts_bowl', 'pts_field', 'runs', 'bowl_wkts', 'balls_bowled', 'balls_faced']]
    pre = pool.merge(pm, on=['match_id', 'player_id'], how='left')
    pre['played'] = pre.pts.notna().astype(float)
    for c in ['fmt', 'event', 'venue_key']:
        pre[c] = pre.match_id.map(ctx2[c])
    for c in ['pts', 'pts_bat', 'pts_bowl', 'pts_field', 'runs', 'bowl_wkts', 'balls_bowled', 'balls_faced']:
        pre[c] = pre[c].fillna(0.0)
    # sel features for post rows too (how regular the player is)
    post = post.merge(pool[['match_id', 'team', 'player_id', 'sel5', 'last_lag']], on=['match_id', 'team', 'player_id'], how='left')  # team in key: a transferred player sits in both teams' pools (was a dup-row bug)
    post['sel5'] = post.sel5.fillna(0.0)
    out = {}
    for name, df in (('post', post), ('pre', pre)):
        out[name] = attach(name, df, S)
    log('# ---------------- matchups')
    # ---------------- matchups (pvp + vs type), point-in-time ----------------
    for name, df in out.items():
        df = df[df.mdate >= MIN_DATE].copy()
        df.drop(columns=[c for c in df.columns if c.endswith('_sum')], inplace=True)
        df.to_parquet(f'{FOUT}/base_{name}.parquet', index=False)
        log('base', name, df.shape)


def con_():
    return duckdb.connect(config={'memory_limit': MEM, 'temp_directory': DUCK_TMP, 'preserve_insertion_order': False, 'threads': 2})


def stage_mu(name, y0, y1):
    con = con_()
    df = pd.read_parquet(f'{FOUT}/base_{name}.parquet')
    df = df[(df.mdate.dt.year >= y0) & (df.mdate.dt.year <= y1)]
    sty = load_sty()
    mu = matchups(con, df, sty, weight_col=None if name == 'post' else 'sel5')
    mu.to_parquet(f'{FOUT}/mu_{name}_{y0}_{y1}.parquet', index=False)
    log('mu', name, y0, y1, mu.shape)


def stage_join(name):
    import glob
    df = pd.read_parquet(f'{FOUT}/base_{name}.parquet')
    mu = pd.concat([pd.read_parquet(f) for f in sorted(glob.glob(f'{FOUT}/mu_{name}_*.parquet'))])
    df = df.merge(mu, on=['match_id', 'player_id'], how='left')
    df.to_parquet(f'{FOUT}/feat_{name}.parquet', index=False)
    log('feat', name, df.shape, df.played.mean(), df.pvp_sr_edge.notna().mean())


def load_sty():
    sty = pd.read_parquet(STY)
    sty['bowl_group'] = np.where(sty.bowl_type.eq('pace'), 'pace_' + sty.bowl_arm.fillna('right'), sty.bowl_type.fillna('unknown'))
    sty['spin'] = sty.bowl_type.isin(['off_spin', 'leg_spin', 'left_arm_orthodox', 'left_wrist_spin', 'spin_other'])
    return sty


def matchups(con, df, sty, weight_col=None):
    """PIT batter-vs-bowler and vs-type features against the opposition candidates of the same match."""
    cand = df[['match_id', 'mdate', 'team', 'opp', 'player_id']].copy()
    cand['w'] = df[weight_col].values if weight_col else 1.0
    con.register('cand', cand)
    con.register('sty', sty[['player_id', 'bowl_group', 'bat_hand']])
    con.execute(f"""create or replace temp table dl as select d.*, coalesce(s.bowl_group,'unknown') bg, coalesce(h.bat_hand,'unknown') hand
        from '{OUT}/dl.parquet' d left join sty s on s.player_id=d.bowler_id left join sty h on h.player_id=d.batter_id where d.gender='{GENDER}'""")
    # inclusive cumulative states per date
    def cum(keys, src_cols):
        k = ', '.join(keys)
        sums = ', '.join(f"sum({c}) over (partition by {k} order by mdate rows unbounded preceding) {c}" for c in src_cols)
        return f"""select {k}, mdate, {sums} from (select {k}, mdate, {', '.join(f'sum({c}) {c}' for c in src_cols)} from dl group by all)"""
    con.execute(f"create or replace temp table s_pair as {cum(['batter_id','bowler_id'], ['ball','runs','out'])}")
    con.execute(f"create or replace temp table s_bt as {cum(['batter_id','bg'], ['ball','runs','out'])}")
    con.execute(f"create or replace temp table s_bat as {cum(['batter_id'], ['ball','runs','out'])}")
    con.execute(f"create or replace temp table s_bwh as {cum(['bowler_id','hand'], ['ball','runs','bwk'])}")
    con.execute(f"create or replace temp table s_bw as {cum(['bowler_id'], ['ball','runs','bwk'])}")
    # bowler expected balls/match and batter expected balls/match (PIT) from cand-level data: use s_bw/s_bat with match counts
    con.execute(f"""create or replace temp table s_bwm as select bowler_id, mdate, count(*) over (partition by bowler_id order by mdate rows unbounded preceding) nm
        from (select distinct bowler_id, mdate from dl)""")
    con.execute(f"""create or replace temp table s_btm as select batter_id, mdate, count(*) over (partition by batter_id order by mdate rows unbounded preceding) nm
        from (select distinct batter_id, mdate from dl)""")
    # pairs: batter = candidate, bowler = opposition candidate
    con.execute("""create or replace temp table pr as
        select a.match_id, a.mdate, a.player_id batter_id, a.w w_bat, b.player_id bowler_id, b.w w_bowl
        from cand a join cand b on a.match_id=b.match_id and a.team=b.opp""")
    con.execute("""create or replace temp table x0 as select pr.*, coalesce(s.bowl_group,'unknown') bg, coalesce(h.bat_hand,'unknown') hand
        from pr left join sty s on s.player_id=pr.bowler_id left join sty h on h.player_id=pr.batter_id""")
    con.execute("create or replace temp table x1 as select x0.*, coalesce(p.ball,0) p_b, coalesce(p.runs,0) p_r, coalesce(p.out,0) p_o from x0 asof left join s_pair p on p.batter_id=x0.batter_id and p.bowler_id=x0.bowler_id and x0.mdate>p.mdate")
    con.execute("create or replace temp table x2 as select x1.*, coalesce(t.ball,0) t_b, coalesce(t.runs,0) t_r, coalesce(t.out,0) t_o from x1 asof left join s_bt t on t.batter_id=x1.batter_id and t.bg=x1.bg and x1.mdate>t.mdate")
    con.execute("drop table x0; drop table x1")
    con.execute("create or replace temp table x3 as select x2.*, coalesce(bh.ball,0) bh_b, coalesce(bh.runs,0) bh_r, coalesce(bh.bwk,0) bh_w from x2 asof left join s_bwh bh on bh.bowler_id=x2.bowler_id and bh.hand=x2.hand and x2.mdate>bh.mdate")
    con.execute("drop table x2")
    # per-player (not per-pair) states: attach on the distinct (player, date) then join back
    con.execute("""create or replace temp table bq as select q.*, coalesce(ba.ball,0) a_b, coalesce(ba.runs,0) a_r, coalesce(ba.out,0) a_o, coalesce(tm.nm,0) bt_nm
        from (select distinct batter_id, mdate from x3) q asof left join s_bat ba on ba.batter_id=q.batter_id and q.mdate>ba.mdate
        asof left join s_btm tm on tm.batter_id=q.batter_id and q.mdate>tm.mdate""")
    con.execute("""create or replace temp table wq as select q.*, coalesce(bw.ball,0) bw_b, coalesce(bw.runs,0) bw_r, coalesce(bw.bwk,0) bw_w, coalesce(bm.nm,0) bw_nm
        from (select distinct bowler_id, mdate from x3) q asof left join s_bw bw on bw.bowler_id=q.bowler_id and q.mdate>bw.mdate
        asof left join s_bwm bm on bm.bowler_id=q.bowler_id and q.mdate>bm.mdate""")
    con.execute(f"""create or replace temp table pr2 as select x3.*, bq.a_b, bq.a_r, bq.a_o, bq.bt_nm, wq.bw_b, wq.bw_r, wq.bw_w, wq.bw_nm,
        (a_r + {K_R}*{G_RPB})/(a_b+{K_R}) bat_rpb, (a_o + {K_O}*{G_OPB})/(a_b+{K_O}) bat_opb,
        (bw_r + {K_R}*{G_RPB})/(bw_b+{K_R}) bw_rpb, (bw_w + {K_O}*{G_OPB})/(bw_b+{K_O}) bw_opb,
        w_bowl * (bw_b / greatest(bw_nm,1)) wb, w_bat * (a_b / greatest(bt_nm,1)) wt
        from x3 join bq using(batter_id, mdate) join wq using(bowler_id, mdate)""")
    con.execute("drop table x3")
    # Deviations are anchored on the player's OWN raw rate (lightly regularised) and shrunk by evidence:
    #   dev = (obs - balls*own_rate) / (balls + K)
    # Comparing a subset shrunk toward a *shrunk* overall rate creates a fake edge that just mirrors how lucky
    # the career raw rate is (found in the first factor study: -0.14 rho with future wickets). This form avoids it.
    con.execute(f"""create or replace temp table pr3 as select *,
        case when a_b>0 then a_r/a_b else {G_RPB} end bat_raw_r, case when a_b>0 then a_o/a_b else {G_OPB} end bat_raw_o,
        case when bw_b>0 then bw_w/bw_b else {G_OPB} end bw_exact_o,
        (bw_w + 20*{G_OPB})/(bw_b+20) bw_raw_o, (bw_r + 20*{G_RPB})/(bw_b+20) bw_raw_r from pr2""")
    con.execute(f"""create or replace temp table pr4 as select *,
        (t_r - t_b*bat_raw_r)/(t_b+{K_R}) type_dev_r, (t_o - t_b*bat_raw_o)/(t_b+{K_O}) type_dev_o,
        (bh_w - bh_b*bw_exact_o)/(bh_b+{K_O}) hand_dev_o from pr3""")
    con.execute(f"""create or replace temp table pr5 as select *,
        -- expected pair rate uses BOTH sides' quality (log5-style multiplicative), so the pair deviation is pure
        -- 'chemistry' and does not mirror either player's lucky/unlucky career rate
        (p_r - p_b*(bat_raw_r+type_dev_r)*(bw_raw_r/{G_RPB}))/(p_b+{K_R}) pair_dev_r,
        (p_o - p_b*(bat_raw_o+type_dev_o)*(bw_raw_o/{G_OPB}))/(p_b+{K_O}) pair_dev_o from pr4""")
    wa = lambda w, x: f"sum({w}*{x})/nullif(sum({w}),0)"
    bat = con.execute(f"""select match_id, batter_id player_id,
        100*{wa('wb','type_dev_r')} bvt_sr_edge, 100*{wa('wb','type_dev_o')} bvt_out_edge,
        100*{wa('wb','pair_dev_r')} pvp_sr_edge, 100*{wa('wb','pair_dev_o')} pvp_out_edge,
        100*(any_value(bat_rpb) + {wa('wb','type_dev_r+pair_dev_r')}) mu_exp_sr,
        100*(any_value(bat_opb) + {wa('wb','type_dev_o+pair_dev_o')}) mu_exp_outpct,
        sum(p_b*w_bowl) pvp_balls_bat,
        {wa('wb','bw_raw_r')}/{G_RPB} opp_attack_econ_idx, {wa('wb','bw_raw_o')}/{G_OPB} opp_attack_wkt_idx,
        sum(wb*(bg in ('off_spin','leg_spin','left_arm_orthodox','left_wrist_spin','spin_other'))::int)/nullif(sum(wb),0) opp_spin_share,
        sum(wb) opp_bowl_balls
      from pr5 group by all""").df()
    bowl = con.execute(f"""select match_id, bowler_id player_id,
        100*{wa('wt','pair_dev_o')} pvp_wkt_edge, 100*{wa('wt','pair_dev_r')} pvp_econ_edge,
        100*{wa('wt','type_dev_o')} oppbat_vs_type_out_edge, 100*{wa('wt','type_dev_r')} oppbat_vs_type_sr_edge,
        100*{wa('wt','hand_dev_o')} hand_wkt_edge,
        100*{wa('wt','bat_opb')} opp_bat_outpct, 100*{wa('wt','bat_rpb')} opp_bat_sr,
        sum(p_b*w_bat) pvp_balls_bowl,
        sum(wt*(hand='left')::int)/nullif(sum(wt),0) opp_left_share
      from pr5 group by all""").df()
    return bat.merge(bowl, on=['match_id', 'player_id'], how='outer')


if __name__ == '__main__':
    import sys
    a = sys.argv[1:] or ['base']
    if a[0] == 'base': main()
    elif a[0] == 'mu': stage_mu(a[1], int(a[2]), int(a[3]))
    elif a[0] == 'join': stage_join(a[1])
