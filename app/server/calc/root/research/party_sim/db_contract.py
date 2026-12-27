"""ON-only input boundary and phase events. No access to the legacy character templates."""
from decimal import Decimal as D
from functools import lru_cache
from types import MappingProxyType

from effect_ir import PASSION,IMPACT
from inputs import number
from profiles import require,rows,Unsupported


@lru_cache(None)
def loadouts():
    out,by_type = {},{}
    weapon = {int(r['character_id']):r['weapon_type'] for r in rows('character')}
    data = tuple(rows('loadout'))
    # The table has one attack value per weapon type. A member without a row of his own takes the one of his type.
    for r in data:
        if r['weapon_attack'] and r['equipment_crit']:
            values = r['weapon_attack'],r['equipment_crit']
            require(by_type.setdefault(weapon[int(r['character_id'])],values)==values,'weapon attack per type',r['character_id'])
    for r in data:
        i = int(r['character_id'])
        if not r['weapon_attack'] and weapon[i] in by_type:
            r = dict(r,status='assumption: values of the weapon type')
            r['weapon_attack'],r['equipment_crit'] = by_type[weapon[i]]
        require(i not in out,'duplicate loadout',i)
        if r['weapon_attack'] and r['equipment_crit']:
            out[i] = (int(r['weapon_attack']),int(D(r['equipment_crit'])*1000),
                      r['profile'],r['source'],r['status'])
    return MappingProxyType(out)


def actor_values(p,values,label):
    try:
        result = dict(values)
        require(len(result)==len(values) and all(type(i) is int and i in p.ids and number(v)>=0
                                                for i,v in values),label)
        return result
    except (ValueError,TypeError) as e:
        raise Unsupported(('actor input',label)) from e


@lru_cache(None)
def main_stat():
    """member -> mean of the main stat of his weapon type above the minimum of loadout.csv."""
    extra = {r['job']:int(r['value']) for r in rows('db_gear2') if r['code']=='atk'}
    return MappingProxyType({int(r['character_id']):extra[r['weapon_type']] for r in rows('character')})


@lru_cache(2048)
def equipment(ids,mode,crit,weapons,gear2=False):
    """Hash and execute the same per-member numbers, including explicit zero."""
    by_id = dict(weapons)
    custom = crit is not None
    records = []
    for i in ids:
        row = loadouts().get(i) if mode=='auto' else None
        if row:
            atk,rate,profile,source,grade = row
            reason = f'loadout.csv / {profile} / {grade} / {source}'
            status = 'assumption'
            if gear2:
                atk += main_stat()[i]
                rate = 0                              # the +10 % for everybody stood for the options
                reason += ' / gear2'
        elif mode=='auto':
            atk,rate,status,reason = 0,0,'unsupported','missing auto loadout / unequipped diagnostic'
        else:
            atk,rate,status,reason = 0,0,'explicit','fixed / unequipped'
        if i in by_id:
            atk = by_id[i]
            reason += ' / Options.weapons'
        if custom:
            rate = int(number(crit)*1000)
            reason += ' / Scenario.equipment_crit'
        if custom and i in by_id:
            status,reason = 'explicit','Options.weapons / Scenario.equipment_crit'
        records.append((i,atk,rate,status,reason))
    return tuple(records),MappingProxyType({i:(atk,rate) for i,atk,rate,_,_ in records})


def normal_delays(interval,wait,b,extra):
    """Ledger §13. Freeze both timers at action end, including a successful combo."""
    factor = D(max(0,1000+b[131]-b[130]))/1000
    return wait*factor,(wait if extra else max(interval,wait))*factor


# Read by the legacy engine only. DB clips own these coefficients and targets.
LEGACY_OPTIONS = ('ordinary','pursuit','cannon_interval','cannon_power','heal','heal_threshold','idle_heal',
                  'stemia_proc','area_back','stack_collapse','hit_roll')


# Battle seconds between scene entry, where ability and equipment timers start, and 6:00 on the clock, with the walk
# to the boss skipped. 혜성 is measured (video 1), the others move it by the length of their appearance (appearance
# timeline ends). None is the synthetic stage: the mean. system_verified/start_phase/REVIEW_RESPONSE_KO.md.
PRE_BATTLE = {'빙하':D('19.77'),'기아':D('16.93'),'천사':D('16.73'),'연옥':D('20.58'),'혜성':D('14.25'),
              '복음':D('17.94'),None:D('17.7')}


PRE_BATTLE_MAX = 30


def pre_battle(s,pattern):
    p = PRE_BATTLE[pattern] if s.db_pre_battle is None else number(s.db_pre_battle)
    p += number(s.db_pre_battle_shift)
    require(p>=0,'negative pre-battle time',p)
    # Longer ability timers (30 s: 1300035, 1200008) would look for the nearest enemy before the boss has a place.
    require(pattern is None or p<=PRE_BATTLE_MAX,'pre-battle time above 30 s is not supported',p)
    return p


