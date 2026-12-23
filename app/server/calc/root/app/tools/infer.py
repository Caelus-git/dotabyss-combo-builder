"""무돌 레벨 1 설명을 경로별로 읽는다. 조건과 잠금은 태그와 독립적으로 보존한다."""
import re


def sources(c):
    for key, path in [('action', '스킬'), ('force_chain', 'FC')]:
        body = c['skills'][key]['master']['description_template']
        if not isinstance(body, str):
            raise ValueError(f"{c['id']} {path} 설명 누락")
        yield path, body.strip(), [], []
    if not isinstance(c['abilities'], list):
        raise ValueError('어빌리티 형식 오류')
    for i, a in enumerate(c['abilities'], 1):
        tiers = a['details_by_awakening_tier']
        req = []
        for r in a['release_requirements']:
            start, rule = r['ability_level_from'], r['requirement']
            if type(start) is not int or not isinstance(rule['type'], str) or type(rule['value']) is not int:
                raise ValueError('해금 조건 형식 오류')
            req.append(dict(level=start, type=rule['type'], value=rule['value']))
        levels = [v['description'] for v in tiers.get('0', []) if v['level'] == 1]
        if len(levels) != 1 or not isinstance(levels[0], str):
            raise ValueError(f"{c['id']} 어빌리티 {i} 무돌 첫 레벨 확인 필요")
        yield f'어빌리티 {i}', levels[0].strip(), [r for r in req if r['level'] <= 1], req


def target_of(s, previous):
    if '味方フロント・バック' in s:
        return '전투'
    if '味方フロント' in s:
        return '프론트'
    if '味方バック' in s:
        return '백'
    if '味方' in s and not re.search('味方.*発動時、.*自身', s):
        return '아군'
    if re.search('自身に|自身の(?!前方|最大HP【)', s):
        return '자신'
    if '敵' in s:
        return '적'
    return previous


