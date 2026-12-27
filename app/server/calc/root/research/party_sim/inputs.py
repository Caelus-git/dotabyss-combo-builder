"""Stage 1. Explicit ordered inputs and comparison conditions."""
from dataclasses import dataclass, replace, field, InitVar
from decimal import Decimal
from functools import lru_cache
from sources import data, frozen, model, old
import chardb

FLARE, AQUA, CHIHIRO = 1300065, 1300066, 1300060
PICO, GEMMA, BERISA = 1300011, 1200014, 1300056
TIMING16_DEFAULT = frozenset({1300042,1300052,FLARE,PICO,1300037,1300010,1300014,BERISA})
class DefaultCrit(float):
    """Omitted legacy rate. Preserve numeric repr and survive dataclasses.replace."""


TIMING16_IDS = TIMING16_DEFAULT | {1300041}
BOW, DEEP = old.NAMES['blackBow'], old.NAMES['deepRifle']
DRESS = '칠흑의 드레스'
BOOK = '深蝕の魔導書'
# U0 enchantments. The equipment CSV supplies the job and family, not proc probability.
DAMAGE_WEAPONS = {name:g for name,g in chardb.equipment().items()
                  if g['detail'] in (61,65,68,70)}
GEAR = {**model.REVIEW['weaponEffects'],
        **{name:dict(family=g['family'],trigger='damage') for name,g in DAMAGE_WEAPONS.items()}}
FINISH_CUTIN_SHOWN = 1.35  # DC 2 A, F3. Independent delay only when shown.


# Comet Lv106, video_read/v1..3/RESULT_KO.md, mana >=8 to payment.
# v3 #2 excludes the 5.7 s assault pause (mana_1s.csv, 05:06 -> 05:05).
WAITS = {'v1':(.93,10.67,10.07,19.53),'v2':(.183,4.567,.8,10.333,5.583,9.433,15.9,13.5,.4),
         'v3':(9.133,19.1,13.916)}
EMPIRICAL_WAIT = sum(WAITS.values(), ())


def number(x):
    if type(x) not in (int, float, Decimal, DefaultCrit) or not Decimal(str(x)).is_finite():
        raise ValueError(f"유한한 수 필요 {x!r}")
    return Decimal(str(x))


def check(ok, why):
    if not ok:
        raise ValueError(why)


def ordered(seq):
    check(isinstance(seq, (tuple, list)), "순서가 있는 목록 필요")
    return tuple(seq)


# REVIEW_HITTABLE_KO.md. skill: hits do nothing from the preparation to the end of the own skill or chain motion (decided: skill, dot, state).
# special, normal: also during the enhanced and the normal attack.
# dot: running damage does nothing either. state: neither do ailments and debuffs.
# REVIEW_RAID_KO.md 2 and 7. crit: one roll per attack for everybody it hits. order: members of equal HP ratio in the order of the
# formation. lane: 0.5 m sideways instead of 1 m in the splash of a hit.
HIT_RULES = ('crit','order','lane')
# clip_box: every hit check on enemies has the box and centre of its own clip (db_boxes.csv), not the first one of the action.
# ally_box: a hit check on allies reaches only those inside its box.
# far_adds: all minions first walk to 5 m behind the pivot of the boss and do nothing before; those that shoot stand and hit at
# twice their range. late_branch: a branch inside a projectile is decided when the projectile is made. plant_box: the servant of
# 1300019 hits only inside its own box, 1.5 m before the place where its target stood. near_once: a minion that came within 10 m of the boss once stays a target, and hit checks have no such limit.
# member_hate: a member that looks for the highest threat counts the threat of the enemies that struck it, not the distance alone.
# newborn: until a minion begins its own first attack or heal nobody can choose it and the AUTO count leaves it out. It can be hit.
# last_two: every hit check leaves out the two newest of the newborn minions. sniper: buff 603 looks for the enemy far away.
# add_heal: mages and monks among the minions heal their own side. aerial: a harpy in the air is chosen and hit only by actions with _isAerialHit, it rests every 20 s, and minions without that flag cannot strike our flying members. The boss of 연옥 cannot either. Actions of our own side without the flag pass our flying members by, and a search of a skill's own looks with its own flag. cut_first: a hit check orders and cuts what it searches for before it asks its box. search_all: a skill or chain with a search of its own looks through all living enemies, and does not start while who it finds is new or out of reach.
# flight: a projectile without a throw state starts at its target, and the ball of the cannon of 1300014 (from the muzzle, at the nearest one on the ground) strikes once, everybody whom its box touches first.
# fly_hate, boss tab: a minion that flies goes for the member with the highest threat that is farthest away, a flying one even more.
# servants: cannon and plant stay for their time when their caster falls, the plant has no critical hits, the statue has the crit of the affection points and strikes from where it was put.
# flyer: so does a member that flies. hate_first: a normal, enhanced or skill action takes the enemy with the highest threat of all;
# out of range, a flyer or sniper does not attack. hate_walk, only with hate_first: all members walk to it instead.
AIM_RULES = ('clip_box','ally_box','far_adds','late_branch','near_once','member_hate','newborn','last_two','add_heal','sniper','flyer','plant_box','aerial','cut_first','search_all','flight','fly_hate','servants','hate_first','hate_walk')
FOE_RULES = ('stone','weaken','frozen','loss','star','hp_link','statue','taunt')       # foes.py, all on in both cards
AIMS = AIM_RULES[:18]         # on in both cards
CAST_SAFE = ('skill','special','normal','dot','state')
TAB_PARTS = {'group','growth','element','facilities','statue','tune','trap','satiety','stars','barrier','mana','dread','sinner','fanatic',
             'grace','appeal','stardust','shower','cure','diagnosis'}


