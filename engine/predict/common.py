"""Shared feature lists / families for the prediction lab."""
import os
OUT = os.environ.get('FEAT_OUT', os.environ.get('PREDICT_DIR', '/tmp/predict'))

# feature -> (family, plain-words description)
FEATURES = {
    # recent form
    'form3': ('Form', 'avg fantasy pts, last 3 matches'),
    'form5': ('Form', 'avg fantasy pts, last 5 matches'),
    'form10': ('Form', 'avg fantasy pts, last 10 matches'),
    'form_ewm': ('Form', 'recency-weighted pts (half-life 5 matches)'),
    'form365': ('Form', 'avg pts in last 365 days'),
    'form_vs_career': ('Form', 'last-10 form minus career average (hot/cold)'),
    'runs_form10': ('Form', 'avg runs, last 10'),
    'wkts_form10': ('Form', 'avg wickets, last 10'),
    'pts_sd10': ('Form', 'volatility of pts, last 10'),
    # career / experience
    'career_pts': ('Career', 'career avg pts (all T20, shrunk)'),
    'career_pts_bat': ('Career', 'career avg batting pts'),
    'career_pts_bowl': ('Career', 'career avg bowling pts'),
    'career_pts_field': ('Career', 'career avg fielding pts'),
    'perf50_rate': ('Career', 'share of past matches with 50+ pts'),
    'bat_avg': ('Career', 'career batting average'),
    'bat_sr': ('Career', 'career strike rate'),
    'bowl_econ': ('Career', 'career economy'),
    'wkts_pm': ('Career', 'career wickets per match'),
    'bowl_sr_wkt': ('Career', 'career balls per wicket'),
    'n_prev': ('Experience', 'T20 matches played before'),
    'fmt_pts': ('Format/competition record', 'avg pts in this format (T20I vs league)'),
    'ev_pts': ('Format/competition record', 'avg pts in this competition'),
    # venue: player record
    'ven_pts_delta': ('Venue: own record', 'pts at this venue vs own career (shrunk)'),
    'ven_n': ('Venue: own record', 'matches at this venue before'),
    # venue: pitch
    'venue_par': ('Venue: pitch', 'venue avg 1st-innings score'),
    'venue_spin_share': ('Venue: pitch', 'share of wickets to spin at venue'),
    'spin_x_venue': ('Venue: pitch', 'own bowling type suits venue (spinner x spin share)'),
    'venue_chase_win': ('Venue: pitch', 'chasing win rate at venue'),
    # opposition
    'opp_pts_delta': ('Opposition team', 'pts vs this opposition vs own career (shrunk)'),
    'opp_n': ('Opposition team', 'matches vs this opposition'),
    'opp_conceded10': ('Opposition team', 'opposition avg runs conceded, last 10'),
    'opp_scored10': ('Opposition team', 'opposition avg runs scored, last 10'),
    'opp_win10': ('Opposition team', 'opposition win rate, last 10'),
    'team_scored10': ('Own team', 'own team avg runs scored, last 10'),
    'team_win10': ('Own team', 'own team win rate, last 10'),
    # matchups
    'pvp_sr_edge': ('PvP matchup', 'batter SR edge vs these exact bowlers (shrunk)'),
    'pvp_out_edge': ('PvP matchup', 'batter dismissal-rate edge vs these bowlers'),
    'mu_exp_sr': ('PvP matchup', 'expected SR vs this attack (pvp model)'),
    'pvp_balls_bat': ('PvP matchup', 'balls of history vs these bowlers'),
    'opp_attack_econ_idx': ('Opposition team', 'opp bowlers run-rate vs average (attack quality)'),
    'opp_attack_wkt_idx': ('Opposition team', 'opp bowlers wicket-rate vs average (attack quality)'),
    'pvp_wkt_edge': ('PvP matchup', 'bowler wicket-rate edge vs these exact batters'),
    'pvp_econ_edge': ('PvP matchup', 'bowler run-rate edge vs these batters'),
    'pvp_balls_bowl': ('PvP matchup', 'balls of history vs these batters'),
    'bvt_sr_edge': ('Vs bowler/batter type', 'batter SR edge vs opposition bowling types'),
    'bvt_out_edge': ('Vs bowler/batter type', 'batter dismissal edge vs opposition types'),
    'opp_spin_share': ('Vs bowler/batter type', 'share of opposition overs that are spin'),
    'oppbat_vs_type_out_edge': ('Vs bowler/batter type', 'opp batters fall more to this bowling type'),
    'oppbat_vs_type_sr_edge': ('Vs bowler/batter type', 'opp batters score faster vs this type'),
    'hand_wkt_edge': ('Vs bowler/batter type', 'bowler edge vs opp left/right-hand mix'),
    'opp_left_share': ('Vs bowler/batter type', 'share of left-handers in opp top order'),
    'opp_bat_outpct': ('Opposition team', 'opp batters dismissal rate (weakness)'),
    'opp_bat_sr': ('Opposition team', 'opp batters strike rate'),
    # role
    'pos_last5': ('Role/batting position', 'avg batting position, last 5'),
    'pos_rank': ('Role/batting position', 'batting-order rank within the XI'),
    'balls_faced_pm': ('Role/batting position', 'balls faced per match'),
    'balls_bowled_pm': ('Role/batting position', 'balls bowled per match'),
    'balls_bowled_last5': ('Role/batting position', 'balls bowled per match, last 5'),
    'bowl_frac': ('Role/batting position', 'share of matches he bowls'),
    'exp_bowl_share': ('Role/batting position', 'expected share of team overs'),
    'bowl_rank': ('Role/batting position', 'bowling-option rank within the XI'),
    'wk_flag': ('Role/batting position', 'keeper (has stumpings)'),
    'catches_pm': ('Role/batting position', 'catches per match'),
    'is_spinner': ('Role/batting position', 'spinner'),
    'is_pacer': ('Role/batting position', 'pacer'),
    'left_bat': ('Role/batting position', 'left-hand bat'),
    # phase roles
    'pp_bat_share': ('Phase role', 'share of balls faced in powerplay'),
    'death_bat_share': ('Phase role', 'share of balls faced at death'),
    'pp_bowl_share': ('Phase role', 'share of balls bowled in powerplay'),
    'death_bowl_share': ('Phase role', 'share of balls bowled at death'),
    # context
    'home': ('Home/away', 'home venue for team (>=25% of its matches)'),
    'home_share': ('Home/away', "share of team's matches at this venue"),
    'toss_won': ('Toss/batting first', 'team won toss'),
    'bat_first': ('Toss/batting first', 'team bats first'),
    'tier_code': ('Competition level', 'competition tier'),
    'is_t20i': ('Competition level', 'T20 international'),
    'days_since': ('Rest/days since last match', 'days since last match'),
    # v2 role / experience features (2026-12-18)
    'ev_pts_k20': ('Format/competition record', 'avg pts in this competition (shrunk K=20 toward career)'),
    'bb_last1': ('Role/batting position', 'balls bowled in last match'),
    'bb_last3': ('Role/batting position', 'balls bowled per match, last 3'),
    'pos_last1': ('Role/batting position', 'batting position in last match'),
    'pos_last3': ('Role/batting position', 'avg batting position, last 3'),
    'bowled4_rate5': ('Role/batting position', 'share of last 5 matches with a full 4 overs'),
    'keeper_recent': ('Role/batting position', 'kept wicket recently (stumping in last 10)'),
    'imp_rate10': ('Role/batting position', 'impact-sub rate, last 10'),
    'team12': ('Role/batting position', 'impact-player rule in force (12-man list)'),
    'debut': ('Experience', 'debut (no T20 history)'),
    'lowexp': ('Experience', 'fewer than 5 T20s'),
    'is_assoc': ('Competition level', 'associate T20I'),
    'top_x_par': ('Venue: pitch', 'top-order batter x venue par'),
    'xi_pos': ('Role/batting position', 'position in the announced XI (post-toss batting order)'),
    'sel5': ('Selection (pre-toss)', 'played in how many of last 5 team matches'),
    'last_lag': ('Selection (pre-toss)', 'how many team matches since he last played'),
}
POST_ONLY = {'toss_won', 'bat_first'}
TIERS = ['T20I_assoc', 'other_league', 'domestic_ind', 'major', 'T20I_full', 'IPL']