# Enemy ATK of the main cards: the pressure of the recorded fights scaled to the builder party (s6/k_scale.csv).
INCOMING = (81993,90192,19459,0)


def enemy_attack(s,pattern):
    """(boss ATK P1, P2, add ATK, mode) of this fight, () = the 2% front trial."""
    if s.db_incoming is None:
        return INCOMING if pattern else ()
    require(pattern or not s.db_incoming,'db_incoming needs an SP46 pattern')
    return s.db_incoming


def end_window(s,pattern):
    """First and last possible end of the fight. Synthetic waves have no window."""
    x = number(s.db_end_window) if pattern else 0
    return number(s.seconds)*(1-x),number(s.seconds)*(1+x)


# Scenario fields that an ON boss fight really applies. Written by hand from the S6D audit (s6/audit_rules.csv,
# honourd.csv, fieldsd_on.csv): each one was changed and the fight changed the way its rule says. Compare with a
# normalised Scenario (timing='asset' fills assist_skills). Being read is not enough to be listed.
HONOURED = (
    'seconds','mode','speed','timing','miasma','start_mana','tick','first_tick','new_stage_on_tick',
    'cooldown','auto_period','auto_phase','block_rule','positioning','unable','wind_auto','front_first',
    'front_per_back','press_at_end','finish_cutin','fc_charge','charge_tick','time_gain','damage_ratio',
    'equipment','equipment_crit','damage_weapons','defense','weak','damage_roll','procs','front_hits',
    'assist_skills','absences','fallen','initial_crests','adds_move','review43c',
    'db_humena_dodge','db_nina_dodge','db_vespera_shock','db_vespera_crit','db_vespera_staff',
    'db_update_hz','db_entry_cleanse','db_enemy_traits','db_assist_bonus','db_break_mana',
    'db_building','db_armor','db_rank','db_pre_battle','db_pre_battle_shift','db_orb_delay',
    'db_boss_buffs','db_incoming','db_standing','db_heal_follow','db_end_window','db_fc_place','boss_tab','tab_strength','tab_hand','tab_walk','late_death','kill_mana','jam','gear2','main_group','main_heart','add_seat','boss_level','cast_safe','armour','hit_rules','bond','heal_atk','crest_stats','burn_hurt','foe_rules','aim_rules')

# Every other field, by reason. A boss fight either rejects it or runs as if it were at its default.
_NOT_HONOURED = {
    'identity of the run, not a rule':
        'db_effects profile_ref',
    'rejected: OFF input, ON uses db_rank':
        'rank',
    'rejected in ON':
        'level def_up resist debuff_resist void_policy normal_motion combo_caps damage intervals efficiency '
        'back_changes gear_off heal_requests highest replacements assault_start kills spatial paired_draws '
        'event_draws source_rounds time_stop video_max_abilities db_growth legacy_s16 legacy_solo solo_seconds '
        'chain_seconds first_attack auto_wait db_ore',
    'synthetic waves only, a boss pattern owns its enemies':
        'enemy summons wave kill_chance enemy_drops drop_delay break_time synthetic_ep',
    'partial: only the value 9 is read, flat and video are not':
        'natural',
    'partial: only tick or not tick is read':
        'auto_model',
    'partial: only the automatic equipment assignment reads it, no ally filter does':
        'allies_include_assist',
    'partial: works for the owner in unit tests, no effect seen in a builder card':
        'initial_blue',
    'the profile and clip data own this value':
        'periodic_level periodic_at_zero opening opening_time charger_first direct_charge_scaled charge_rules '
        'ability_rounding crest_discount recorded_slots mil_growth mil_per_target berisa_charge_on_any '
        'berisa_charge_assist berisa_fc_timing berisa_late bungkoe_layers stemia_rule stemia_landing stemia_flight '
        'combo_rule combo_permille mil_full_hp_excluded red_extra extra_requires_ten free_front_refund '
        'ordinary_profile pattern_advance motion weapon_motion chain_flow_seconds timing16 cast_seconds '
        'include_action_start clip_hits projectile_hits hit_mapping hit_delay hit_offsets branch_rule '
        'pursuit_count gear_rules gear_hit_delay crit_check_gear kill_attribution heal_source_filter',
    'OFF implementation switch without a counterpart':
        'legacy_ordinary legacy_finish db_values db_coefficients db_percent db_targets db_heals all_characters '
        'join_awakenings review42 review43 heal_handover ayame_clip strict_time_triggers',
    'OFF diagnostic input without a counterpart':
        'loss specials dead_skill_blocks crystal_gap debuff_first attack_buff overrides extra_actions disabled '
        'untargetable proc_events target_offset reselect_min mil_diag lock include_end chain_tail_blocks '
        'charge_during_motion fc_before_cast shared_cooldown resist_assault break_delay break_mana motion_scope',
    'archived pause model, the asset clock replaces it':
        'back_pause front_pause assist_pause transition_pause preparation wait_scale'}