@dataclass(frozen=True)
class Scenario:
    seconds: float = 90
    enemy: str = "boss_adds"
    mode: str = "idle"
    start_mana: float = 0
    equipment: str = "auto"
    level: int = 100
    defense: float = 27
    def_up: float = 0
    weak: tuple = ()
    rank: int = 1
    wind_auto: bool = True
    void_policy: str | None = None
    legacy_s16: bool = False
    miasma: int = 0
    speed: int = 1
    timing: str = 'ledger'  # measured = explicit video motion inputs
    crest_discount: tuple = ()  # (member, crystal condition reduction)
    solo_seconds: tuple = ()  # (character, own chain flow excluding cut-in)
    normal_motion: tuple = ()
    ordinary_profile: str = 'weapon'  # timing=asset. character or s27 for comparison
    pattern_advance: str = 'normal'  # reset_skill restarts at N after an action skill
    combo_caps: tuple = ()
    loss: tuple = ()  # (t, member)
    specials: tuple = ()  # (t, member), explicit starts
    unable: tuple = ()  # individual CanChain=false
    dead_skill_blocks: bool = False
    crystal_gap: float = 0
    debuff_first: bool = False
    damage_roll: bool = True
    attack_buff: float = 0
    procs: bool = True
    # ON: None selects the equipment source. Numeric 0 and .1 are explicit.
    equipment_crit: float | None = None
    front_hits: float = model.TIME['frontHitsPerSec']
    kill_chance: float = 1/30
    kills: tuple | None = None
    overrides: tuple = ()  # (id, crit/evade/combo or row, probability)
    extra_actions: bool = True
    resist: tuple = ()
    debuff_resist: tuple = ()
    natural: str | None = None            # profile name at 90s
    tick: float = 1
    first_tick: float | None = None
    new_stage_on_tick: bool = True
    periodic_level: int = 10  # periodic mana only, 0 disables the two passives
    periodic_at_zero: bool = False
    opening: bool = True
    cooldown: float = 3
    shared_cooldown: bool = True
    auto_model: str = 'profile'   # event = archived S11/S12 motion & scheduling
    auto_wait: tuple = ()      # explicit samples override the empirical default
    auto_period: float = 1.02
    auto_phase: float | None = None
    back_pause: float = 13.2
    front_pause: float = 9.75
    assist_pause: float = 13.2
    transition_pause: float = 5.7
    preparation: float = .9
    disabled: tuple = ()       # (all/front/back/assist, start, end, reason)
    untargetable: tuple = ()   # (enemy slot, start, end), crystal targeting only
    wait_scale: float = 1
    time_stop: bool = True
    berisa_late: bool | None = None
    motion: tuple = ()          # (member id, self skill seconds)
    weapon_motion: tuple = ()   # (weapon type, self skill seconds)
    chain_seconds: float | None = None
    first_attack: float = 0
    front_first: bool = True
    direct_charge_scaled: bool = True
    charge_rules: str = 'code'
    fc_charge: bool = True
    ability_rounding: str = 'floor'
    video_max_abilities: bool = False  # s33, only MIL and awakened BERISA
    recorded_slots: tuple = ()  # s32: unlocked ability IDs, independent of awakening tiers
    mil_growth: int | None = None  # s34: None = char_db 20229 at the template tier; 0/1/2 = old fixed table
    mil_per_target: bool = True   # s34 §15·18: 10066 draws per eligible heal target (old: once per heal)
    berisa_charge_on_any: bool = True
    berisa_charge_assist: bool = True  # s34 §18: 10199/20392 assists receive (old False)
    berisa_fc_timing: str = 'end'  # s34 §18: once per successful FC end ('press' = old payment time)
    db_values: bool = True        # s34: ability values per tier/level from char_db (False = old constants)
    stemia_rule: str = 'highest'  # s34 §15 B01–03: highest-ATK front/back ally, no HP deficit ('injured' = old)
    strict_time_triggers: bool = True  # s34 §15 B08 / §17: elapsed > duration, carry-over (False = old ≥)
    gear_rules: str = 'reviewed'  # s34 §17 equipment rules ('legacy' = s33 handling)
    gear_off: tuple = ()          # diagnostics: reviewed sub-rules to skip (per_grant, per_notification, consume, assist, star)
    clip_hits: str = 'db'         # s34: action/chain effects at char_db root clip times ('none' = old 0 s)
    projectile_hits: str = 'launch'  # s36 default: Speed-type keeps fire + delay + child offset, flight 0
                                     # (미확인, lower bound); 'now' = s35 popup; 'popup_all' = s34
    stemia_landing: bool = True   # s35 B03: search at fire (4.05 s), re-search at landing, effects there
    stemia_flight: float = 0      # Speed 10 flight time 미확인 (diagnostic; 0 = landing at fire)
    gear_hit_delay: bool = True   # s35 §17 E40·E113: append-skill damage at its timeline offset
    combo_rule: str = 'b09'       # s35 B09: DB base, sum then decay, cap 1 after decay ('capped' = s34)
    mil_full_hp_excluded: bool = False  # s35 check only: void 10066 successes on full-HP targets
    mil_diag: tuple = ()          # diagnostics: 'trace' (mil_draw events), 'no_fc_time'
    hit_mapping: str = 's36'      # s36: multiplicity, exclusive branches once, summon hits unmapped ('s35')
    crit_check_gear: bool = True  # s36 E107 暁光の杖 on the crit judgement (False = s35: first-hit processing)
    kill_attribution: bool = True # s36 E77/E139: 鳳翼の神弓 real wearer kill only, 碧光のツルハシ any enemy death
    heal_source_filter: bool = True  # s36 E122/B07: Give-side heal triggers skip ability/periodic/append heals
    pursuit_count: str = 'hit'    # follow-up notifications per hit call; 'target'/'coef' = sensitivity only
    combo_permille: bool = True   # s36 B09: integer ‰ comparison (Range(0,1000) < p)
    branch_rule: str = 's38'      # s37: fire-clip conditions reach child hits; s38: all-met rows when paths differ
                                  # ('s37' = nearest first-seen mask, 's36' = sibling names only)
    db_coefficients: bool = True  # s38: no template attack row → char_db clip coefficients (s37: no damage)
    db_percent: bool = True       # s39: DB clip damage is % → /100 once (s38 applied it 100x)
    db_targets: bool = True       # s39: DB hit-check target table (s38: FC text only → ファリス FC single)
    damage_weapons: bool = True
    db_heals: bool = True
    paired_draws: bool = True
    event_draws: bool = True
    all_characters: bool = True
    db_growth: tuple = ()  # (unit, level, breakthrough) for the DB-only profiles
    source_rounds: bool = True
    heal_handover: bool = True
    ayame_clip: bool = True
    timing16: frozenset[int] = TIMING16_DEFAULT  # character IDs using their buff clips
    red_extra: int = 1
    cast_seconds: float | None = None
    lock: str = "participants"
    hit_delay: float = 0
    hit_offsets: tuple = ()       # (id, action kind, tuple of offsets)
    include_end: bool = True
    press_at_end: bool = False
    charge_tick: float = 1
    time_gain: float = 1
    damage_ratio: float = .33
    efficiency: tuple = ()        # (id, multiplier replacing passive efficiency)
    intervals: tuple = ()         # (id, seconds)
    damage: tuple = ()            # (second, id, fraction of max HP)
    absences: tuple = ()          # (id, begin, end), half-open
    fallen: tuple = ()            # explicit deaths, also excluded from FC
    initial_crests: tuple = ()    # (id, integer)
    initial_blue: bool = False
    heal_requests: tuple = ()     # HP <=50% crossings in idle, tap requests otherwise
    front_per_back: int = 1
    proc_events: tuple = ()       # (second, id, crest CSV row)
    target_offset: int = 0
    reselect_min: bool = True
    extra_requires_ten: bool = False
    free_front_refund: bool = True
    wave: tuple | None = None  # (spawn, death, slot, disaster group row, killer or None)
    drop_delay: float = 0
    enemy_drops: bool = False  # diagnostic only
    break_time: float = 40
    assault_start: float | None = None
    resist_assault: bool | None = None
    break_delay: float = 0
    charger_first: tuple = ()
    opening_time: float = 0
    back_changes: tuple = ()
    motion_scope: str = 'row'
    break_mana: float | None = None
    summons: tuple = ((28,30,2),(58,60,2))  # spawn, death, count
    replacements: tuple = ()  # within a wave: (elapsed second, slot)
    positioning: tuple = ()    # (member id, start, end)
    block_rule: str = 'mode'
    assist_skills: bool | None = None
    charge_during_motion: bool = True
    fc_before_cast: bool = False
    bungkoe_layers: str = 'additive'
    highest: tuple = ()           # explicit priority by observed attack
    allies_include_assist: bool = False
    # S19 isolation controls. None inherits the selected version.
    legacy_ordinary: bool | None = None
    legacy_solo: bool | None = None
    legacy_finish: bool | None = None
    chain_flow_seconds: tuple = ()  # (id, full type-30 duration); overrides asset times or opts s20 into F6
    include_action_start: bool = True
    chain_tail_blocks: bool = True
    finish_cutin: float = 0  # 12/18 user correction: skip ON for builder and recordings
    review43c: bool = True  # s43d: direct refill +3.0 m (CharacterPositionRule 395)
    adds_move: str = 'advance'  # s43d bounds: 'advance' = code movement, 'hold' = adds stay at spawn
    spatial: bool = True  # s43c SP46 placement and targeting
    review43: bool = True  # s43b: SP46 timing, targeting and death attribution
    join_awakenings: bool = True  # s43: restore built-ins on first arrival
    review42: bool = True  # s42b review fixes
    db_effects: bool = field(default=False,repr=False)
    profile_ref: object = field(default=None,repr=False)
    synthetic_ep: tuple[int,...] = field(default=(0,)*6,repr=False)
    db_humena_dodge: bool = field(default=True,repr=False)

    # (generation identity, weak-element, species, optional position and size flags)
    db_enemy_traits: tuple = field(default=(),repr=False)
    db_update_hz: int = field(default=60,repr=False)
    db_entry_cleanse: bool = field(default=True,repr=False)
    db_nina_dodge: bool = field(default=True,repr=False)
    db_vespera_shock: bool = field(default=True,repr=False)
    db_vespera_crit: bool = field(default=True,repr=False)
    db_vespera_staff: bool = field(default=True,repr=False)
    db_assist_bonus: bool = field(default=True,repr=False)
    # Replay only: (battle time, orb value) of an observed assault break reward.
    db_break_mana: tuple = field(default=(),repr=False)
    # Account terms fixed by the user (12/22): buildings at maximum, rank 4 armour with an average roll. Off: 0 and ().
    db_building: int = field(default=130,repr=False)  # permille of HP, ATK and DEF, every position
    db_armor: tuple[int,int,int] = field(default=(640,480,600),repr=False)  # flat DEF of front, back, assist
    db_ore: bool = field(default=False,repr=False)  # an attackable MineEnemy (unit type 1051) stands on the field
    db_rank: int = field(default=9,repr=False)  # crystal RANK of the laboratory, replaces rank in ON
    # Seconds that ability and equipment timers run before the battle clock (SYSTEM_RULES P-6).
    # None = db_contract.PRE_BATTLE for the boss. The shift is added to either value.
    db_pre_battle: float|None = field(default=None,repr=False)
    db_pre_battle_shift: float = field(default=0,repr=False)
    # Wait and flight of a mana orb. The orb applies the battle speed twice: delay/speed battle seconds. 0 = at once.
    db_orb_delay: float = field(default=.8,repr=False)
    # ATK and DEF that a boss of the six patterns gives itself (boss_buffs.py), and with db_incoming every state its
    # attacks lay on members (incoming.py). Off in the main cards: DEF 27, direct damage only.
    db_boss_buffs: bool = field(default=False,repr=False)
    # (boss ATK P1, P2, add ATK, mode bits), see incoming.py. None = not given: db_contract.INCOMING in the fight
    # of a boss pattern, nothing elsewhere. () = off, the assumed 2% front trial.
    db_incoming: tuple | None = field(default=None,repr=False)
    # Where the members stand inside their attack window (standing.json): expected or far. Read with db_incoming.
    db_standing: str = field(default='expected',repr=False)
    # A healing-weapon member with no hurt ally only follows the front row and starts no action (follow.py).
    db_heal_follow: bool = field(default=True,repr=False)
    # Boss fights: the score is the mean over an end time uniform in seconds*(1-x) .. seconds*(1+x). 0 = exact end.
    db_end_window: float = field(default=.1,repr=False)

    # Boss fights: where the caster stands when a force chain ('fc'), an action skill ('skill') or either ('both')
    # starts, by the rule of the game (fc_place.py). None = always just before the nearest enemy.
    db_fc_place: str | None = field(default='both',repr=False)

    # The whole fight of the boss tab (boss_tab.py): real HP lines, assault, line 3. None = the main cards.
    # A tuple switches parts off, see TAB_PARTS. 'diagnosis' switches nothing off: it lets a boss be fought without
    # its melody, for comparisons only, since the ailments that the melody stops are not modelled.
    boss_tab: bool | tuple | None = field(default=None,repr=False)
    # Per mille on ATK, DEF and HP of every member of the party, the ladder of boss_score.py. Boss tab only.
    tab_strength: int = field(default=1000,repr=False)
    # boss tab, manual play (BossTab.poll_chain): '' = press as in the main cards, 'save' = the hand saves mana,
    # 'auto' = AUTO is on (mode 'idle') and the hand takes over at the barrier and from the assault on
    tab_hand: str = field(default='',repr=False)
    # boss tab, on in boss_card (tab_walk.py): minions walk up to the member they aim at, members that run during a skill stand
    # there, normal attacks are measured from the own place
    tab_walk: bool = field(default=False,repr=False)
    # late_death.py: nobody dies and no HP line changes while a force chain runs: '', 'minions', 'carry', 'full'
    late_death: str = field(default='',repr=False)
    # boss tab, on in boss_card: a minion that is killed gives drop_energy / 1000 mana (REVIEW_MANA_KILL_KO.md)
    kill_mana: bool = field(default=False,repr=False)
    # boss tab: what charm, loss, petrification and paralysis do to bosses and minions (jam.py)
    jam: bool = field(default=False,repr=False)
    # options of a weapon that are always on and have no random type, at their mean, and the mean of its main stat (db_gear2.csv)
    gear2: bool = field(default=False,repr=False)
    # Members are invincible while their own skill or chain motion runs (ActionSkillSequence.CheckInvincible):
    # the parts of CAST_SAFE that hold. () = never.
    cast_safe: tuple = field(default=(),repr=False)
    # How attacks of the enemy choose and hit members, parts of HIT_RULES.
    hit_rules: tuple = field(default=(),repr=False)
    # Which boxes, places and moments the hits of the members and the shots of the minions use, parts of AIM_RULES.
    aim_rules: tuple = field(default=(),repr=False)
    # Attack-up buffs of the healer raise the heal as well, attack-down lowers it (REVIEW_HEAL_KO.md).
    heal_atk: bool = field(default=False,repr=False)
    # Every held crest gives +1 % ATK (impact, in the sum of buff 10) or +1 % crit (passion), besides the charge efficiency.
    crest_stats: bool = field(default=False,repr=False)
    # Burning enemies lose HP every second, one of burn.MODES.
    burn_hurt: str = field(default='',repr=False)
    # Effects on enemies and of two abilities that were missing, parts of FOE_RULES (foes.py).
    foe_rules: tuple = field(default=(),repr=False)
    # Affection points of every member, all in the parameter of db_bond.csv (bond.py). 0 = none.
    bond: int = field(default=0,repr=False)
    # The armour that the card recommends has its effect (wear.py). It counts as owned, no tick.
    armour: bool = field(default=False,repr=False)
    # main patterns (main_rules.py). tab_walk, late_death and kill_mana work there too
    main_group: bool = field(default=False,repr=False)
    main_heart: bool = field(default=False,repr=False)
    add_seat: bool = field(default=False,repr=False)
    # Level of the boss, a key of boss_levels.json. None = the level of boss_tab.json.
    boss_level: int | None = field(default=None,repr=False)

    @property
    def dodge_rules(self):
        return (self.db_nina_dodge,self.db_vespera_shock,self.db_vespera_crit,self.db_vespera_staff)

    @property
    def indexed_rounds(self):
        return self.paired_draws and self.event_draws and self.source_rounds

    @property
    def resolved_auto(self):
        if self.auto_model=='profile':
            return 'empirical' if self.legacy_s16 and self.enemy=='boss_adds' else 'tick'
        return self.auto_model

    @property
    def enemy_names(self):
        if self.enemy=='boss_adds':
            return ('boss',)+tuple('add'+str(j+1) for j in range(max(n for _,_,n in self.summons)))
        return ('boss',) if self.enemy=='boss1' else ('near','middle','far')

    def __post_init__(self):
        check(type(self.db_effects) is bool and (self.db_effects or self.profile_ref is None),
              'account requires DB effects')
        if self.db_effects:
            if self.db_armor==():                        # explicit off value of an adapter
                object.__setattr__(self,'db_armor',(0,0,0))
            check(type(self.db_update_hz) is int and self.db_update_hz>0,'db_update_hz')
            check(type(self.db_entry_cleanse) is bool,'db_entry_cleanse')
            check(type(self.db_assist_bonus) is bool,'db_assist_bonus')
            check(type(self.db_building) is int and self.db_building>=0,'db_building')
            check(type(self.db_armor) is tuple and len(self.db_armor)==3 and
                  all(type(v) is int and v>=0 for v in self.db_armor),'db_armor')
            check(type(self.db_ore) is bool,'db_ore')
            check(type(self.db_rank) is int and self.db_rank>=1,'db_rank')
            check(self.db_pre_battle is None or number(self.db_pre_battle)>=0,'db_pre_battle')
            check(number(self.db_orb_delay)>=0,'db_orb_delay')
            check(type(self.db_boss_buffs) is bool,'db_boss_buffs')
            check(type(self.db_heal_follow) is bool,'db_heal_follow')
            check(0<=number(self.db_end_window)<1,'db_end_window')
            check(self.db_standing in ('expected','far'),'db_standing')
            check(self.db_fc_place in (None,'fc','skill','both'),'db_fc_place')
            check(self.boss_tab in (None,True) or type(self.boss_tab) is tuple and self.boss_tab and
                  set(self.boss_tab)<=TAB_PARTS,'boss_tab')
            check(type(self.tab_strength) is int and self.tab_strength>0 and (self.boss_tab or self.tab_strength==1000),'tab_strength')
            check(self.tab_hand=='' or self.tab_hand in ('save','auto') and self.boss_tab and
                  (self.tab_hand=='auto')==(self.mode=='idle'),'tab_hand')
            check(type(self.tab_walk) is bool and (self.boss_tab or self.adds_move=='advance' or not self.tab_walk),'tab_walk')
            check(self.late_death in ('','minions','carry','full'),'late_death')
            check(type(self.kill_mana) is bool,'kill_mana')
            for k in ('main_group','main_heart','add_seat'):
                check(type(getattr(self,k)) is bool and not (self.boss_tab and getattr(self,k)),k)
            check(type(self.jam) is bool and (self.boss_tab or not self.jam),'jam')
            check(self.boss_level is None or type(self.boss_level) is int and self.boss_tab,'boss_level')
            check(type(self.gear2) is bool,'gear2')
            check(type(self.cast_safe) is tuple and set(self.cast_safe)<=set(CAST_SAFE) and (not self.cast_safe or 'skill' in self.cast_safe),'cast_safe')
            check(type(self.armour) is bool,'armour')
            check(type(self.heal_atk) is bool,'heal_atk')
            check(type(self.crest_stats) is bool,'crest_stats')
            check(type(self.foe_rules) is tuple and set(self.foe_rules)<=set(FOE_RULES),'foe_rules')
            check(self.burn_hurt in ('','data','low'),'burn_hurt')
            check(type(self.bond) is int and 0<=self.bond<=10,'bond')
            check(type(self.hit_rules) is tuple and set(self.hit_rules)<=set(HIT_RULES),'hit_rules')
            check(type(self.aim_rules) is tuple and set(self.aim_rules)<=set(AIM_RULES),'aim_rules')
            if self.db_incoming is not None:
                from incoming import valid
                check(valid(self.db_incoming),'db_incoming')
            number(self.db_pre_battle_shift)
            check(type(self.db_break_mana) is tuple and all(type(r) is tuple and len(r)==2 and
                  all(number(v)>=0 for v in r) for r in self.db_break_mana),'db_break_mana')
            check(all(type(x) is bool for x in self.dodge_rules) and type(self.db_humena_dodge) is bool,'db_humena_dodge')
            check(type(self.db_enemy_traits) is tuple and all(type(r) is tuple and 3<=len(r)<=5
                  and type(r[0]) is tuple and all(type(v) is int and v>=0 for v in r[1:])
                  for r in self.db_enemy_traits) and len({r[0] for r in self.db_enemy_traits})==len(self.db_enemy_traits),
                  'enemy traits')
            from profiles import resolve
            if self.profile_ref is None:
                from db_engine import default_account
                object.__setattr__(self,'profile_ref',default_account())
            resolve(self.profile_ref)
            check(type(self.synthetic_ep) is tuple and len(self.synthetic_ep)==6
                  and all(type(v) is int and v>=0 for v in self.synthetic_ep),'synthetic EP')
            check(not self.db_growth and not self.legacy_s16 and not self.video_max_abilities,
                  'conflicting legacy profile')
        check(type(self.timing16) is frozenset and
              all(type(i) is int and i in TIMING16_IDS for i in self.timing16),
              'timing16 캐릭터 스위치')
        if self.legacy_s16:
            # s34: the archived s16 model keeps every s34 rule switch at s33 unless set explicitly.
            for key,old in S33_RULES.items():
                if getattr(self,key)==self.__dataclass_fields__[key].default:
                    object.__setattr__(self,key,old)
        for key,old,new in [('assist_skills',True,self.timing in ('measured','asset')),('cast_seconds',2.5,0),('natural','video','13.5'),('void_policy','strongest','higher'),
                            ('berisa_late',True,False),('resist_assault',True,False),('break_mana',4,25)]:
            if getattr(self,key) is None:
                object.__setattr__(self,key,old if self.legacy_s16 else new)
        for flag in (self.legacy_ordinary,self.legacy_solo,self.legacy_finish):
            check(flag is None or type(flag) is bool,'s19 비교 스위치')
        check(type(self.miasma) is int and 0<=self.miasma<=3,'瘴気')
        check(type(self.speed) is int and 1<=self.speed<=3,'배속')
        check(self.ordinary_profile in ('weapon','character','s27'),'통상 자료')
        check(self.pattern_advance in ('normal','reset_skill'),'행동 패턴')
        check(self.timing in ('ledger','measured','asset'),'모션 자료')
        check(type(self.include_action_start) is bool and type(self.chain_tail_blocks) is bool,'에셋 시간 옵션')
        if self.timing=='asset':
            check(self.time_stop and not self.legacy_s16 and not self.legacy_solo and
                  not self.solo_seconds and self.chain_seconds is None,'에셋과 고정 FC 시간 혼용')
        check(all(type(n) is int and 0<=n<=5 for _,n in self.crest_discount),'문장 요구량 감소')
        check(number(self.finish_cutin)>=0,'피니시 컷인')
        check(not self.chain_flow_seconds or (self.time_stop and not self.legacy_s16),'FC 흐름은 원장 시간 정지 전용')
        for pairs in (self.crest_discount,self.solo_seconds,self.normal_motion,self.combo_caps,self.chain_flow_seconds):
            check(len(dict(pairs))==len(pairs) and all(number(x)>=0 for _,x in pairs),'개인 타이머')
        check(all(type(x) is int for _,x in self.combo_caps),'연격 한도')
        check(self.mode in ('idle','tap','pair') and self.enemy in ('boss1','multi3','boss_adds'), "운용/적")
        check(self.equipment in ('fixed','auto') and self.natural in ('9','13.5','video','flat'), "장비/마나")
        check(self.lock in ('participants','all','none'), "행동 대기")
        for entries in (self.motion,self.weapon_motion):
            check(len(dict(entries))==len(entries) and all(type(i)==int and number(x)>=0 for i,x in entries),'모션 지정')
        check(type(self.level) is int and self.level > 0, "레벨")
        check(number(self.defense)>0 and number(self.def_up)>=0, "방어")
        check(type(self.periodic_level) is int and 0<=self.periodic_level<=10,'주기 충전 레벨')
        check(type(self.rank) is int and self.rank>=0, "Rank")
        check(self.void_policy in ('higher','strongest','latest'), "허공 정책")
        for x in (self.crystal_gap,self.front_hits,self.attack_buff):
            check(number(x)>=0, "음수 계수")
        if not self.db_effects and self.equipment_crit is None:
            object.__setattr__(self,'equipment_crit',DefaultCrit(model.MODEL['equipmentCrit']))
        check(0<=number(self.kill_chance)<=1,"확률")
        if self.equipment_crit is not None:
            check(0<=number(self.equipment_crit)<=1,"확률")
        check(self.bungkoe_layers in ('single','additive'),'붕괴 중첩')
        check(self.block_rule in ('mode','wait_all','exclude'),'참가자 대기')
        check(number(self.drop_delay)>=0,'구슬 지연')
        if self.wave is not None:
            object.__setattr__(self,'wave',tuple(ordered(r) for r in ordered(self.wave)))
            for a,b,slot,row,killer in self.wave:
                check(0<=number(a)<number(b) and type(slot)==int and type(row)==int,'웨이브')
        if self.kills is not None:
            object.__setattr__(self,'kills',tuple(ordered(v) for v in ordered(self.kills)))
        check(0 <= number(self.start_mana) <= 10, "시작 마나")
        check(self.first_tick is None or number(self.first_tick) >= 0, "첫 틱")
        if self.chain_seconds is None and (self.legacy_s16 or self.timing=='measured' or not self.time_stop):
            object.__setattr__(self,'chain_seconds',3)
        for x in (self.seconds, self.tick, self.charge_tick):
            check(number(x) > 0, "간격은 양수")
        for x in (self.cooldown, self.hit_delay, self.time_gain, self.damage_ratio, self.cast_seconds):
            check(number(x) >= 0, "음수 시간/계수")
        check((self.chain_seconds is None and self.first_attack==0) or (self.chain_seconds is not None and 0 <= number(self.first_attack) < number(self.chain_seconds)), "첫 공격 지연")
        check(not self.press_at_end or self.include_end, "종료 틱 제외와 종료 결제 충돌")
        for x in (self.front_per_back, self.target_offset, self.red_extra):
            check(type(x) is int and x >= 0, "음이 아닌 정수")
        for key, f in self.__dataclass_fields__.items():
            val = getattr(self,key)
            if f.type is bool:
                check(type(val) is bool, key)
            if f.type is tuple:
                seq = ordered(val)
                if key not in ('recorded_slots','heal_requests','highest','resist','debuff_resist','weak','auto_wait','gear_off','mil_diag','cast_safe','hit_rules','aim_rules','foe_rules'):
                    seq = tuple(ordered(row) for row in seq)
                object.__setattr__(self,key,seq)
        object.__setattr__(self,'hit_offsets',tuple((i,k,ordered(v)) for i,k,v in self.hit_offsets))
        check(number(self.break_time)>=0 and number(self.break_mana)>=0,'어설트 시각·총량')
        if self.assault_start is not None:
            check(self.enemy!='multi3' and 0<=number(self.assault_start)<number(self.break_time),'어설트 구간')
        check(number(self.break_delay)>=0 and number(self.opening_time)>=0,'지급 지연')
        check(type(self.auto_wait) is tuple and all(number(x)>0 for x in self.auto_wait)
              and number(self.wait_scale)>0,'백 자동 대기')
        check(self.charge_rules in ('code','legacy') and self.ability_rounding in ('floor','nearest'),'충전 방식')
        check(type(self.berisa_charge_assist) is bool,'베리사 어시스트 충전')
        check(self.mil_growth is None or type(self.mil_growth) is int and 0<=self.mil_growth<=2,'밀티유 성장 단계')
        check(all(type(b) is bool for b in (self.fc_charge,self.assist_skills,self.direct_charge_scaled,self.mil_per_target,
                                            self.db_values,self.strict_time_triggers)),'충전 옵션')
        check(self.berisa_fc_timing in ('end','press') and self.stemia_rule in ('highest','injured')
              and self.gear_rules in ('reviewed','legacy') and self.clip_hits in ('db','none')
              and self.projectile_hits in ('now','launch','popup_all'),'s34 규칙 스위치')
        check(self.hit_mapping in ('s36','s35') and self.pursuit_count in ('hit','target','coef'),'s36 규칙 스위치')
        check(self.branch_rule in ('s38','s37','s36'),'s37 규칙 스위치')
        check(all(type(b) is bool for b in (self.db_coefficients,self.db_percent,self.db_targets)),'s39 규칙 스위치')
        from db_roster import NEW
        growth = tuple(ordered(row) for row in ordered(self.db_growth))
        check(len({r[0] for r in growth if r})==len(growth) and
              all(len(r)==3 and all(type(v) is int for v in r) and r[0] in NEW and
                  r[1] in (1,100) and 0<=r[2]<=9 for r in growth),'DB 성장 입력')
        object.__setattr__(self,'db_growth',growth)
        check(type(self.review43c) is bool and self.adds_move in ('advance','hold'),'s43d 규칙 스위치')
        check(all(type(b) is bool for b in (self.spatial,self.review43,self.join_awakenings,self.review42,self.all_characters,self.source_rounds,self.event_draws,self.paired_draws,self.heal_handover,self.ayame_clip)),'s41 규칙 스위치')
        check(type(self.damage_weapons) is bool and type(self.db_heals) is bool,'s40 규칙 스위치')
        check(self.combo_rule in ('b09','capped') and set(self.mil_diag)<={'trace','no_fc_time'}
              and number(self.stemia_flight)>=0,'s35 규칙 스위치')
        check(set(self.gear_off)<={'per_grant','per_notification','consume','assist','star'},'장비 하위 규칙')
        check(self.auto_model in ('profile','tick','event','empirical') and not (self.auto_wait and self.resolved_auto=='tick'),'AUTO 방식')
        check(number(self.auto_period)>0 and (self.auto_phase is None or
              0<=number(self.auto_phase)<number(self.auto_period)),'AUTO 주기·위상')
        check(all(number(t)>=0 for t in (self.preparation,self.transition_pause,self.front_pause,
                                         self.back_pause,self.assist_pause)),'정지·준비 길이')
        for lane,a,b,why in self.disabled:
            check(lane in ('front','back','assist','all') and 0<=number(a)<number(b) and bool(why),'버튼 차단')
        for slot,a,b in self.untargetable:
            check(type(slot) is int and 0<=slot<len(self.enemy_names) and 0<=number(a)<number(b),'대상 제외')
        check(self.motion_scope in ('row','linked','back','field'),'모션 검사 범위')
        check(len(dict(self.charger_first))==len(self.charger_first) and
              all(type(i) is int and number(t)>=0 for i,t in self.charger_first),'충전 시각')
        object.__setattr__(self,'back_changes',tuple((number(t),ordered(ids)) for t,ids in self.back_changes))
        check(all(t>=0 and 0<len(ids)<=4 and len(ids)==len(set(ids)) for t,ids in self.back_changes)
              and all(a[0]<b[0] for a,b in zip(self.back_changes,self.back_changes[1:])),'참가 교체')
        last = 0
        for start,stop,n in self.summons:
            check(last<=number(start)<number(stop) and type(n) is int and n>=1,'소환 시간·수')
            last = number(stop)
        if self.enemy=='boss_adds':
            check(bool(self.summons) and not self.wave and self.kills is None,'보스 소환 설정 충돌')
        check(not self.debuff_resist or len(self.debuff_resist)==len(self.enemy_names),'적별 약화 내성')
        check(all(0<=number(r)<=1 for r in self.debuff_resist),'약화 저항 확률')
        for r in self.resist:
            number(r)
        for t in self.heal_requests:
            check(number(t) >= 0, "회복 시각")
        check(len(set(self.highest)) == len(self.highest), "공격력 순서 중복")


