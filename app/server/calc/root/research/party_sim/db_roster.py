"""s42. Read missing J profiles and level-dependent parameters directly from char_db."""
from collections import Counter
from functools import lru_cache
import json
from types import SimpleNamespace

import chardb

CHI, KAT, FORT, MAG, FAR = 1300067,1300068,1300055,1300019,1300061
NEW = (CHI,KAT)
SPECIAL = (*NEW,FORT,MAG,FAR)


def selected(file,units=NEW):
    for row in chardb._rows(file+'.csv'):
        if int(row['character_id'] or 0) in units:
            if row['status'] not in chardb.ALLOWED:
                raise ValueError((file,row['character_id'],row['status']))
            yield row


@lru_cache(None)
def profiles():
    chars = {int(r['character_id']):r for r in selected('character')}
    growth = {(int(r['character_id']),int(r['level']),int(r['stage'])):r for r in selected('growth')}
    abilities = {(r['ability_id'],int(r['awakening'])):r for r in selected('ability_level') if r['level']=='7'}
    actions = {(int(r['character_id']),r['kind']):r['description'] for r in selected('action')}
    return chars,growth,abilities,actions


@lru_cache(None)
def template(i,level=100,stage=0):
    chars,growth,abilities,actions = profiles()
    c,g = chars[i],growth[i,level,stage]
    tiers = json.loads(g['ability_tiers'])
    slots = []
    for aid,tier in sorted(tiers.items()):
        a = abilities[aid,tier]
        slots.append(dict(id=int(aid),number=int(aid[-1]),tier=tier,level=7,source='ability',
                          text=a['description'],extra=a['awakening_description']))
    stats = dict(level=level,attack=int(g['atk']),defence=int(g['defence']),hp=int(g['max_hp']),
                 crit=int(c['crit_permille'])/1000,critDamage=int(c['crit_damage_permille'])/1000,
                 weaponType=int(c['weapon_type']),combo=int(c['combo_raw'])/1000,
                 dodge=int(c['dodge_permille'])/1000)
    action,chain = actions[i,'20'],actions[i,'30']
    assert c['element']=='1' and c['crest_type']=='3'
    x = dict(id=i,stats=stats,basis=dict(stage=stage,skillLevel=int(g['skill_level']),abilityTiers=tiers,
             unionTypeId=int(c['union_type'])),abilityLevels=slots,attack=None,fcChanges=[],mana=[],
             element='無',crest='충격',role='서포터',skillCharge=chardb.gauge_limit(i),
             descriptions=dict(action=[action],force_chain=[chain]),crestSupply=dict(self=[],ally=[]))
    return SimpleNamespace(x=x,stats=stats,action=action,chain=chain,book=False,delay=0,trance=0,
                           buffs=Counter(),personal={},weapon={'name':''},dodge=stats['dodge'],
                           abilities=' / '.join(a['text'] for a in slots))


def supplement(e):
    for i,c in profiles()[0].items():
        if i in e.chars:
            continue
        lane = {'2':'back','3':'assist'}[c['row']]
        e.chars[i] = dict(id=i,name=c['name_ja'],name_ja=c['name_ja'],position=lane,
                          weapon_type_id=int(c['weapon_type']),armor_type_id=int(c['armor_type']),
                          roles=['서포터','마나충전'] if i==CHI else ['서포터'],tags=[],element='無',crest='충격',chain_waits=int(c['chain_waits']))
        e.windows[i] = dict(fcScore=template(i))
    return e


@lru_cache(None)
def effects():
    values = {}
    for r in selected('ability_effect',SPECIAL):
        if r['kind']!='Effect' or r['level']!='7':
            continue
        key = int(r['effect_id'])
        if key in (20307,20309,20319,20321):
            key = (key,int(r['awakening']))
        elif r['awakening']!='0':
            continue
        payload = json.loads(r['level_payload'])
        refs = {v['rid']:v['data'] for v in json.loads(r['managed_refs'] or '[]')}
        for row in payload.get('_buffs',[]):
            values[key,row['buffType']] = refs[row['parameterReference']['rid']]
        values[key] = payload
    return values


def rate(key,kind):
    return effects()[key,kind]['value']/1000


@lru_cache(None)
def skill_rates():
    return {(int(a['skill_id']),int(a['skill_level']),a['effect_key']):float(a['value'])
            for a in selected('effect',SPECIAL) if a['value'] and not a['effect_key'].startswith('SUM.')}


@lru_cache(None)
def special_clips():
    return {a['owner']:a for a in selected('clip',SPECIAL) if '/ctx' in a['owner']}


def clip(owner,level,field):
    return json.loads(special_clips()[owner]['levels'])['level'+str(level)][field]