IGNORED = tuple((name,reason) for reason,names in _NOT_HONOURED.items() for name in names.split())


def validate(p,s,opt,pattern):
    slots = 1+max(24,14+int(s.seconds//20)) if pattern else len(s.enemy_names)
    require(not s.weak or len(s.weak)==slots and all(type(x) is bool for x in s.weak),
            'weak requires one bool per enemy slot',slots)
    require(not s.resist,'resist unsupported under db_effects')
    require(opt.content==1,'content != 1 unsupported under db_effects')
    require(not s.def_up,'def_up unsupported under db_effects',s.def_up)
    require(s.void_policy=='higher','void_policy must be higher under db_effects',s.void_policy)
    for field in LEGACY_OPTIONS:
        require(getattr(opt,field)==type(opt).__dataclass_fields__[field].default,
                'Options override unsupported under db_effects',field,getattr(opt,field))
    require(s.indexed_rounds,'ON requires paired_draws/event_draws/source_rounds')
    require(not (pattern and s.assault_start is not None),'SP46 owns its phase clock')
    for field in ('damage','intervals','efficiency','normal_motion','combo_caps',
                  'back_changes','gear_off','heal_requests','highest'):
        require(not getattr(s,field),'unsupported scenario input',field)
    require(not s.replacements or (not pattern and s.enemy=='boss_adds'),'replacement conflict')
    require(s.wave is None or (not pattern and s.enemy=='multi3' and s.kills is None),'wave conflict')
    require(not opt.buffs and not opt.enemy_hp and opt.book_owner is None,'unsupported combat overrides')
    actor_values(p,opt.weapons,'weapons')
    for i,v in actor_values(p,opt.hp,'hp').items():
        require(number(v)<=1,'hp',i)
    for i,n in actor_values(p,s.initial_crests,'initial_crests').items():
        require(type(n) is int and n<=20,'initial crest',i)
    for i,a,b in s.absences+s.fallen:
        require(i in p.ids and 0<=number(a)<number(b),'absence',i)
    return equipment(p.ids,s.equipment,s.equipment_crit,tuple((i,v) for i,v in opt.weapons),s.gear2)


class StateEvents:
    def init_state(self):
        c = self.channels
        for i,v in self.opt.hp:
            c.set_hp(i,number(v),1)
        for i,n in self.s.initial_crests:
            k = c.profiles[i].crest
            require(k in (2,3),'no crest type',i)
            if n and c.hp[i]:
                c.change(i,PASSION if k==2 else IMPACT,n)
                self.m[i].held = n
        # One recomputation per boundary merges overlapping death and absence intervals.
        self.windows = tuple((i,number(a),number(b)) for i,a,b in self.s.absences+self.s.fallen)
        for i,t in sorted({(i,t) for i,a,b in self.windows for t in (a,b)}):
            if t:
                self.at(t,-2,self.sync_presence,i)
            else:
                c.present.discard(i)
        c.refresh()
        if self.s.assault_start is not None:
            self.at(self.s.assault_start,-1,self.assault,True)
            self.at(self.s.break_time,-1,self.assault,False)

    def sync_presence(self,i):
        c = self.channels
        alive = bool(c.hp[i]) and not any(j==i and a<=self.now<b for j,a,b in self.windows)
        if alive!=(i in c.present):
            (c.present.add if alive else c.present.discard)(i)
            c.refresh()
            self.presence_changed(i,alive)

    def presence_changed(self,i,present):
        pass

    def phase_flags(self,flags,cleanse=False):
        body = self.enemies[0]
        body.flags = flags
        if cleanse:
            body.cleanse(self.now)
        self.note('landing_flags',flags=flags,cleanse=cleanse)

    def assault(self,enter):
        self.phase_flags(28 if enter else 0,enter)

    def enter_line_three(self):
        # PhaseController drains the phase queue on update, not from a hit.
        # There is no general skill/FC gate on the disaster path.
        if self.entry_time is not None:
            return
        self.entry_time = self.now
        self.enemy_hp[0] = self.cfg.line
        if self.s.db_entry_cleanse:
            self.enemies[0].cleanse(self.now)
        self.note('assault_entry',cleanse=self.s.db_entry_cleanse)

    def hide(self,kind):
        super().hide(kind)
        if self.cfg.reactions:
            self.phase_flags(29)

    def resume_boss(self):
        super().resume_boss()
        if self.cfg.reactions:
            self.phase_flags(0)