@dataclass(frozen=True)
class Party:
    front: tuple
    back: tuple
    assist: tuple
    front_fc: tuple
    back_fc: tuple
    assist_fc: tuple
    front_crystal: str | None
    back_crystal: str
    owned_uniques: tuple
    healer: bool
    holders: tuple | None = None  # None=auto, ()=fixed and unequipped
    db_account: InitVar[object] = None

    @property
    def ids(self):
        return self.front + self.back + self.assist

    def __post_init__(self,db_account):
        if db_account is None:
            e = data()
        else:
            from profiles import eligibility
            e = eligibility(db_account)
        for key in ('front','back','assist','front_fc','back_fc','assist_fc','owned_uniques'):
            seq = ordered(getattr(self,key))
            if key != 'owned_uniques':
                check(all(type(i) is int and i in e.chars for i in seq), key)
            check(len(set(seq)) == len(seq), "중복 " + key)
            object.__setattr__(self,key,seq)
        check(len(set(self.ids)) == len(self.ids), "중복 멤버")
        check(any(len(self.front)==r['front'] and len(self.back)==r['back'] and
                  len(self.assist)<=r['assist'] for r in e.rules['formation']['layouts']), "편성 인원")
        check(not any(set(pair)<=set(self.ids) for pair in e.rules['formation']['incompatiblePairs']),
              "동시 편성 불가")
        check(type(self.healer) is bool, "회복 사용 여부")
        check(bool(self.front_fc)==(self.front_crystal is not None), "열풍 명시 필요")
        check(bool(self.assist_fc)==self.healer and self.back_fc and self.back_crystal, "회복/백 참가자")
        for lane, gem in self.gems().items():
            group = getattr(self,lane)
            check(all(e.chars[i]['position']==lane for i in group), lane)
            if gem is None:
                continue
            rule = e.rules['fc']['crystals'].get(gem)
            fc = getattr(self,lane+'_fc')
            check(rule and rule['slot']==lane and len(fc)<=rule['limit'], "크리스탈/정원")
            if db_account is None:
                check(all(i in group or (i==FLARE and i in self.assist) for i in fc), "참가 위치")
            else:
                from profiles import participants
                allowed = participants(db_account,self.ids,lane)
                check(all(i in allowed for i in fc), "참가 위치")
        if db_account is not None:
            from gear_runtime import canonical,items
            check(all(canonical(k) in items() for k in self.owned_uniques),"보유 장비")
            if self.holders is not None:
                object.__setattr__(self,'holders',tuple(tuple(x) for x in self.holders))
            return
        check(all(k in GEAR or k==DRESS for k in self.owned_uniques), "보유 장비")
        if self.holders is not None:
            pairs = tuple(ordered(x) for x in ordered(self.holders))
            unique = [name for name,_ in pairs if name!=BOOK and name not in DAMAGE_WEAPONS]
            check(len(unique)==len(set(unique)), "중복 장비")
            slots = set()
            for name,i in pairs:
                slot = (i,name==DRESS)
                check(name in self.owned_uniques and i in self.ids and wearable(name,i)
                      and slot not in slots, "장비 담당")
                slots.add(slot)
            object.__setattr__(self,'holders',pairs)

    def gems(self):
        return dict(front=self.front_crystal,back=self.back_crystal,
                    assist='회복' if self.healer else None)