def infer(c, pos):
    features, evidence = [], []
    for path, body, lock, requirements in sources(c):
        ev = len(evidence)
        evidence.append(dict(path=path, text=body, lock=lock, requirements=requirements))
        if not body or body in ('なし', 'データ未設計'):
            continue
        skill = path in ('스킬', 'FC')
        target = '미확인'
        attr = ''
        # 수치 괄호 안의 구분자는 원문 그대로 둔다.
        parts = re.split(r'\s*/\s*(?=[ぁ-んァ-ン一-龯]|【\d+HIT)|\n(?=【発動条件】|フロント：|バック：|アシスト：)', body)
        for idx, part in enumerate(parts):
            target = target_of(part, target)
            if '味方' in part or '自身に' in part:
                attr = ('정열' if '火・水・土' in part else '충격' if '光・闇・無' in part
                        else '물' if '水属性' in part else '')
            scope = ('주변 범위' if '範囲内' in part else '무작위 1명' if 'ランダム1体' in part
                     else '1명' if '1体' in part else '전체' if '全体' in part else '개별')
            conditions = re.findall(r'(?:情熱|衝撃|満腹度)[がを]\d+(?:消費|以上)|\d+秒に1回|[^、\n]{1,45}(?:とき|時、|状態の敵|確率|成功率|を除く)', part)
            if '【発動条件】' in part:
                conditions.append(part.split('【発動条件】')[1].split('【効果】')[0].strip())
            if 'バトル開始' in part:
                conditions.append('개막')
            if 'フォースチェイン参加' in body:
                conditions.append('FC 참가')
            if path == 'FC':
                conditions.append('FC 경로')
            if '満腹度' in body:
                conditions.append('포만도 5 이상, 5 소비')
            def add(kind, who=None, area=None, direction='부여', label=None):
                dest = who or target
                features.append(dict(kind=kind, target=dest, scope=area or scope, attr=attr,
                                     direction=direction, path=path, lock=lock, evidence=ev,
                                     condition=conditions, fragment=part, effect=label or kind,
                                     front_only_support=dest == '프론트',
                                     conditional=bool(any(x not in ('FC 경로','FC 참가') for x in conditions)
                                                      or '成功率' in part or '確率' in part)))
            if skill and 'ダメージ' in body and idx == 0:
                if re.search('範囲内(?:にいる|の)敵全体', body):
                    add('범위딜', '적', '범위')
                elif '敵全体に' in body and 'HIT' in body:
                    add('전체공격', '적', '전체')
                elif re.search('敵1体|敵単体', body) and 'HIT' in body:
                    add('단일딜', '적', '1명')
            if '回復' in part and 'マナ' not in part and '味方' in part and '蘇生' not in part:
                main = pos == '백' and path == '스킬' and 'HIT' not in body
                add('힐러' if main else '회복 보조', label='대체 회복' if '対象がいない' in part else '회복')
            for key, name in [('蘇生','소생'), ('状態異常を解除','해제'), ('炎上状態を解除','염상 해제'),
                              ('防御力DOWN','방어력 감소'), ('攻撃力DOWN','공격력 감소'),
                              ('被ダメージUP','받는 피해 증가'), ('召喚','소환'), ('ノックバック','넉백')]:
                if key in part and '効果時間が' not in part:
                    add(name, '적' if '감소' in name or '증가' in name else None,
                        direction='해제' if '해제' in name else '부여')
            for key, name in [('喪失','상실'),('麻痺','마비'),('魅了','매료'),('凍結','빙결'),('石化','석화'),('炎上','염상')]:
                if key+'耐性DOWN' in part:
                    add(name+' 내성 감소','적',direction='내성 감소')
                elif key+'耐性' in part:
                    add(name+' 내성', '회복 대상' if '対象に' in part else target, direction='내성')
                elif key+'【' in part:
                    add(name,'적')
            if '衝撃を' in part and re.search('衝撃を[0-9]+消費', part):
                add('충격 소비','자신',direction='소비')
            if re.search('紋章：(衝撃|情熱)を【', part) and '付与' in part:
                add('문장수급', label='충격 부여' if '衝撃を【' in part else '정열 부여')
            if 'マナを' in part:
                add('마나충전' if re.search('秒に1回、?マナを', part) and not skill else
                    '마나환급' if path == 'FC' else '개막 마나' if '開始' in part else '마나 보조','아군')
            if 'ブルースター' in part and '発動マナ-3' in part:
                add('프론트 비용 절감','프론트')
            if target in ('프론트','백','전투','아군') and '自身のスキル' not in part:
                for pattern, label in [('攻撃力(?:UP|が【)','공격력'),('会心率(?:UP|が【)','회심률'),
                        ('会心ダメージ(?:倍率)?UP','회심 피해'),('与ダメージUP','피해'),
                        ('スキルを【|スキルチャージ効率UP','스킬 차지'),('連撃率UP','연격률'),
                        ('防御力UP|バリア【','방어')]:
                    if re.search(pattern, part) and 'から強化効果を受けた' not in part:
                        add('방어 보조' if label == '방어' else '화력 지원',label=label)
            if pos == '프론트':
                for pattern, kind in [
                    (r'自身に(?:自身の)?最大HP.*回復|自身のHPを.*回復|自身に与えたダメージ.*回復','자힐'),
                    ('回避率(?:UP|が)','회피'),('自身に挑発','도발'),
                    ('(?:自身に|味方フロント全体に).*バリア','배리어'),
                    ('(?:自身の|^)最大HPが','최대 HP'),('自身に防御力UP|自身の防御力が','방어력')]:
                    if re.search(pattern, part):
                        add('생존','자신',label=kind)
    section = {'프론트':'F','백':'P' if c['raw'][25] == 2 else 'S','어시스트':'A'}[pos]
    tags = [dict(section=section, role=f['kind'], rank=None, source='data', confidence='D',
                 feature=i) for i,f in enumerate(features)]
    if pos == '프론트':
        live = {f['effect'] for f in features if f['kind']=='생존' and f['path']!='FC' and not f['lock']}
        tags.append(dict(section=section,role='단독 생존',rank=None,source='data' if live else 'none',
                         confidence='D' if len(live)>1 else 'D−' if live else 'U'))
    if pos == '백' and not any(f['kind'] in ('단일딜','범위딜','전체공격') and f['path']=='스킬'
                             for f in features):
        tags.append(dict(section=section,role='일반 딜',rank=None,source='none',confidence='U'))
    if pos == '백' and any(f['front_only_support'] and f['kind']=='화력 지원' for f in features):
        tags.append(dict(section=section,role='프론트 효과의 백 화력 지원',rank=None,source='data',confidence='D−'))
    if not tags:
        tags.append(dict(section=section,role='미확인',rank=None,source='none',confidence='U'))
    return dict(features=features, evidence=evidence, tags=tags)