# v2.0 'lean' model (reports/final_model.md): near-zero families removed (venue par/pace-spin, PvP, own venue,
# vs-team record, home/away, rest, competition level, selection regularity, vs bowler/batter type) - they stay as display context.
LEAN = ['form3', 'form5', 'form10', 'form_ewm', 'form365', 'form_vs_career', 'runs_form10', 'wkts_form10', 'pts_sd10',
        'career_pts', 'career_pts_bat', 'career_pts_bowl', 'career_pts_field', 'perf50_rate', 'bat_avg', 'bat_sr', 'bowl_econ',
        'wkts_pm', 'bowl_sr_wkt', 'n_prev', 'fmt_pts', 'ev_pts_k20', 'opp_conceded10', 'opp_scored10', 'opp_win10',
        'team_scored10', 'team_win10', 'opp_attack_econ_idx', 'opp_attack_wkt_idx', 'opp_bat_outpct', 'opp_bat_sr',
        'pos_last5', 'pos_rank', 'balls_faced_pm', 'balls_bowled_pm', 'balls_bowled_last5', 'bowl_frac', 'exp_bowl_share',
        'bowl_rank', 'wk_flag', 'catches_pm', 'is_spinner', 'is_pacer', 'left_bat', 'pp_bat_share', 'death_bat_share',
        'pp_bowl_share', 'death_bowl_share', 'toss_won', 'bat_first', 'bb_last1', 'bb_last3', 'pos_last1', 'pos_last3',
        'bowled4_rate5', 'keeper_recent', 'imp_rate10', 'team12', 'debut', 'lowexp', 'is_assoc', 'top_x_par']
SEEDS = 5   # seed-averaged LightGBM (stabilises picks; measured rho +0.003, C/VC pts +4.8 vs one seed)


def feats(variant):
    """post = lean (62); post_ord = lean + announced XI position; pre = lean without toss + selection regularity"""
    if variant == 'post':
        return list(LEAN)
    if variant == 'post_ord':
        return list(LEAN) + ['xi_pos']
    return [k for k in LEAN if k not in POST_ONLY] + ['sel5', 'last_lag']


def prep(df):
    df = df.copy()
    df['tier_code'] = df.tier.map({t: i for i, t in enumerate(TIERS)}).astype(float)
    df['seg'] = df.tier.map(lambda t: 'T20I' if t.startswith('T20I') else ('IPL' if t == 'IPL' else 'Other leagues'))
    return df