# s34: archived/legacy comparison helpers keep every s34 rule switch at the s33 behaviour.
def s43c(s):
    return replace(s,review43c=False,adds_move='advance',timing16=frozenset())


def s43b(s):
    return replace(s,spatial=False,timing16=frozenset())


def s43(s):
    return replace(s,spatial=False,review43=False,timing16=frozenset())


def s42b(s):
    return replace(s,spatial=False,review43=False,join_awakenings=False,timing16=frozenset())


def s42(s):
    return replace(s,spatial=False,review43=False,join_awakenings=False,review42=False,timing16=frozenset())


def s41c(s):
    return replace(s,spatial=False,review43=False,join_awakenings=False,review42=False,all_characters=False,timing16=frozenset())


def s41b(s):
    return replace(s,spatial=False,review43=False,join_awakenings=False,review42=False,all_characters=False,source_rounds=False,timing16=frozenset())


def s41(s):
    return replace(s,spatial=False,review43=False,join_awakenings=False,review42=False,all_characters=False,source_rounds=False,event_draws=False,timing16=frozenset())


S40_RULES = dict(timing16=frozenset(),spatial=False,review43=False,join_awakenings=False,review42=False,all_characters=False,source_rounds=False,event_draws=False,paired_draws=False,heal_handover=False,ayame_clip=False)


def s40(s):
    return replace(s,**S40_RULES)


S39_RULES = dict(S40_RULES,damage_weapons=False,db_heals=False)


def s39(s):
    return replace(s,**S39_RULES)


S33_RULES = dict(S39_RULES,mil_growth=0,mil_per_target=False,berisa_charge_assist=False,berisa_fc_timing='press',
                 db_values=False,stemia_rule='injured',strict_time_triggers=False,gear_rules='legacy',
                 clip_hits='none',projectile_hits='popup_all',stemia_landing=False,gear_hit_delay=False,
                 combo_rule='capped',hit_mapping='s35',crit_check_gear=False,kill_attribution=False,
                 heal_source_filter=False,combo_permille=False,branch_rule='s36',db_coefficients=False,
                 db_percent=False,db_targets=False)
# s39: the s38 behaviour of the switches added in s39.
S38_RULES = dict(S39_RULES,db_percent=False,db_targets=False)
# s38: the s37 behaviour of the switches changed or added in s38.
S37_RULES = dict(S38_RULES,branch_rule='s37',db_coefficients=False)


def s38(s):
    """s39 comparison: DB coefficients applied as % numbers and FC-text targets (the s38 code)."""
    return replace(s,**S38_RULES)
# s37: the s36 behaviour of the switch added in s37.
S36_RULES = dict(S37_RULES,branch_rule='s36')


def s37(s):
    """s38 comparison: the s37 branch choice and no DB coefficient fallback."""
    return replace(s,**S37_RULES)
# s36: the s35 behaviour of the switches changed or added in s36 (re-review fixes).
S35_RULES = dict(S36_RULES,projectile_hits='now',hit_mapping='s35',crit_check_gear=False,kill_attribution=False,
                 heal_source_filter=False,combo_permille=False)


def s36(s):
    """s37 comparison: the s36 branch handling."""
    return replace(s,**S36_RULES)
# s35: the s34 behaviour of the switches added in s35 (review fixes).
S34_RULES = dict(S35_RULES,projectile_hits='popup_all',stemia_landing=False,gear_hit_delay=False,combo_rule='capped')


def s35(s):
    """s36 comparison: the s35 defaults (re-review fixes off). Locked-slot and test fixes stay."""
    return replace(s,**S35_RULES)


def s34(s):
    """s35 comparison: the s34 defaults (review fixes off)."""
    return replace(s,**S34_RULES)


def s33(s):
    """s34 comparison: every s34 rule switch back at the s33 behaviour."""
    return replace(s,**S33_RULES)


def s16(s):
    return replace(s,**S33_RULES,legacy_s16=True,assist_skills=True,cast_seconds=2.5,void_policy='strongest',natural='video',berisa_late=True,
                   resist_assault=True,break_mana=4,miasma=0)


def s13(s):
    return replace(s,**dict(S33_RULES,mil_growth=0),legacy_s16=True,cast_seconds=2.5,charge_rules='legacy',fc_charge=False,
                   direct_charge_scaled=False,assist_skills=False,motion_scope='linked',auto_model='tick',auto_wait=())



def wearable(name,i):
    e = data()
    if name in DAMAGE_WEAPONS:
        return e.chars[i]['weapon_type_id']==DAMAGE_WEAPONS[name]['job']
    if name==DRESS:
        return e.chars[i]['armor_type_id']==e.rules['equipment']['dress']['typeId']
    catalog = e.data['equipmentCatalog'].get(str(GEAR[name]['family']))
    # The site omits some estimate-only families (e.g. pickaxe 804).
    if catalog:
        return e.chars[i]['weapon_type_id']==catalog['typeId']
    return any(e.template(j).weapon['name']==name and
               c['weapon_type_id']==e.chars[i]['weapon_type_id'] for j,c in e.chars.items())


@lru_cache(None)
def gates(i):
    from db_roster import NEW
    if i in NEW:
        return (("충격",5,True),)
    return tuple(g for c in model.clauses(data().template(i).chain) if (g:=model.gate(c)))


def equipment(p,s):
    check((s.equipment=='auto') == (p.holders is None), "자동/고정 담당 혼용")
    if p.holders is not None:
        assigned = {}
        for name,i in p.holders:
            if name in DAMAGE_WEAPONS and not s.damage_weapons:
                continue
            assigned.setdefault(name,i)  # first grimoire executes the party-unique enchantment
        return assigned
    e = data()
    fc = p.front_fc+p.back_fc+p.assist_fc
    assigned = {}
    shock = {i for i in fc if e.template(i).x['crest']=='충격'}
    rules = e.rules['equipment']
    for name in sorted(p.owned_uniques, key=lambda n:(n!=DEEP,n)):
        if name in DAMAGE_WEAPONS and not s.damage_weapons:
            continue
        if (name==BOW and not shock.intersection(p.back)) or (name==DRESS and not shock):
            continue
        candidates = [i for i in p.ids if wearable(name,i)]
        if name!=DRESS:
            g = GEAR[name]
            if g['trigger']=='grant':
                # A matching grant must be possible on the wearer. Assist slots are
                # outside ordinary field grants and do not build crests passively.
                candidates = [i for i in candidates if e.template(i).x['crest']==g['crest']
                              and (i not in p.assist or s.allies_include_assist or s.assist_skills)]
                # A benched wearer with +1 on its occasional self cast alone
                # has no demonstrated path to 10 in the reference fights.
                if name=='漆黒のツルハシ' and not s.allies_include_assist:
                    candidates = [i for i in candidates if i not in p.assist or i in fc
                                  or dict(s.initial_crests).get(i,0)>=g['need']-1]
            if g['trigger']=='kill':
                lane = p.front if g['target']=='프론트' else p.back
                if s.enemy=='boss1' or not any(i in fc and e.template(i).x['crest']==g['element'] for i in lane):
                    continue
            if g['trigger']=='start' and not any(e.template(i).x['crest']==g['element'] for i in p.front+p.back):
                continue
        if name==DRESS:
            order = rules['dress']['priority']
            candidates = [i for i in candidates if i in p.assist and (i in order or i not in fc)]
        else:
            candidates = [i for i in candidates if i not in assigned.values()]
            order = []
            if name==BOW:
                order = rules['bow']['supportIds']
            elif name==DEEP:
                order = [1300008,1300035,1300003,1200017,1200008]
                candidates = [i for i in candidates if i in order]
            elif name in DAMAGE_WEAPONS:
                order = [i for i in fc+p.front+p.back if i in candidates]
            else:
                candidates = [i for i in candidates if e.template(i).weapon['name']==name]
            if GEAR[name]['trigger']=='consume':
                candidates = [i for i in candidates if i in fc and any(g[2] and g[0]==GEAR[name]['crest'] for g in gates(i))]
        def priority(i):
            dealer = e.template(i).x['role'] in model.DEALER_ROLES
            section = 'P' if p.back_crystal=='붕괴' else 'S'
            ranks = [t['rank'] for t in e.chars[i]['tags'] if t.get('section') in (section,'A','F')]
            rank = min(ranks,default=len(e.chars))
            return (order.index(i) if i in order else len(order),dealer,
                    -rank if name==BOW and dealer else rank,i)
        if candidates:
            assigned[name] = min(candidates,key=priority)
    return assigned


def samples():
    """Versioned migration only. No implicit FC defaults in the public input."""
    result = {}
    for row in frozen():
        q = row['input']
        # v0's ownedUniques filter only covers the three tracked weapons.
        implicit = {data().template(i).weapon['name'] for lane in ('front','back','assist')
                    for i in q[lane]} - old.ALL
        owned = tuple(sorted(implicit.union(q['ownedUniques'])))
        result[q['key']] = Party(q['front'],q['back'],q['assist'],q['frontFC'],q['backFC'],
            q['assistFC'],q['frontCrystal'],q['crystal'],owned,bool(q['assistFC']))
    return result


def variants():
    guide = samples()['guideP']
    core = guide.back_fc[1:]+(BERISA,)
    return {'guideP 4번':replace(guide,back=core+guide.back[4:],back_fc=core),
            'guideP 열풍 해제':replace(guide,front_fc=(),front_crystal=None)}
