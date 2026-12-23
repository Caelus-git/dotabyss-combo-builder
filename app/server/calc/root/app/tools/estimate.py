"""소속·모집 구분별 성장 기준으로 가이드와 독립적인 추정 점수를 계산한다."""

from collections import Counter, defaultdict
from copy import copy
from contextlib import contextmanager
from decimal import Decimal
from math import floor
from hashlib import sha256
from html import unescape
from itertools import combinations
from math import isclose, isfinite, sqrt
import re
import sys
import json
from pathlib import Path
import csv

sys.dont_write_bytecode = True
import infer
from dc_root import DC_ROOT, PROJECT


DAMAGE_ROLES = {"단일딜", "범위딜", "전체공격"}
DEALER_ROLES = DAMAGE_ROLES | {"딜포터", "딜탱"}
POWER_BUFFS = {"공격력", "회심률", "회심 피해", "피해"}
HEAL_ROLES = {"힐러", "보조 힐러"}
TANK_ROLES = {"퓨어탱", "탱커", "섭탱", "조건부", "탱포터", "딜탱"}
SUPPORT_ROLES = {"버퍼", "딜포터", "서포터", "디버퍼", "토템", "공격력 감소", "방어력 감소",
                 "문장수급", "프론트 지원", "프론트+백 혼합운용", "탱포터", "공격력 보조"}
ALLY = {"아군", "프론트", "백", "전투", "어시스트"}
BUFFS = {
    "공격력": r"攻撃力", "회심률": r"会心率", "회심 피해": r"会心ダメージ(?:倍率)?",
    "피해": r"(?<!被)(?:スキル(?:で)?与(?:える)?|スキル(?:による)?|与(?:える)?)ダメージ",
    "연격률": r"連撃率", "스킬 차지": r"スキルチャージ効率",
    "방어력": r"防御力", "최대 HP": r"最大HP", "회피": r"回避率",
    "받는 피해 감소": r"被ダメージDOWN",
}
DEBUFFS = {"방어력 감소": "防御力DOWN", "공격력 감소": "攻撃力DOWN", "받는 피해 증가": "被ダメージUP"}
NUMBER = r"\d+(?:\.\d+)?"
PLACEHOLDER = r"\{\[([^\]]+)\](?:秒)?\}"
TOTAL = re.compile(r"(\d+)HIT\s*/\s*合計\s*(?:" + PLACEHOLDER + r"|(" + NUMBER + r")%)】(?:の|分散)?ダメージ")
CLAUSE = re.compile(r"【(?:発動条件|条件|効果)】|【[^】]*】|（[^）]*）|[^/\n。／【（]+|[【（]|[/\n。／]")
FC = re.compile(r"フォースチェイン(?:に)?参加|チェインスキル(?:の)?発動|フォースチェイン(?:の)?発動")
WEAPON_GUIDE = "유니크_레어_장비_79종_20261117_Tier4_Tier5기본수치_수치상자.txt"
WEAPON_TYPES = dict(zip(("한손검", "대검", "권", "활", "총", "지팡이", "마도서", "곡괭이"), range(1010, 1090, 10)))
REVIEW = json.loads((PROJECT / "app/tools/config/estimate_overrides.json").read_text(encoding="utf-8-sig"))
CREST_VERSION = REVIEW["version"]
MODEL = REVIEW["model"]
CHARACTER_BONUS = REVIEW.get("characterBonus", {})
AWAY_FACTOR = MODEL.get("away", {}).get("extraFactor", 1)
CRYSTAL = MODEL["crystal"]
REF, TIME, PARTY = MODEL["reference"], MODEL["timetable"], MODEL["weights"]
BASE, CREST, CONV, OFF = (MODEL[k] for k in ("base", "crest", "conventions", "offFormula"))
CLEANSE = OFF["cleanse"]
CLEANSE_TEXT = re.compile(r"(?:状態異常|異常状態|(" + "|".join((*OFF["control"], "炎上")) + r")状態)を?解除")
WINDOW, ENEMIES = TIME["seconds"], REF["enemies"]
FIGHT = MODEL["time"]["fightSec"]
OPENING_SHARE = WINDOW / FIGHT
FC_TIMES = tuple(range(TIME["midpoint"], FIGHT, WINDOW))
ASSIST_TIMES = FC_TIMES
MANA_MODEL = True
# User decision (12/16): whole-field skills count allTargetEnemies targets by default.
ALL_TARGET_WHATIF = REF.get("allTargetApplied", False)
SIZE = PARTY["front"] + PARTY["back"]
ABILITY_LEVEL = REF["ability"]
SELF, EXTERNAL, UNKNOWN = "자급", "외부 공급 필요", "미확인"
GRADE_ORDER = list(MODEL["weapons"]["self"])
EXCHANGE = MODEL["exchange"]["damageToEhp"]
STAGE = PROJECT / "research/estimate_score/stage4"


def backup_baseline():
    """Keep the original pair together, even on a later rebuild."""
    saved = STAGE / "before"
    saved.mkdir(parents=True, exist_ok=True)
    paths = [PROJECT / "app/site/data" / n for n in ("data.json", "data.js")]
    if not any(p.name in {"data.json", "data.js"} for p in paths[0].parent.glob("data.*")):
        return
    old = [saved / p.name for p in paths]
    files = old if all(p.exists() for p in old) else paths
    raw, script = [p.read_bytes() for p in files]
    require(raw.strip() == script[script.index(b"{"):script.rindex(b"}")+1], "백업 데이터 쌍 불일치")
    require(json.loads(raw)["estimateGuide"]["summary"]["dataVersion"] != CREST_VERSION, "R1 이전 데이터 백업 필요")
    for source in [PROJECT / "research/estimate_score/GUIDE_CHECK_KO.md", STAGE / "R1_REPORT_KO.md"]:
        if source.exists() and not (saved / source.name).exists():
            (saved / source.name).write_bytes(source.read_bytes())
    for path, payload in zip(old, (raw, script)):
        if not path.exists():
            with path.open("xb") as f:
                f.write(payload)
        require(path.read_bytes() == payload, f"백업 대조 실패 {path}")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def unique_rows(rows, label):
    result = {r["id"]: r for r in rows}
    require(len(result) == len(rows) and all(type(i) is int for i in result), f"{label} 중복 ID 또는 형식 오류")
    return result


def rank_gems(data):
    """Read attack per Rank and the complete, non-split hit packet."""
    packets = {}
    for key,digest in CRYSTAL["rankTextSha256"].items():
        rows = [r for r in data.get("m_mana_gems", []) if r and r[0]==int(key)]
        label = f"m_mana_gems[{key}][10] Rank 피해 원문 확인 필요"
        require(len(rows)==1 and len(rows[0])>10, label)
        text = rows[0][10]
        require(isinstance(text,str) and sha256(text.encode("utf-8")).hexdigest()==digest, label)
        m = re.fullmatch(r"敵全体に攻撃力【\(\d+\+Rank×(\d+)\)】で【(\d+)HIT / (\d+)％】のダメージ / .+",text)
        require(m is not None, label)
        attack,hits,percent = map(int,m.groups())
        packets[int(key)] = attack*hits*percent/100
    return packets


def estimate_bases(root, folder, rows, masters):
    # ssrPool과 같은 원본을 사용한다. 빌더의 장비·편성 단계는 변경하지 않는다.
    with (root.parent / "research/ssr_pool/SSR_STANDARD_LIMITED_20261214.csv").open(
            encoding="utf-8-sig", newline="") as f:
        pools = {int(r["id"]): r["분류"] for r in csv.DictReader(f)}
    with (folder.parent / "source/derived/master_all.json").open(encoding="utf-8-sig") as f:
        data = json.load(f)
    require(any(r[0] == REF["union"] and r[1] == "ルクスノヴァ" for r in data["m_union_types"]), "룩스노바 소속 ID 확인 필요")
    unions = {r[0]:r[8] for r in data["m_characters"]}
    packets = rank_gems(data)
    # 데이터센터가 네이티브 float32 성장식으로 내보낸 값을 그대로 읽는다.
    with (folder / "character_details.json").open(encoding="utf-8-sig") as f:
        details = json.load(f)
    fields = details["calculation"]["field_indices"]
    keys = ("attack", "defence", "hp", "critical_probability", "critical_damage_ratio")
    require([fields[k] for k in keys] == [9, 10, 11, 16, 17] and
            details["calculation"]["critical_damage_is_total_multiplier"], "기본 능력치 열·회심 배율 확인 필요")
    level = REF["level"]
    stats = {}
    for raw in data["m_characters"]:
        i = raw[0]
        if i not in rows:
            continue
        entry = details["characters"][str(i)]
        require(all(raw[fields[k]] == masters[i]["raw"][fields[k]] == entry["master_base_raw"][k]
                    for k in keys), f"{i} 기본 능력치 원본 불일치")
        values = entry["levels"][str(level)]
        require(values["level"] == level and min(values["hp"], values["defence"]) > 0, f"{i} Lv{level} 능력치")
        require(all(values[k] == raw[fields[k]]/CONV["perMille"] for k in keys[-2:]), f"{i} 기본 회심 수치")
        stats[i] = dict(level=level, attack=values["attack"], hp=values["hp"], weaponType=raw[6],
                        combo=raw[18]/CONV["perMille"], dodge=raw[19]/CONV["perMille"], defence=values["defence"],
                        crit=values["critical_probability"], critDamage=values["critical_damage_ratio"])
    for i, row in rows.items():
        require(i in unions and (i in pools) == (row["rarity"] == "SSR"), f"{i} 소속·모집 구분 미확인")
        # User check (12/16): only SSR members use the Luxnova stage; Himari (SR) follows R·SR.
        group = "룩스노바" if unions[i] == REF["union"] and row["rarity"] == "SSR" else pools.get(i, "R·SR")
        stage = REF["stages"][group]
        if group == "R·SR":
            stage = min(stage, max(s["stage"] for s in masters[i]["progression"]))
        growth = next(s for s in masters[i]["progression"] if s["stage"] == stage)
        require(growth["action_skill_level"] > 0, "돌파별 스킬 레벨 미확인")
        label = f"{group} {str(stage)+'돌' if stage else '명함'}"
        masters[i]["_stats"] = stats[i]
        masters[i]["_rankGems"] = packets
        masters[i]["_basis"] = dict(group=group, label=label, stage=stage, skillLevel=growth["action_skill_level"],
                                    abilityTiers=growth["ability_awakening_tiers"], unionTypeId=unions[i])
    return snapshot_options(data)


def join_masters(root, prep, manifest, equipment, parse):
    folder = DC_ROOT / "generated"
    raw = (folder / "characters.json").read_bytes()
    require(sha256(raw).hexdigest() == manifest["sha256"]["dotabyss_datacenter/generated/characters.json"],
            "캐릭터 원본의 SHA-256이 준비본 manifest와 달라요.")
    source = parse(raw.decode("utf-8-sig"))
    require(source["generated_at"] == prep["sourceTime"], "캐릭터 원본과 준비본의 생성 시각이 달라요.")
    masters = unique_rows(source["characters"], "캐릭터 원본")
    rows = unique_rows(prep["characters"], "캐릭터 준비본")
    effects = defaultdict(list)
    for effect in parse((root / "data_prep/out/crest_effects.json").read_text(encoding="utf-8-sig")):
        effects[effect["id"]].append(effect)
    require(set(rows) == set(masters) and len(rows) == manifest["count"], "캐릭터 원본·준비본 명단 불일치")
    options = estimate_bases(root, folder, rows, masters)
    for i, row in rows.items():
        raw = masters[i]["raw"]
        positions = {1: ("front", "프론트"), 2: ("back", "백"), 3: ("assist", "어시스트")}
        require(positions.get(raw[5]) == (row["position"], row["pos"])
                and raw[6] == equipment["characters"][str(i)]["weaponTypeId"], f"{i} 원본 위치·무기 유형 불일치")
        # 준비본의 같은 캐릭터가 사이트에 실린다. 원문과 표를 여기서 한 번만 대조한다.
        basis = masters[i]["_basis"]
        row["crestSupply"] = read_crest(masters[i], row["crest"], effects[i], basis["stage"], basis["skillLevel"])
        masters[i]["_crestSupply"] = row["crestSupply"]
    return masters, options


def weapon_guide_clauses(html):
    name = weapon_type = crest = None
    in_unique = in_option = False
    for line_no, line in enumerate(html.splitlines(), 1):
        if "■ 유니크</strong>" in line:
            in_unique = True
        if not in_unique:
            continue
        if "■ 방어구</strong>" in line:
            break
        header = re.search(r'border-left:1px solid #[\da-f]+;"><strong>([^<]+)', line)
        if header:
            name, weapon_type, crest = unescape(header[1]).strip(), None, None
            in_option = False
        spec = re.search(r"<br>(한손검|대검|권|활|총|지팡이|마도서|곡괭이)\s*/\s*(열정|충격)", line)
        if spec:
            weapon_type, crest = WEAPON_TYPES[spec[1]], "정열" if spec[2] == "열정" else "충격"
        if "<strong>고유옵</strong>" in line:
            in_option = bool(name and weapon_type and crest)
        elif not line.lstrip().startswith("<br>") or "<strong>옵션" in line:
            in_option = False
        if in_option:
            raw = unescape(re.sub(r"<[^>]+>", "", line)).strip().removeprefix("고유옵").lstrip(": ")
            for clause in re.split(r"\.(?!\d)", raw):
                if clause.strip():
                    yield name, weapon_type, crest, line_no, clause.strip()


def weapon_options(weapons, guide):
    indexed = defaultdict(list)
    for i, weapon in sorted(unique_rows(weapons, "무기 원본").items()):
        unique = [v for slot in weapon["option_slots"] for v in slot["candidates"] if v["effect_key"] == "Unique"]
        if unique and weapon["tier_raw"] >= 4:
            require(len(unique) == 1, f"{i} 무기 고유 옵션 개수 오류")
            indexed[(weapon["weapon_type_id"], weapon["name"])].append((weapon, unique[0]))
    by_type = defaultdict(list)
    seen = set()
    records = weapon_guide_clauses(guide) if isinstance(guide, str) else guide
    for name, weapon_type, crest, line, text in records:
        target = re.search(r"(?:아군\s*)?(프론트|백)\s*전체|아군\s*전체|회복한 대상", text)
        if not target:
            if "추격 공격" in text and any(re.search(r["trigger"], text) for r in REVIEW["weaponRules"] if "trigger" in r):
                weapon, unique = indexed[(weapon_type, name)][0]
                by_type[weapon_type].append(dict(source="weapon", id=weapon["id"], family=weapon["family_id_raw"],
                    detail_id=unique["detail_id"], key="Unique", name=name, weaponType=weapon_type, crest=crest,
                    target="적", targetCrest=None, scope="추격", effect="추격 공격", values=[], unit=None,
                    text=text, condition=["회심 시"], trigger="조건부", periodSec=None, durationSec=None,
                    probability=None, stackCapPercent=None, grade="A", guideLine=line, guideSource=f"equipment_guide/{WEAPON_GUIDE}"))
            continue
        payload = text[target.end():]
        effect = re.search(r"공격력|방어력|(?:열정|충격) 문장|스킬 차지 효율|연격률|회심률|회심 피해", payload)
        if not effect:
            continue
        value = re.search(r"(" + NUMBER + r")\s*(%|개)", payload[effect.end():])
        require(value, f"무기 가이드 {line}행 효과량 확인 필요")
        candidates = indexed[(weapon_type, name)]
        require(candidates and len({w["family_id_raw"] for w, _ in candidates}) == 1, f"무기 {name} 유형·계열 확인 필요")
        weapon, unique = candidates[0]
        family = weapon["family_id_raw"]
        require(family not in seen, f"무기 {name} 고유 효과 중복 확인 필요")
        seen.add(family)
        period = re.search(r"(" + NUMBER + r")초에\s*1회", text)
        duration = re.search(r"(" + NUMBER + r")초\s*동안", text)
        chance = re.search(r"(" + NUMBER + r")%\s*(?:의\s*)?확률", text)
        condition = text[:target.start()].rstrip(" ,")
        target_crest = re.search(r"(?:^|\s)(열정|충격)$", condition)
        if target_crest:
            condition = condition[:target_crest.start()].rstrip(" ,")
        trigger = ("확률" if chance else "개막" if "시작 시" in condition else "주기" if period
                   else "조건부" if condition else "상시")
        recipient = "회복한 대상" if target[0] == "회복한 대상" else f"{target[1]} 전체" if target[1] else "아군 전체"
        scope = "회복 대상" if recipient == "회복한 대상" else "속성 제한" if target_crest else "전체"
        label = "문장 부여" if "문장" in effect[0] else effect[0]
        grade = "C" if trigger in {"확률", "개막"} else "A" if recipient == "아군 전체" and scope == "전체" else "B"
        stack_cap = re.search(r"累積\s*/\s*最大(" + NUMBER + r")[%％]", unique["display_description"])
        by_type[weapon_type].append(dict(source="weapon", id=weapon["id"], family=family, detail_id=unique["detail_id"],
                                        key="Unique", name=name, weaponType=weapon_type, crest=crest, target=recipient,
                                        targetCrest=target_crest[1] if target_crest else None, scope=scope,
                                        effect=label, values=[float(value[1])], unit=value[2], text=text,
                                        condition=[condition] if condition else [], trigger=trigger,
                                        periodSec=float(period[1]) if period else None,
                                        durationSec=float(duration[1]) if duration else None,
                                        stackCapPercent=float(stack_cap[1]) if stack_cap else None,
                                        probability=float(chance[1]) / 100 if chance else (1 if trigger in {"상시", "주기", "개막"} else None),
                                        grade=grade, guideLine=line, guideSource=f"equipment_guide/{WEAPON_GUIDE}"))
    require(set(by_type) == set(WEAPON_TYPES.values()), "아군 유니크 무기 가이드 유형 누락")
    return by_type


def snapshot_options(data):
    # The snapshot has no generated/weapons.json. Reconstitute just the fields
    # consumed by weapon_options from the same two frozen master tables.
    require(MODEL["weapons"]["source"] == WEAPON_GUIDE, "무기 수치 출처 확인 필요")
    details = {r[0]: r for r in data["m_enchantment_details"]}
    weapons, excerpts = [], []
    for name, spec in REVIEW["weaponEffects"].items():
        rows = [r for r in data["m_weapons"] if r[2] == name and r[4] == spec["family"] and r[5] >= 4]
        wid, _, _, wt, family, tier = min(rows)[:6]
        detail = details[spec["detail"]]
        require(detail[2] == "Unique", f"{name} 고유옵 확인 필요")
        option = dict(detail_id=detail[0], effect_key=detail[2], display_description=detail[4])
        weapons.append(dict(id=wid, name=name, weapon_type_id=wt, family_id_raw=family,
                            tier_raw=tier, option_slots=[dict(candidates=[option])]))
        for clause in re.split(r"\.(?!\d)", spec["text"]):
            if clause.strip():
                excerpts.append((name, wt, spec["crest"], spec["guideLine"], clause.strip()))
    options = weapon_options(weapons, excerpts)
    for items in options.values():
        for item in items:
            spec = REVIEW["weaponEffects"][item["name"]]
            require(item["family"] == spec["family"] and item["effect"] == spec["kind"]
                    and item["stackCapPercent"] == spec.get("cap"), f"{item['name']} 무기 표 대조 필요")
            item.update(guideLine=spec["guideLine"], guideSource=spec["source"],
                        values=[] if spec["value"] is None else [spec["value"]],
                        durationSec=spec["duration"], periodSec=spec.get("period"),
                        stackCapPercent=spec.get("cap"))
    require(sum(map(len, options.values())) == len(weapons), "무기 후보 누락")
    return options


def choose_weapon(options, crest, cid):
    override = REVIEW["weaponOverrides"].get(str(cid)) or REVIEW["weaponComments"].get(str(cid))
    def reviewed(item):
        # 심식의 자신 차지와 회복 대상 공격력은 별개다. 채점하는 효과 절의 조건만 본다.
        trigger = " ".join([item["trigger"], *item["condition"]])
        cross = (item["weaponType"] == WEAPON_TYPES["마도서"] and item["crest"] != crest
                 and not re.search(r"정열|열정|충격|문장|情熱|衝撃|紋章", trigger))
        e = dict(item, originalGrade=item["grade"], reasons=[], priority=False, crossCrest=cross)
        for rule in REVIEW["weaponRules"]:
            if rule.get("crest", crest) != crest or rule.get("weapon", e["name"]) != e["name"]:
                continue
            if rule.get("family", e["family"]) != e["family"]:
                continue
            if "trigger" in rule and not re.search(rule["trigger"], e["text"]):
                continue
            if "partyGrades" in rule:
                grades = rule["partyGrades"]
                e.update(grade=grades["S" if crest == "충격" else "P"], partyGrades=grades)
            else:
                e["grade"] = rule["grade"]
            e["priority"] = rule.get("priority", False)
            e["reasons"].append(rule.get("premise", rule["reason"]))
        if override and override["weapon"] == e["name"]:
            e.update(grade=override["grade"], priority=True)
            e["reasons"].append(override["reason"])
        return e

    options = [reviewed(e) for e in options]
    def order(e):
        return (e["priority"], e["crest"] == crest or e["crossCrest"], -GRADE_ORDER.index(e["grade"]), e["target"] == "아군 전체",
                {"상시": 5, "주기": 4, "조건부": 3, "개막": 2, "확률": 1}[e["trigger"]])

    if not options:
        return None
    best = max(map(order, options))
    peers = [e for e in options if order(e) == best]
    # Only compare magnitudes with the same effect, recipients and activation conditions.
    anchor = min(peers, key=lambda e: e["family"])
    keys = ("effect", "unit", "target", "targetCrest", "condition", "durationSec", "periodSec", "probability", "stackCapPercent")
    compatible = [e for e in peers if all(e[key] == anchor[key] for key in keys)]
    selected = max(compatible, key=lambda e: (next(iter(e["values"]), 0), -e["family"]))
    matches = selected["crest"] == crest
    return dict(selected, crestMatch=matches)


def pair(score):
    if type(score) in (int, float) and isfinite(score):
        return score, 0
    if (isinstance(score, (tuple, list)) and len(score) == 2
            and all(type(n) in (int, float) and isfinite(n) for n in score)):
        return tuple(score)
    return None


def effect_values(effects, key):
    base, _, index = key.partition(":")
    rows = effects.get(base, {}).get("values", [])
    if index:
        if not index.isdecimal() or not 1 <= int(index) <= len(rows):
            return [], None
        rows = rows[int(index) - 1:int(index)]
    values = [row.get("display_value") for row in rows]
    units = {row.get("unit") for row in rows}
    if not values or len(units) != 1 or any(type(n) not in (int, float) or not isfinite(n) for n in values):
        return [], None
    return values, units.pop()


def amount(text, effects):
    """첫 효과량 괄호를 읽는다. 뒤의 지속시간·확률·상한은 효과량에 붙이지 않는다."""
    bracket = re.search(r"【([^】]*)】", text)
    if not bracket:
        return [], None, None
    head = bracket[1].split("/")[0].strip().replace("％", "%")
    key = re.search(PLACEHOLDER, head)
    if key:
        values, unit = effect_values(effects, key[1])
        return values, "초" if head.endswith(("秒", "秒}")) else unit, key[1]
    found = re.fullmatch(r"\{?(" + NUMBER + r")\}?(%|秒)?\}?", head)
    if not found:
        return [], None, None
    return [float(found[1])], {"%": "%", "秒": "초"}.get(found[2]), None


def clauses(body):
    current = []
    for match in CLAUSE.finditer(body):
        token = match[0]
        if token in ("/", "／", "\n", "。", "【発動条件】", "【条件】", "【効果】"):
            if current and (part := "".join(current).strip()):
                yield part
            current.clear()
            if token.startswith("【"):
                current.append(token)
        else:
            current.append(token)
    if current and (part := "".join(current).strip()):
        yield part


def ability_row(ability, tier, field="description", level=ABILITY_LEVEL):
    rows = ability["details_by_awakening_tier"].get(str(tier), [])
    return max((v for v in rows if v["level"] <= level and (v.get(field) or "").strip() not in ("", "データ未設計")),
               key=lambda v: v["level"], default=None)


def read_crest(master, crest, rows, stage, skill_level):
    """문장표의 Lv1 조각으로 경로를 검증한 다음 선택 레벨의 원문과 수량을 사용한다."""
    sources = defaultdict(list)
    selected = {}
    tiers = next(s["ability_awakening_tiers"] for s in master["progression"] if s["stage"] == stage)
    for key, label in (("action", "스킬"), ("force_chain", "FC추가효과")):
        skill = master["skills"][key]["master"]
        sources[label].append((skill["id"], 0, skill.get("description_template") or ""))
    for n, ability in enumerate(master["abilities"], 1):
        for tier, levels in ability["details_by_awakening_tier"].items():
            for level in levels:
                if level["level"] == 1:
                    for key in ("description", "awakening_description"):
                        if level.get(key):
                            path = f"어빌리티{n}"
                            sources[path].append((ability["id"], int(tier), level[key]))
                            # 표의 공통 문장은 티어 0에서 찾되 수치는 현재 단계에서 읽는다.
                            current = tiers[str(ability["id"])] if not int(tier) else int(tier)
                            chosen = ability_row(ability, current, key)
                            if chosen:
                                selected[path, int(tier), level[key]] = (chosen["level"], chosen[key])
    require([e["row"] for e in rows] == crest["effect_rows"], f"{master['id']} 문장 행 불일치")
    indexed = {}
    for kind, groups in (("공급", crest["supply"]), ("소비", crest["consumption"])):
        refs = {e["row"]: (group, e) for group, items in groups.items() for e in items}
        require(set(refs) == {e["row"] for e in rows if e["종류"] == kind}, f"{master['id']} 문장 {kind} 불일치")
        indexed.update(refs)
    own, ally, conditions = [], [], []
    for row in rows:
        ref, path, kind = row["row"], row["경로"], row["종류"]
        group, entry = indexed.get(ref, (None, row))
        require(all(entry[k] == row[k] for k in ("경로", "문장종류", "수량", "대상", "발동 조건")),
                f"문장 {ref}행 대상·수량·조건 불일치")
        gate = row["해금 조건"]["돌파"]
        fragment = row["원문 조각"]
        active = not gate or (gate["최소"] <= stage and (gate["미만"] is None or stage < gate["미만"]))
        match = next(((sid, tier, body) for sid, tier, body in sources[path]
                      if bool(tier) == bool(gate) and fragment in body
                      and (not gate or not active or tier == tiers[str(sid)])), None)
        require(match, f"문장 {ref}행 Lv1 원문 대조 실패")
        sid, tier, body = match
        text = next((part for part in clauses(body) if fragment in part), body)
        level, actual = selected.get((path, tier, body), (skill_level, body))
        if actual != body:
            parts = list(clauses(body))
            updated = list(clauses(actual))
            text = updated[parts.index(text)] if text in parts and len(parts) == len(updated) else actual
        quantity = row["수량"]
        amount_at_level = quantity[min(level, len(quantity))-1]
        target, trigger = row["대상"], row["발동 조건"]
        period = re.search(r"(\d+)초마다", trigger)
        item = dict(row=ref, source=path, id=sid, text=text, crest=row["문장종류"],
                    amount=amount_at_level, level=level, sourceFragment=fragment, target=target, trigger=trigger,
                    displayText=display_text(text, master["skills"][{"스킬":"action","FC추가효과":"force_chain"}[path]]
                                             ["levels"][str(level)]["effects"]) if path in {"스킬","FC추가효과"} else text,
                    periodSec=int(period[1]) if period else None, unlock=row["해금 조건 원문"],
                    active=active, uncertain="추정" in target, kind=kind)
        if kind != "공급":
            conditions.append(item)
            continue
        item["frequency"] = group
        if (target.startswith("자신") and "제외" not in target) or "와 자신" in target:
            own.append(item)
        if "아군" in target:
            ally.append(item)
        require(item in own or item in ally, f"문장 {ref}행 공급 대상 미확인")

    # 표가 누락한 기본 원문도 감지한다. '부여받을 때'와 '부여 횟수 증가'는 새 지급이 아니다.
    for path, versions in sources.items():
        for sid, tier, body in versions:
            if tier:
                continue
            grants = re.findall(r"紋章：(情熱|衝撃)を?【[^】]+】付与", body)
            listed = [r for r in rows if r["경로"] == path and r["종류"] == "공급"
                      and not r["해금 조건"]["돌파"] and "付与回数" not in r["원문 조각"]]
            require(len(grants) == len(listed), f"{sid} 문장 부여 원문과 효과표 건수 불일치")

    parts = []
    for label, items in (("자급", own), ("아군 공급", ally)):
        for item in items:
            if item["active"]:
                amount = item["amount"]
                value = f"{amount}개" if isinstance(amount, (float, int)) else amount or "수량 미확인"
                if item["uncertain"]:
                    value += " (대상 미확인)"
                trigger = item["trigger"].split(" / 발동 확률 Lv")[0]
                parts.append(f"{label} {item['crest']} {value}/{trigger}")
    return dict(self=own, ally=ally, conditions=conditions,
                summary="문장 수급: " + (" · ".join(parts) or "없음 (계산 기준)"))


def enemy_count(text, scope=None):
    """범위 중심으로 지목한 적 1체와 실제 피격 대상을 구분한다."""
    if "敵全体" in text or "範囲内" in text:
        return ENEMIES
    fixed = re.search(r"敵(?:から)?(?:ランダム)?(\d+)体", text)
    if fixed:
        return min(ENEMIES, int(fixed[1]))
    if "敵単体" in text:
        return 1
    return ENEMIES if "分散ダメージ" in text or scope in {"전체", "주변 범위"} else 1


def fc_targeting_ratio(caster):
    # User decision (12/16): Electra's rear-priority FC counts as a fixed
    # number of targets, between ranged AoE and whole-field.
    # The rear-priority ratio still applies on top (user decision 12/16).
    a, b = targeting_ratio(caster)
    targets = OFF.get("fcTargets", {}).get(str(caster))
    if targets:
        return targets*a, ENEMIES*b
    return a, b


def targeting_ratio(caster):
    for rule in ("rear", "farthest"):
        if caster in OFF[rule]:
            return OFF[rule+"Ratio"]
    return 1, 1


def single_target_share(targets, split=False, *, caster=None):
    """Per-hit equivalent targets. Repeating a hit does not widen it."""
    rule = MODEL["singleTarget"]
    weight = rule.get("overrides", {}).get(str(caster), {}).get("splashWeight", rule["splashWeight"])
    value = 1 + (targets-1)*weight
    return value/targets if split else value


def attack_shape(body, targets=None):
    body = body.split("【効果】")[-1]
    repeat = re.search(r"(?<!通常)攻撃を(\d+)回行う", body)
    count = int(repeat[1]) if repeat else 1
    split = "分散ダメージ" in body
    return count, split, 1 if split else (targets or enemy_count(body))


def damage(action, effects):
    parts = list(clauses(action))
    results = [(index, match) for index, part in enumerate(parts) if (match := TOTAL.search(part)) and match[2]]
    if len(results) != 1:
        reason = "기본 스킬 없음" if action.strip() == "なし" else "기본 스킬 직접 피해의 단일 합계 근거 미확인"
        return None, None, reason
    index, match = results[0]
    part = parts[index]
    hit, key = int(match[1]), match[2]
    values, unit = effect_values(effects, key)
    repeats, _, _ = attack_shape(action)
    checked_key = key
    expected = hit
    if repeats > 1:
        base = key.partition(":")[0]
        checked_key = re.sub(r"DAMAGE_FIRST_PERCENT$", "DAMAGE_PERCENT", base)
        all_values, all_unit = effect_values(effects, checked_key)
        expected = hit * repeats
        if hit != 1 or len(values) != 1 or all_unit != "%" or any(n != values[0] for n in all_values):
            return None, None, f"기본 스킬 {key} 반복 계수 불일치"
        values = all_values
    target_text = part
    if "敵" not in part and index and "敵" in parts[index - 1]:
        target_text = parts[index - 1] + " / " + part
    shape = ("범위딜" if "範囲内" in target_text else "전체공격" if "敵全体" in target_text
             else "단일딜" if re.search(r"敵(?:から)?(?:ランダム)?1体|敵単体|ランダムな敵", target_text) else None)
    if unit != "%" or len(values) != expected or not expected:
        return shape, None, f"기본 스킬 {checked_key} {expected}HIT·{len(values)}개 값 또는 % 단위 불일치"
    repeated_part = next((p for p in parts if "攻撃を" in p and re.search(r"攻撃を\d+回行う", p)), "")
    if repeated_part and repeated_part != part:
        target_text += " / " + repeated_part
    entry = dict(text=target_text, effect="총 계수", target="적", values=values, unit="%", key=checked_key,
                 total=float(sum(Decimal(str(n)) for n in values)), condition=[f"{repeats}회 반복"] if repeats > 1 else [])
    targets = enemy_count(target_text)
    _, split, multiplier = attack_shape(target_text, targets)
    per_target = entry["total"]/targets if split else entry["total"]
    entry.update(targets=targets, split=split, perTarget=per_target,
                 allTargets=entry["total"]*multiplier)
    if checked_key != key:
        entry["templateKey"] = key
    return shape, entry, None


def condition_prefix(text):
    """발동 조건에서 언급된 효과를 실제 부여 절과 분리한다."""
    conditions = []
    while "、" in text:
        prefix, _, rest = text.partition("、")
        if not re.search(r"(?:時|とき|秒に1回|\d+消費(?:し)?|確率で|以上|以下|ほど)$", prefix.strip()):
            break
        conditions.append(prefix.strip())
        text = rest.strip()
    return conditions, text


def target_scope(text, previous):
    # 부여 대상 다음에 나오는 '自身の最大HP'는 회복·배리어의 계산 기준이다.
    compact = re.sub(r"【[^】]*】", "", text)
    if re.search(r"味方.*(?:1人|1体)ごとに自身|自身が.*(?:与える|与ダメージ)", compact):
        return "자신", "개별"
    if re.search(r"自身と味方", compact):
        own = True
    else:
        own = False
    if "味方" in compact:
        target = ("전투" if "味方フロント・バック" in compact else "프론트" if "味方フロント" in compact
                  else "백" if "味方バック" in compact else "어시스트" if "味方アシスト" in compact else "아군")
        scope = ("주변 범위" if "範囲" in compact else "전체" if "全体" in compact
                 else "1명" if re.search(r"1体|単体", compact) else "개별")
        return ("자신과 " + target if own else target), scope
    if "対象に自身の最大HP" in compact:
        return previous
    if re.search(r"自身に|^自身と", compact):
        return "자신", "개별"
    if "攻撃力DOWNが付与されている敵に" in compact and previous[0] == "적":
        return previous
    if re.search(r"敵(?:全体|[0-9]+体|単体|に|の|を)|敵.*範囲", compact):
        return "적", "전체" if "全体" in compact or "範囲内" in compact else "1명"
    if "さらに自身の最大HP" in compact and previous[0] in ALLY:
        return previous
    if re.search(r"自身の(?!前方)", compact):
        return "자신", "개별"
    return previous


def selection(text):
    if re.search(r"攻撃力が最も高い|最も攻撃力の高い", text):
        return "highest", 1
    m = re.search(r"(ランダム)?(\d+)体(?!ごと)", text)
    if m and "味方" in text:
        return ("random" if m[1] else "limited"), int(m[2])
    return "all", None


def timed(entry, kind, text, conditions, effects, prefix=""):
    period = next((float(m[1]) for c in conditions if (m := re.fullmatch(r"(" + NUMBER + r")秒に1回", c))), None)
    resolved = re.sub(PLACEHOLDER, lambda m: substitute(m, effects), text).replace("％", "%")
    resolved = re.sub(r"\{([^{}]+)\}", r"\1", resolved)
    duration = re.search(r"(?:/\s*|【)(" + NUMBER + r")秒(?:】|\s*/)", resolved)
    duration = float(duration[1]) if duration else None
    # A status success roll before this effect belongs to that status only.
    prefix = re.sub(r"【[^】]*成功率[^】]*】", "", prefix)
    probability_text = "、".join([*conditions, prefix, resolved]).replace("％", "%")
    probability_text = re.sub(r"\{([^{}]+)\}", r"\1", probability_text)
    chance = re.search(r"(" + NUMBER + r")%】?(?:の)?確率|成功率\s*[:：]\s*(" + NUMBER + r")%", probability_text)
    uncertain_chance = re.search(r"確率|成功率", probability_text) and not chance
    probability = float(chance[1] or chance[2]) / 100 if chance else None if uncertain_chance else 1
    if probability is not None and not 0 <= probability <= 1:
        probability = None
    rate = rate_unit = None
    values, unit = entry["values"], entry["unit"]
    # Explicit periodic activation and optional chance are comparable. Keep other gates in evidence.
    other_gate = any(not re.fullmatch(r"(?:" + NUMBER + r"秒に1回|【?" + NUMBER + r"%】?の確率で)", c)
                     for c in conditions)
    if period and probability is not None and len(values) == 1 and not other_gate:
        if kind == "마나충전" and unit == "마나":
            rate, rate_unit = values[0] * probability / period, "마나/초"
        elif kind == "문장수급" and unit == "개":
            rate, rate_unit = values[0] * probability / period, "문장/초"
        elif kind == "화력 지원" and entry["effect"] == "스킬 차지" and unit == "%" and "チャージ" in text and "効率" not in text:
            rate, rate_unit = values[0] * probability / period, "차지 %/초"
        elif kind == "회복" and unit == "%":
            rate, rate_unit = values[0] * probability / period, "최대 HP %/초" if "最大HP" in text else "통상 회복 %/초"
        elif kind == "주기 피해" and unit == "%":
            rate, rate_unit = values[0] * probability / period, "피해 계수 %/초"
        elif unit == "%" and duration is not None and duration <= period and not re.search(r"累積|最大\d+%|重複", resolved):
            rate, rate_unit = values[0] * duration * probability / period, "평균 %"
    entry.update(periodSec=period, durationSec=duration, probability=probability, rate=rate, rateUnit=rate_unit)


def substitute(match, effects):
    values, unit = effect_values(effects, match[1])
    if len(values) != 1:
        return match[0]
    return str(values[0]) + ("秒" if match[0].endswith("秒}") else unit or "")


def display_text(text, effects):
    """표시 전용. 개별 HIT의 합과 반복 공격 한 회분을 구분한다."""
    def render(m):
        values, unit = effect_values(effects, m[1])
        if not values:
            return UNKNOWN
        if re.search(r"合計\s*$", text[:m.start()]):
            values = [sum(values)]
        suffix = "秒" if m[0].endswith("秒}") else unit or ""
        if suffix and text.startswith(suffix, m.end()):
            suffix = ""
        return "·".join(f"{v:g}{suffix}" for v in values)
    return re.sub(PLACEHOLDER, render, text)


def describe_sources(master, inferred, basis):
    """infer의 경로·잠금과 원본 레벨 효과를 한 경로씩 결합한다."""
    level = basis["skillLevel"]
    descriptions = {v["path"]: v for v in inferred["evidence"]}
    for source, path in (("action", "스킬"), ("force_chain", "FC")):
        spec = master.get("skills", {}).get(source, {})
        info = spec.get("master", {})
        effects = spec.get("levels", {}).get(str(level), {}).get("effects", {})
        body = descriptions.get(path, {}).get("text", info.get("description_template"))
        yield dict(source=source, id=info.get("id"), level=level), body, [], effects
    # infer의 어빌리티 설명과 잠금은 Lv1 전용이다.
    for number, a in enumerate(master.get("abilities") or [], 1):
        tier = basis["abilityTiers"][str(a["id"])]
        row = ability_row(a, tier)
        actual = row["level"] if row else 0
        path = dict(source="ability", id=a["id"], number=number, tier=tier, level=actual, requestedLevel=ABILITY_LEVEL)
        if actual != ABILITY_LEVEL:
            exists = any(v["level"] == ABILITY_LEVEL for v in a["details_by_awakening_tier"].get(str(tier), []))
            path["fallback"] = "미설계" if exists else "행 없음"
        locks = [r["requirement"] for r in a["release_requirements"] if r["ability_level_from"] <= actual]
        yield path, row["description"] if row else None, locks, {}
        if tier and row:
            # 선택 티어에 기본 설명이 이미 들어 있다. 추가 설명만 별도 경로로 한 번 읽는다.
            yield dict(path, awakening=True), row.get("awakening_description"), locks, {}


def stacking(entry):
    text, effect = entry["text"], entry["effect"]
    if entry["source"] == "weapon" and REVIEW["weaponEffects"].get(entry.get("name"), {}).get("stackOnReceipt"):
        return "지급마다 15초씩 중첩 · 상한 미확인"
    if "累積" in text or entry.get("stackCapPercent") is not None:
        return "같은 누적 효과 합산 · 적용 중 가장 높은 상한 공유"
    if "편성당" in text or entry["source"] == "weapon":
        return "같은 장비 고유 효과는 편성당 한 번"
    if effect == "공격력" and refresh(text):
        return "최댓값 · 지속시간 갱신"
    if effect in {"피해", "받는 피해 증가"}:
        return "같은 종류는 최댓값 · 일반·스킬·상태별·받는 피해는 구분"
    return "중첩"


def fc_damage_changes(template, effects):
    """A tooltip can show just the first HIT. Use the complete hit vector."""
    changes = []
    current = None
    for part in clauses(template):
        current = gate(part) or current
        m = re.search(r"ダメージ倍率が【" + PLACEHOLDER + r"】", part)
        if not m:
            continue
        key = m[1].partition(":")[0].replace("DAMAGE_FIRST_PERCENT", "DAMAGE_PERCENT")
        values, unit = effect_values(effects, key)
        if not values or unit != "%":
            continue
        state = re.search(r"(.{2})状態の敵", part)
        changes.append(dict(rate=sum(values)/100, condition=current, state=state[1] if state else None,
                            key=key, values=values, text=part))
    return changes


def extract(master, pos, rules):
    spec = rules["estimate"]
    basis = master["_basis"]
    try:
        inferred = infer.infer(master, pos)
    except (KeyError, TypeError, ValueError):
        inferred = dict(evidence=[], features=[])
    hints = defaultdict(list)
    for f in inferred["features"]:
        hints[(f["path"], f["fragment"].strip())].append(f)
    entries, unknown, ability_levels = [], [], []
    fc_id = None
    fc_changes = []
    descriptions = defaultdict(list)
    effect_tables = {}
    states = {}
    shape = attack = damage_error = None
    base_target = ("미확인", "개별")
    complete = isinstance(master.get("abilities"), list)
    if not complete:
        unknown.append("어빌리티 목록 미확인")
    heal_target = action_target = None
    for path, body, locks, effects in describe_sources(master, inferred, basis):
        source = path["source"]
        effect_tables[path["id"]] = effects
        if path.get("awakening"):
            ability_levels[-1]["extra"] = body
        elif source == "ability":
            ability_levels.append(dict(path, text=body))
        if not isinstance(body, str) or not body.strip() or body.strip() == "データ未設計":
            complete = False
            unknown.append(f"{source}[{path['id']}] 원문 미확인")
            continue
        if source == "force_chain":
            fc_id = path["id"]
            fc_changes = fc_damage_changes(body, effects)
        descriptions[source].append(display_text(body, effects).replace("％","%").replace("{","").replace("}",""))
        if source == "action":
            resolved = re.sub(PLACEHOLDER, lambda m: substitute(m, effects), body).replace("％", "%")
            for part in clauses(resolved):
                for state in re.finditer(r"自身に([ァ-ヶー一-龯]+)【([\d.]+)秒】", part):
                    states[state[1]] = (float(state[2]), 1)
                for state in re.finditer(r"([一-龯]{2})【([\d.]+)秒\s*/\s*成功率[:：]([\d.]+)%】", part):
                    states[state[1]] = (float(state[2]), float(state[3])/100)
            shape, attack, damage_error = damage(body, effects)
            if attack:
                attack.update(path)
                entries.append(("피해", attack))
            if damage_error and ("ダメージ" in body or body == "なし"):
                unknown.append(damage_error)
        lock_conditions = []
        if any(lock["type"] != "intimacy_level" for lock in locks):
            unknown.append(f"{source}[{path['id']}] Lv{path['level']} 해금 조건 미확인 또는 잠김")
            continue
        if locks:
            intimacy = max(lock["value"] for lock in locks)
            if not rules["formation"]["assumeIntimacy"]:
                unknown.append(f"{source}[{path['id']}] 호감도 {intimacy} 해금 제외")
                continue
            lock_conditions.append(f"호감도 {intimacy}")
        position_target = {"프론트": "프론트", "백": "백", "어시스트": "어시스트"}[pos]
        current_target = base_target if source == "force_chain" else ("미확인", "개별")
        selector = ("all", None)
        linked_target = None
        block = []
        if path.get("awakening"):
            lock_conditions.append(f"돌파 티어 {path['tier']}")
            if body.startswith("さらに対象キャラ"):
                # The extra effect follows the same draw, including its
                # element restriction and period, as the preceding grant.
                parent = ability_levels[-1]["text"]
                linked_target = parent.split("【効果】")[-1]
                current_target = target_scope(linked_target, current_target)
                selector = selection(linked_target)
                block = re.findall(r"【発動条件】([^【]+)", parent)
                block = [s.strip() for s in block[-1:]]
        if source == "force_chain" and action_target:
            current_target, selector = action_target
        linked_heal = False
        lane_name = None
        carry = []
        path_name = "스킬" if source == "action" else "FC" if source == "force_chain" else f"어빌리티 {path['number']}"
        for part in clauses(body):
            if part.startswith(("【発動条件】", "【条件】")):
                block = [part.partition("】")[2].strip()]
                carry = []
                continue
            part = part.removeprefix("【効果】").strip()
            conditions, effect_text = condition_prefix(part)
            fc_lane = re.match(r"(フロント|バック|アシスト)：", effect_text)
            if fc_lane:
                carry = []  # 다른 FC 경로의 조건은 이어받지 않는다.
            conditions = block + (conditions or carry)
            if conditions and re.search(r"バトル開始|クエスト開始", "、".join(conditions)):
                # A subsequent explicit activation replaces an earlier opening trigger.
                carry = []
            else:
                carry = conditions[len(block):]
            if fc_lane:
                lane_name = {"フロント":"프론트", "バック":"백", "アシスト":"어시스트"}[fc_lane[1]]
                selector = ("all", None)
            target, scope = target_scope(effect_text, current_target)
            if "味方" in effect_text:
                linked_target = None
                selector = selection(effect_text)
                linked_heal = "回復" in effect_text and "通常回復を" not in effect_text
            if source == "force_chain" and "対象" in effect_text and heal_target:
                (target, scope), selector = heal_target
                linked_heal = True
            elif source == "force_chain" and "対象" in effect_text and action_target and "味方" not in effect_text:
                (target, scope), selector = action_target
            if source == "action" and target.removeprefix("자신과 ") in ALLY:
                if action_target is None:
                    action_target = ((target, scope), selector)
                if "回復" in effect_text and "対象がいない" not in effect_text:
                    heal_target = ((target, scope), selector)
            if source == "ability" and "通常回復を" in body and "対象に" in effect_text and "味方" not in effect_text:
                target, scope = "아군", ("전체" if "味方全体" in body else "1명")
                linked_heal = True
            current_target = (target, scope)
            if source == "action" and target != "자신" and target != "미확인":
                base_target = (target, scope)
            fc = source == "force_chain" or bool(FC.search("、".join(conditions)))
            fc_condition = [f"{lane_name} FC" if lane_name else "FC 경로"] if source == "force_chain" else ["FC 참가/발동"] if fc else []
            recorded_conditions = conditions + lock_conditions + fc_condition

            def add(kind, effect, recipient, value_text, default_unit=None):
                values, unit, key = amount(value_text, effects)
                entry = dict(path, text=part, effect=effect, target=recipient, scope=scope,
                             values=values, unit=(unit or default_unit) if values else None,
                             condition=list(dict.fromkeys(recorded_conditions)), fcDependent=fc, resolved=resolved_part, triggerText="、".join(conditions),
                             sourceText=body, lane=lane_name, selector=selector[0], targetCount=selector[1],
                             linkedHeal=linked_heal, repeats=int(match_number(r"付与を(\d+)回", part, 1)))
                if linked_target:
                    entry["targetText"] = linked_target
                if key:
                    entry["key"] = key
                timing_text = value_text if value_text.startswith("【") else effect_text
                prefix = effect_text.partition(value_text)[0] if value_text else ""
                if kind == "회복" and "最大HP" in effect_text:
                    timing_text = "最大HP" + timing_text
                timed(entry, kind, timing_text, conditions + fc_condition, effects, prefix)
                entry["timing"] = timing_class(entry)
                entries.append((kind, entry))

            party = target.removeprefix("자신과 ")
            allies = party in ALLY
            self_only = target == "자신"
            self_applies = self_only or target.startswith("자신과 ") or (
                allies and scope == "전체" and party in {"아군", "전투", position_target}
                and not re.search(r"自身以外|属性|武器：", effect_text))
            # 수혜 속성과 자신의 속성이 일치하는 전체 버프, 본인 중심 범위.
            attrs = re.search(r"([無火水土光闇・]+)属性の味方", effect_text)
            element = {1:"無", 2:"火", 3:"水", 4:"土", 5:"光", 6:"闇"}.get(master.get("element_type"))
            includes_self = (allies and party in {"아군", "전투", position_target}
                             and not re.search(r"自身以外|武器：", effect_text)
                             and (not attrs or element and element in attrs[1])
                             and (scope == "전체" or "自身を中心" in effect_text))
            resolved_part = re.sub(PLACEHOLDER, lambda m: substitute(m, effects), part)
            resolved_part = resolved_part.replace("％", "%").replace("{", "").replace("}", "")
            def support_entry(kind, effect, recipient, value_text, unit=None):
                add(kind, effect, recipient, value_text, unit)
                entries[-1][1].update(resolved=resolved_part,
                                      ownIncluded=bool((self_applies or includes_self) and "自身を除く" not in part))
                if source=="force_chain" and effect_text.startswith("対象の") and base_target[1]=="주변 범위":
                    entries[-1][1]["scope"] = "주변 범위"

            # 상태의 성공률은 같은 절에 붙은 방어력 감소 등의 확률이 아니다.
            for state in re.finditer(r"(石化|魅了|喪失|凍結|麻痺)を?【([\d.]+)秒\s*/\s*成功率[:：]\s*([\d.]+)%】", resolved_part):
                support_entry("행동 제한", "행동 제한", "적", state[0])
                entries[-1][1].update(state=state[1], probability=float(state[3])/100,
                                      durationSec=float(state[2]), values=[1], unit="상태")
            if source == "force_chain":
                # FC replaces only the action effect on that recipient set.
                change = re.search(r"(会心率UP|攻撃力UP|防御力UP)が【([\d.]+)%\s*/\s*([\d.]+)秒】に変化", resolved_part)
                if change:
                    label = {"会心率UP":"회심률","攻撃力UP":"공격력","防御力UP":"방어력"}[change[1]]
                    for _, prior in entries:
                        if (prior["source"] == "action" and prior["effect"] == label
                                and prior["target"] == party and prior.get("selector") == selector[0]):
                            prior["fcReplacement"] = dict(value=float(change[2]), duration=float(change[3]),
                                                          condition=gate(resolved_part))
            if source == "force_chain" and (replacement := re.search(
                    r"(石化|魅了|喪失|凍結|麻痺|攻撃力UP|攻撃力DOWN)の(成功率|効果時間|付与秒数)が【([\d.]+)(?:%|秒)】に変化", resolved_part)):
                for k, prior in entries:
                    name = prior.get("state") or {"공격력":"攻撃力UP", "공격력 감소":"攻撃力DOWN"}.get(prior["effect"])
                    if prior["source"] == "action" and name == replacement[1]:
                        prior.setdefault("supportFC", []).append(dict(field="probability" if replacement[2]=="成功率" else "durationSec",
                                                  value=float(replacement[3])/(100 if replacement[2]=="成功率" else 1),
                                                  text=resolved_part))
            if source == "force_chain" and (boost := re.search(
                    r"攻撃力UPと防御力UPの効果倍率が【([\d.]+)%】に変化", resolved_part)):
                for kind, prior in entries:
                    if (prior["source"] == "action" and kind in {"화력 지원","방어 보조"}
                            and prior["effect"] in {"공격력","방어력"}):
                        prior["fcMagnitude"] = dict(value=float(boost[1]), text=resolved_part, id=path["id"])
            stripped = re.sub(r"【[^】]*】", "", effect_text)
            direct = re.search(r"【1HIT\s*/\s*合計\s*\{?(" + NUMBER + r")%\}?】ダメージ", effect_text)
            if source == "ability" and target == "적" and direct and any("秒に1回" in c for c in conditions):
                entry = dict(path, text=part, effect="주기 직접 피해", target=target, scope=scope,
                             values=[float(direct[1])], unit="%", condition=recorded_conditions, fcDependent=fc)
                timed(entry, "주기 피해", direct[0], conditions + fc_condition, effects)
                entries.append(("주기 피해", entry))
            if re.search(r"回復(?:を行う|（|\s*$|に変化)", stripped) and "マナ" not in stripped and "蘇生" not in stripped:
                if allies:
                    add("회복", "회복", party, effect_text.split("通常回復の")[-1])
                elif self_only and re.search(r"自身に|自身のHPを", effect_text):
                    add("생존", "자힐", "자신", effect_text[effect_text.index("自身"):])
            if "バリア【" in effect_text:
                barrier = effect_text if re.search(r"最大HP【", effect_text) else effect_text.split("バリア", 1)[1]
                if allies:
                    support_entry("방어 보조", "배리어", party, barrier)
                if self_applies or includes_self:
                    add("생존", "배리어", "자신", barrier)
                    entries[-1][1]["expandedScope"] = not self_applies
            if self_only and "挑発【" in effect_text:
                add("생존", "도발", "자신", effect_text.split("挑発", 1)[1])
            if self_only and (reduction := re.search(r"受けるダメージが(【[^】]+】)減少", effect_text)):
                add("생존", "받는 피해 감소", "자신", reduction[1])
            if self_only and (cover := re.search(r"(?:かばう|身代わり|肩代わり)(【[^】]+】)", effect_text)):
                add("생존", "대신 받기", "자신", cover[1])
            for effect, pattern in BUFFS.items():
                # A pre-existing effect before a recipient is a condition. Match from the actual effect verb.
                found = re.search(pattern + r"(?:UP|(?:と(?:防御力|最大HP|攻撃力))*が|(?=【))\s*(?:最大)?(?=【)", effect_text)
                if effect == "받는 피해 감소":
                    found = re.search(pattern + r"(?=【)", effect_text)
                if found is None:
                    continue
                tail = effect_text[found.end():]
                after = re.sub(r"【[^】]*】", "", tail)
                if re.match(r"(?:が付与(?:され|された)|の効果時間|.*?に変化)$", after.strip()) and "を付与" not in after:
                    continue
                if (found[0].endswith("が") and "上昇" not in after) or (
                        effect == "최대 HP" and not found[0].endswith(("UP", "が")) and "上昇" not in after):
                    continue
                if source == "ability" and "回復を行ったとき" in "、".join(conditions) and "対象に" in effect_text:
                    support_entry("회복 대상 강화", effect, "아군", tail)
                    entries[-1][1]["scope"] = "1명"
                elif allies and effect not in {"회피"}:
                    kind = "방어 보조" if effect in {"방어력", "최대 HP", "받는 피해 감소"} else "화력 지원"
                    support_entry(kind, effect, party, tail)
                elif target == "미확인" and ("回復を行ったとき" in part or "通常回復" in body) and "対象に" in part:
                    support_entry("회복 대상 강화", effect, "아군", tail)
                    entries[-1][1]["scope"] = "1명"
                if (self_applies or includes_self) and effect in {"방어력", "최대 HP", "회피", "받는 피해 감소"}:
                    add("생존", effect, "자신", tail)
                    entries[-1][1]["expandedScope"] = not self_applies or effect == "받는 피해 감소"
                if self_only and effect in spec["selfBuffs"]:
                    add("자기 강화", effect, "자신", tail)
                elif effect in spec["selfBuffs"] and (self_applies or includes_self) and "自身を除く" not in effect_text:
                    # 본인도 받는 전체 효과. 지원 종류와 기존 자기 강화 동점 수를 바꾸지 않는다.
                    add("본인 포함 강화", effect, "자신", tail)
                else:
                    continue
                if effect in POWER_BUFFS:
                    resolved = re.sub(PLACEHOLDER, lambda m: substitute(m, effects), part)
                    entries[-1][1]["resolved"] = resolved.replace("％", "%").replace("{", "").replace("}", "")
            charge = re.search(r"スキルを(【[^】]*】)チャージ", effect_text)
            if charge and self_only:
                add("자기 강화", "스킬 차지", "자신", charge[1] + "チャージ")
            if charge and allies:
                support_entry("화력 지원", "스킬 차지", party, charge[1] + "チャージ")
            if "ブルースター" in effect_text and "発動マナ-3" in effect_text:
                add("프론트 비용 절감", "프론트 비용 절감", "프론트", "【3】", "마나")
            for kind, marker in DEBUFFS.items():
                # Skip the occurrence in e.g. '攻撃力DOWNが付与された敵'.
                found = re.search(marker + r"(?=【)", effect_text)
                if found and target == "적" and re.search(r"付与", effect_text[found.end():]):
                    support_entry(kind, kind, "적", effect_text[found.end():])
            if allies and "蘇生" in effect_text:
                add("소생", "소생", party, "")
            cleanse = CLEANSE_TEXT.search(effect_text)
            if cleanse and (allies or self_only):
                state = cleanse[1]
                add("해제", "염상 해제" if state == "炎上" else "해제", party, "")
                entries[-1][1].update(cleanseState=state, ownIncluded=self_applies,
                                      afflictedFirst=bool(re.search(r"状態異常が付与されている味方", body)))
            crest = re.search(r"紋章：(衝撃|情熱)(?:を)?(【[^】]*】)付与", effect_text)
            if crest and allies:
                support_entry("문장수급", "충격 부여" if crest[1] == "衝撃" else "정열 부여", party, crest[2], "개")
            mana = re.search(r"マナを(【[^】]*】)(?:チャージ|回復|獲得)", effect_text)
            if mana:
                kind = ("개막 마나" if re.search(r"(?:バトル|クエスト)開始", part) else "마나환급" if fc
                        else "마나충전" if any("秒に1回" in c for c in conditions) else "마나 보조")
                support_entry(kind, kind, "공용 마나", mana[1], "마나")
            # Preserve source inference conditions missed by the narrower effect parser, never its unverified targets.
            for f in hints.get((path_name, part), []):
                for _, entry in reversed(entries):
                    if entry["id"] != path["id"] or entry["text"] != part:
                        break
                    entry["condition"] = list(dict.fromkeys(entry["condition"] + f["condition"]))
    raw = master.get("raw", [])
    if MANA_MODEL:
        charger = next((m for m in rules["assist"]["mana"] if m["id"]==master["id"]),None)
        for kind,e in entries:
            if charger and kind=="마나충전":
                require(e["periodSec"]==charger["seconds"],"마나 충전 주기")
                value = charger["lv10"]
                e.update(values=[value], level=10, rate=value/charger["seconds"],originalText=e["text"],
                         text=re.sub(r"マナを【[^】]+】",f"マナを【{value:g}】",e["text"]))
    mana = [dict(id=e["id"], period=e["periodSec"], amount=e["values"][0], level=e["level"], text=e["text"])
            for kind, e in entries if kind == "마나충전" and e["rateUnit"] == "마나/초"]
    evasion = [dict(id=e["id"], tier=e["tier"], level=e["level"], value=e["values"][0], text=e["text"])
               for kind,e in entries if kind == "생존" and e.get("awakening") and e["effect"] == "회피" and e["values"]]
    rank = re.findall(r"自身が参加したフォースチェイン中、使用したマナクリスタルのRankが【(\d+)】増加",
                      " / ".join(descriptions["ability"]))
    if master["id"] in CRYSTAL["fcAfterCrystal"]:
        require(len(rank)==1, "FC 참가 시 크리스탈 Rank 증가 어빌리티 확인 필요")
    rank_attack = {}
    if rank:
        for name in set(BASE["crystals"].values()):
            gid = rules["fc"]["crystals"][name]["id"]
            require(gid in master["_rankGems"], f"{name} Rank 피해 계수 누락")
            rank_attack[gid] = int(rank[0])*master["_rankGems"][gid]
    return dict(entries=entries, unknown=list(dict.fromkeys(unknown)), complete=complete, states=states,
                rankAttack=rank_attack,
                effectTables=effect_tables,
                id=master["id"], element={1:"無",2:"火",3:"水",4:"土",5:"光",6:"闇"}.get(master.get("element_type")),
                evasion=evasion, mana=mana, stats=master["_stats"],
                basis=basis, abilityLevels=ability_levels, descriptions=descriptions, fcChanges=fc_changes, fcId=fc_id,
                crestSupply=master["_crestSupply"],
                shape=shape, attack=attack, damageError=damage_error,
                skillCharge=raw[23] if len(raw) > 23 else None,
                crest={2: "정열", 3: "충격"}.get(raw[25]) if len(raw) > 25 else None)


def resolve_role(row, manual, guide_tags, extracted, rules):
    if manual is not None:
        return manual
    excluded = row["id"] in rules["formation"]["excluded"]
    if guide_tags:
        roles = list(dict.fromkeys(t["role"] for t in guide_tags))
        return dict(name=row["name"], roles=roles, source="guide", ref="v16", recommend=not excluded)
    entries = extracted["entries"]
    main_heal = max((heal_scope(e) for kind, e in entries if kind == "회복" and e["source"] == "action"), default=0)
    support = {k for k, e in entries if e["target"] != "프론트"}
    front_support = any(k in ("화력 지원", "방어 보조", "프론트 비용 절감") and e["target"] == "프론트"
                        for k, e in entries)
    attack = extracted["shape"]
    if row["pos"] == "프론트":
        choices = [("탱커", any(k == "생존" and not e["fcDependent"] for k, e in entries)),
                   (attack, attack), ("조건부", any(k == "생존" for k, _ in entries))]
    elif row["pos"] == "백":
        choices = [("힐러", main_heal >= 2), ("보조 힐러", main_heal == 1),
                   ("방어력 감소", "방어력 감소" in support), ("공격력 감소", "공격력 감소" in support),
                   ("딜포터" if attack else "서포터", any(k == "화력 지원" and e["target"] in {"백", "전투", "아군"}
                                                       for k, e in entries)),
                   (attack, attack), ("프론트 지원", front_support)]
    else:
        choices = [("마나충전", any(k == "마나충전" and e["rate"] is not None for k, e in entries)),
                   ("마나환급", "마나환급" in support), ("문장수급", any(k == "문장수급" for k, _ in entries)),
                   ("프론트 지원", front_support),
                   ("토템", any(k in {"화력 지원", "방어 보조"} and e["source"] == "ability" for k, e in entries))]
    role = next((role for role, confirmed in choices if confirmed), "미확인")
    return dict(name=row["name"], roles=[role], source="inferred", ref="estimate-v1", recommend=not excluded and role != "미확인")


def heal_scope(evidence):
    return {"전체": 3, "주변 범위": 2, "1명": 1}.get(evidence["scope"], 0)



# Model 3. All rates below are fractions, except the percentages in source rows.
def critical(rate, damage):
    p = min(1, rate + CONV["critInclusive"]/CONV["perMille"]) if rate > 0 else 0
    return p, 1 + p * (damage - 1)


def integer_stat(base, delta):
    return floor(Decimal(str(base)) * (1 + Decimal(str(delta))))


def defence(down):
    return max(REF["minDef"], integer_stat(REF["enemyDef"], REF["defUp"] - down))


def crystal_state(gem, missing=0):
    b = gem["bonus"]
    rate = (b["basePercent"] + b["perMemberPoints"] * (PARTY["backFC"] - missing)) / 100
    return (rate, 0) if b["effect"] == "적 방어력 감소" else (0, rate)


def rank_damage_per_fc(x, gem):
    # Enemy state only. No caster stats, crit, weapon, skill buffs or drain.
    down, taken = crystal_state(gem)
    packet = x["rankAttack"][gem["id"]]
    return packet*REF["allTargetEnemies"]/ENEMIES*(1+taken)/sqrt(defence(down))


def crystal_unit_loss(gem, share):
    down, taken = crystal_state(gem)
    reduced, weak = crystal_state(gem, 1)
    return share * (1 - sqrt(defence(down)/defence(reduced)) * (1+weak)/(1+taken))


def away_loss(gem, role, crest, fc, *, share=1, base=False):
    if not fc or role in OFF["awayExclude"] or crest == gem["bonus"]["crest"]:
        return 0
    unit = crystal_unit_loss(gem, share)
    return unit if base else unit * AWAY_FACTOR


def reference_crystal_share(gem, fc_share):
    # §2-3 reference recipient: equal skill and FC coefficients, no
    # enhanced normals. Weight damage after integer DEF, not cast counts.
    down, taken = crystal_state(gem)
    on = (BASE["skill"]+BASE["fc"]*fc_share)*(1+taken)/sqrt(defence(down))
    off = BASE["fc"]*(1-fc_share)/sqrt(defence(0))
    return on/(on+off)


def combo_factor(rate):
    total = term = 1
    while rate > 0:
        term *= min(1, rate)
        total += term
        rate -= TIME["comboDecay"]
    return total


def normals(wt, combo=0, delay=0):
    period = TIME["normalSeconds"][str(wt)]
    return WINDOW / (period * (1 + delay)) * combo_factor(combo) if period else 0


def weights(fc_dealers, other_dealers):
    n = fc_dealers + other_dealers
    unit = PARTY["dealers"] / (fc_dealers*PARTY["fc"] + other_dealers*PARTY["nonFC"])
    return (unit*PARTY["fc"], unit*PARTY["nonFC"], (1-PARTY["dealers"])/(SIZE-n))


def healed(single, full):
    return full + single / SIZE


def refresh(text):
    return bool(re.search(r"重複(?:しない|不可|しません|せず)|重ね掛け不可|중첩(?:되지 않| 불가)", text))


def ticks(period):
    """The first event needs a complete cycle. Do not round at FC boundaries."""
    if period <= 0:
        return ()
    return tuple(period*i for i in range(1, floor(FIGHT/period)+1))


def casts(count):
    return ticks(WINDOW/count) if count else ()


def consume_timeline(grants, need, cap=None, times=None):
    """Grants at the forced cast itself can only pay for a later FC."""
    events = iter(sorted(grants))
    next_grant = next(events, None)
    held = 0
    rows = []
    for time in (FC_TIMES if times is None else times):
        while next_grant and next_grant[0] < time:
            held += next_grant[1]
            if cap is not None:
                held = min(cap,held)
            next_grant = next(events, None)
        used = need if held >= need else 0
        rows.append(dict(time=time, held=held, used=used, left=held-used))
        held -= used
    return rows


class CrestHistory:
    """FC checks precede that cast's grants. Units and receipt counts differ."""
    def __init__(self, crest, grants, cost=0, times=None):
        self.crest = crest
        self.grants = sorted(grants)
        self.cost = cost if crest == "충격" else 0
        self.fc = consume_timeline(((t,n) for t,n,_ in self.grants), self.cost, CREST["stackCap"], times)
        self.spans = []
        changes = defaultdict(float)
        for t,n,_ in self.grants:
            changes[t] += n
        for row in self.fc:
            changes[row["time"]] -= row["used"]
        held = last = 0
        for t,delta in sorted(changes.items()):
            self.spans.append((t-last,held))
            held = min(CREST["stackCap"],held+delta)
            last = t
        self.spans.append((FIGHT-last,held))
        self.mean = sum(seconds*n for seconds,n in self.spans)/FIGHT

    def uptime(self, need, at_fc=False):
        if at_fc:
            return sum(r["held"] >= need for r in self.fc)/max(1,len(self.fc))
        return sum(t for t,n in self.spans if n >= need)/FIGHT


def scaled(stacks, factor):
    if isinstance(stacks, list):
        return [(t, n*factor, duration) for t,n,duration in stacks]
    return stacks*factor


def capped_average(events):
    # Integrate each interval after combining all sources of one stat.
    changes = defaultdict(list)
    for t, value, duration, cap in events:
        if t < FIGHT and value:
            changes[t].append((value, cap, 1))
            if duration is not None and t+duration < FIGHT:
                changes[t+duration].append((-value, cap, -1))
    total = current = last = raw = 0
    caps = Counter()
    first_cap = None
    for t in sorted(changes):
        total += (t-last)*current
        for delta, cap, count in changes[t]:
            caps[cap] += count
            raw += delta
        limit = max((cap for cap in caps if caps[cap]>0), default=0)
        current = min(limit, max(0, raw))
        if first_cap is None and limit and current >= limit:
            first_cap = t
        last = t
    return (total+(FIGHT-last)*current)/FIGHT, first_cap


class Buffs:
    """Ordinary stacks, shared cumulative caps and per-kind maxima are separate."""
    def __init__(self):
        self.added, self.largest = Counter(), Counter()
        self.cumulative = Counter()
        self.events = defaultdict(list)
        self.cap_time = {}

    def put(self, kind, value, stacks=1, cap=None, unique=False):
        if cap is not None:
            if not isinstance(stacks, list):
                stacks = [(0, stacks, None)]
            self.events[kind].extend((t, value*n, duration, cap) for t,n,duration in stacks)
            self.cumulative[kind], self.cap_time[kind] = capped_average(self.events[kind])
        elif unique or kind.startswith("피해") or kind in ("받는 피해 증가", "받는 피해 감소"):
            self.largest[kind] = max(self.largest[kind], value * min(1, stacks))
        else:
            self.added[kind] += value * stacks

    def __getitem__(self, kind):
        return self.added[kind] + self.largest[kind] + self.cumulative[kind]

    def damage(self, skill_share):
        # Personal packets use 0 or 1. Party buffs use the recipient's mix.
        return sum(self[key] * (skill_share if key == "피해스킬" else 1)
                   for key in sorted(set(self.largest) | set(self.cumulative) | set(self.added))
                   if key.startswith("피해"))

    def packet(self, path):
        return self.damage(int(path in ("skill","fc")))


def gate(text):
    m = re.search(r"紋章：(情熱|衝撃)(?:を|が)?(\d+)(消費|以上)", text)
    if m:
        return ("정열" if m[1] == "情熱" else "충격", int(m[2]), m[3] == "消費")


def match_number(pattern, text, default=0):
    m = re.search(pattern, text)
    return float(m[1]) if m else default


def kind_of(e):
    key = e["effect"]
    if key == "스킬 차지" and "効率" in e["text"]:
        return "스킬 차지 효율"
    if key == "피해":
        # A skill as the trigger of a general 与ダメージUP is not a scope.
        if ("SKILLDAMAGEUP" in e.get("key", "") or
                re.search(r"スキル(?:(?:で)?与(?:える)?|による)?ダメージ", e["text"])):
            return key + "스킬"
        state = re.search(r"(\w{2})状態の敵", e["text"])
        if state:
            return key + state[1]
    return key


def average_stacks(count, seconds):
    return count * seconds / WINDOW


def skill_description(x, source):
    return " / ".join(x["descriptions"].get(source, []))


def timing_class(e):
    text = e["resolved"]
    if re.search(r"回発動するまで|回まで継続", text):
        return "spent"
    if re.search(r"弱点|紋章：(?:情熱|衝撃)の合計", e["triggerText"] + text):
        return "unknown"
    if e["durationSec"] is not None:
        return "timed"
    if "累積" in text or "永続" in text:
        return "persistent"
    if e["effect"] in (*POWER_BUFFS, "방어력", "회피", "최대 HP", "연격률", "받는 피해 감소", "스킬 차지 효율"):
        if "UP【" in text or "DOWN【" in text:
            return "unknown"
    return "passive" if e["source"] == "ability" else "instant"


def crest_uptime(held, need, external, survival=False):
    own = min(1,held/need)
    return own if survival else max(own,external)


def crest_event(text):
    m = re.search(r"紋章：(衝撃|情熱)(?:を消費したとき|が付与されたとき)", text)
    if m:
        return ("consume" if "消費" in m[0] else "grant", "충격" if m[1]=="衝撃" else "정열")


TRACKED_UNIQUES = {"blackBow":"漆黒の弓", "blackRifle":"漆黒のライフル", "deepRifle":"深蝕のライフル"}
INERT_EFFECT = dict(kind="none", target="none", trigger="none", duration=0, value=0, crest="")


def owned_weapon(weapon, owned):
    if owned is None or weapon["name"] not in TRACKED_UNIQUES.values() or weapon["name"] in owned:
        return weapon
    rare = dict(weapon, inactive=True)
    rare.pop("partyGrades", None)
    return rare


class Window:
    """Calculate triggers from the uncharged timetable, then update it once."""
    average_cumulative = True  # disabled only for the self-test comparison
    weight_crystal_loss = True  # disabled for comparisons through R3d
    timed_crests = True
    ordinary = True
    split_skill_buffs = True  # False only for comparisons through R3i
    timed_grant_stacks = True
    stable_reference = True
    rank_delta = True  # disabled for the R3l and earlier replays
    def __init__(self, x, pos, weapon, fc, shock, external_heals=0, section=None, lane=None, carry=None):
        self.x, self.pos, self.weapon, self.fc, self.shock = x, pos, weapon, fc, shock
        front_assist = "_slots" in x and lane=="프론트"
        self.times = ASSIST_TIMES if pos=="어시스트" and not front_assist else FC_TIMES
        self.section = section or (("P" if x["crest"] == "정열" else "S") if pos == "백" else "F" if pos == "프론트" else "A")
        self.lane = lane or pos
        self.carry = Counter(carry or {})
        self.histories = {}
        self.probe = False
        self.party = None
        self.consumption_rule = CREST["timedConsumption"].get(str(x["id"]))
        self.normal_rule = MODEL.get("conditionalUptime", {}).get(str(x["id"]))
        if self.normal_rule:
            require(0 <= self.normal_rule["uptime"] <= 1 and self.normal_rule["state"] in x["states"],
                    f'{x["id"]} 조건부 평타 발동률·상태 확인 필요')
        self.fc_timeline = []
        self.is_repeat = carry is not None
        self.before_fc, self.grants, self.consumed = Counter(), Counter(), Counter()
        self.stats = s = x["stats"]
        self.w = INERT_EFFECT if weapon.get("inactive") else REVIEW["weaponEffects"][weapon["name"]]
        self.personal = self.w.get("self", {})
        self.action = skill_description(x, "action")
        self.chain = skill_description(x, "force_chain")
        self.abilities = skill_description(x, "ability")
        self.book = s["weaponType"] == TIME["healingType"]
        self.base = TIME["charge"]/x["skillCharge"] if x["skillCharge"] else 0
        if self.action == "なし":
            self.base = 0
        self.skill = self.base
        self.hits = WINDOW*TIME["frontHitsPerSec"] if pos == "프론트" else 0
        self.delay = match_number(r"行動間隔が【([\d.]+)%】(?:増加|上昇)", self.abilities)/100
        self.trance = match_number(r"トランスを【([\d.]+)】付与", self.action)
        self.supply = Counter()
        self.states = {}
        self.received = 0
        self.unverified = set()
        self.normal = self.normal_count(s["combo"])
        self.p = critical(s["crit"] + MODEL["equipmentCrit"], s["critDamage"])[0]
        self.dodge = s["dodge"]
        self.self_rows = [e for k, e in x["entries"] if k in ("자기 강화", "본인 포함 강화", "생존")
                          or (k == "화력 지원" and e.get("ownIncluded") and e["effect"] == "스킬 차지")]
        self.update_rates(self.personal_buffs(permanent=True))
        self.count_supply()
        self.update_rates(self.personal_buffs())
        own = next((i for i,slot in enumerate(self.slots()) if slot["own"]), None)
        self.received = (self.heals()["received"][own] if own is not None else 0) + external_heals
        self.count_supply()
        b = self.personal_buffs()
        charge = self.personal.get("chargeOnGrant")
        self.weapon_charge = 0
        self.charge_grants = self.grants.copy()
        if charge:
            self.weapon_charge = average_stacks(self.grants[charge["crest"]], charge["duration"])*charge["value"]/100
        self.skill = self.base*(1+b["스킬 차지 효율"]+self.weapon_charge) + b["스킬 차지"]
        self.update_rates(b)
        self.refresh_grants()
        self.refresh_history()
        self.states = self.statuses()
        self.buffs = self.personal_buffs()
        self.update_rates(self.buffs)
        self.healing = self.heals()
        self.received = (self.healing["received"][own] if own is not None else 0) + external_heals
        if self.normal_rule:
            # The early pass used the uncharged skill count. Use the final
            # swing count for both the FC gate and the per-swing receipts.
            self.count_supply()
        else:
            self.refresh_grants()

    def normal_count(self, combo):
        if self.pos == "어시스트":
            return 0
        count = normals(self.stats["weaponType"], combo, self.delay)
        if self.ordinary and not self.book:
            # The cycle already includes the normal swing. Reserve only cast time.
            count *= max(0,1-(self.skill+self.fc)*TIME["ordinary"]["castSeconds"]/WINDOW)
        return count

    def update_rates(self, buffs):
        s = self.stats
        self.p, self.crit = critical(s["crit"] + MODEL["equipmentCrit"] + self.personal.get("crit", 0)
                                     + buffs["회심률"], s["critDamage"] + buffs["회심 피해"])
        self.normal = self.normal_count(s["combo"] + buffs["연격률"])
        self.dodge = s["dodge"] + buffs["회피"]

    def g(self, condition, survival=False, at_fc=False):
        if not condition:
            return 1
        crest, need, consume = condition
        if crest in self.histories:
            history = self.histories[crest]
            rate = history.uptime(need, at_fc or consume)
            if self.probe or survival:
                return rate
            return max(rate, CREST["override"].get(str(self.x["id"]), CREST["external"]))
        if (consume and at_fc and self.fc_timeline and crest == self.consumption_rule["crest"]
                and need == self.consumption_rule["need"]):
            return sum(row["used"] > 0 for row in self.fc_timeline)/len(self.fc_timeline)
        if consume and crest == "충격" and need == CREST["shock"]:
            return self.shock
        key = str(self.x["id"])
        fixed = CREST["fixedConsumption"].get(key)
        if consume and fixed and (crest, need) == (fixed["crest"], fixed["need"]):
            return fixed["uptime"]
        return crest_uptime((self.before_fc if at_fc else self.supply)[crest], need,
                            CREST["override"].get(key, CREST["external"]), survival)

    def refresh_grants(self):
        # Count receipts, not crest units. A supplier also receives its own
        # group grant. Never add the reference supplier a second time.
        self.grants.clear()
        supplied = False
        for item, n in self.supply_events():
            if "시작" in item["trigger"]:
                continue
            self.grants[item["crest"]] += n
            if (item["source"] == "FC추가효과" and item["crest"] == "정열"
                    and "백 전체" in item["target"] and n):
                supplied = True
        if self.section == "P" and self.pos == "백" and self.x["crest"] == "정열" and not supplied:
            self.grants["정열"] += BASE["fc"]*CONV["passionGrantsPerFC"]

    def state_attacks(self, state):
        duration, chance = self.x["states"][state]
        return self.normal*self.states.get(state, min(1, average_stacks(self.skill+self.fc, duration)*chance))

    def conditional_grant(self, trigger):
        return self.normal_rule is not None and trigger == self.normal_rule["trigger"]

    def enhanced(self, trigger):
        normal_attack = "通常攻撃" in trigger
        trigger = trigger.partition("【効果】")[0].split("【発動条件】")[-1]
        if re.search(r"紋章：(衝撃|情熱)が\d+以上", trigger) and "通常攻撃" not in trigger:
            self.unverified.add("반복 소비 시점 · "+trigger)
            return 0
        if "連撃時" in trigger:
            return min(self.normal, max(0, self.normal-self.normal_count(0)))
        if "常時発動" in trigger:
            return self.normal
        for state in self.x["states"]:
            if state in trigger:
                eligible = self.state_attacks(state)
                # Only successful replacements spend a swing in plain_coefficient().
                if normal_attack and self.normal_rule and state == self.normal_rule["state"]:
                    return eligible*self.normal_rule["uptime"]
                return eligible
        if "トランス" in trigger or "트랜스" in trigger:
            return min(self.normal, self.trance*(self.skill+self.fc))
        if "会心" in trigger or "회심" in trigger:
            return self.normal*self.p
        after = match_number(r"(?:通常攻撃|通常回復|평타 |통상 회복 )を?(\d+)", trigger)
        if after:
            return self.normal/(after+1)
        self.unverified.add(trigger)
        return CONV["unknown"]

    def supply_count(self, item):
        t = item["trigger"]
        if self.conditional_grant(t):
            u = self.normal_rule["uptime"]
            self.unverified.add(f"{t} · 사용자 결정으로 {u:.0%} 적용")
            return self.state_attacks(self.normal_rule["state"])*u
        if "전투 시작" in t:
            return 1
        if "처치" in t or "전투불능" in t:
            return CONV["kill"]
        if "강화" in t and "평타" in t or "강화 통상" in t or "트랜스" in t:
            return self.enhanced(t)
        if item["periodSec"]:
            return WINDOW/item["periodSec"]
        if "소비 시" in t and item["source"].startswith("어빌리티"):
            if "아군" in t:
                self.unverified.add(t)
                return 0
            return self.consumed["충격" if "충격" in t else "정열"]
        if "FC 참가" in t or "체인 스킬" in t:
            condition = gate(item["text"])
            if not condition:
                m = re.search(r"(정열|충격) (\d+)(?:개)? (소비|이상)", t)
                if m:
                    condition = m[1], int(m[2]), m[3] == "소비"
            if "빙정접" in t and "氷精蝶【永続】" not in self.abilities:
                self.unverified.add(t)
                return 0
            return self.fc*self.g(condition, at_fc=True)
        if "자신 외 아군의 스킬" in t:
            return (SIZE-1)*BASE["skill"]
        if "스킬 발동" in t:
            return self.skill+self.fc
        if "피해를 받을" in t:
            return self.hits*(1-self.dodge)
        if "회피" in t:
            return self.hits*self.dodge
        if "회심" in t:
            return (self.normal+self.skill+self.fc)*self.p
        if "회복을 받을" in t:
            return self.received
        if "HP " in t and "이하" in t:
            return CONV["hpShare"]
        if "평타" in t and "회마다" in t:
            return self.normal/match_number(r"평타 (\d+)", t, 1)
        if "연격" in t:
            return self.normal - self.normal_count(0)
        if "피해를 줄" in t:
            return self.normal+self.skill+self.fc
        self.unverified.add(t)
        return CONV["unknown"]

    def count_supply(self):
        self.before_fc.clear()
        self.before_fc.update(self.carry)
        self.consumed.clear()
        opening = self.personal.get("opening", 0)
        if not self.carry:
            self.before_fc[self.w["crest"]] += opening
        for item, n in self.supply_events(before=True):
            self.before_fc[item["crest"]] += n*item["amount"]
        self.supply = self.before_fc.copy()
        if self.fc and self.consumption_rule:
            crest = self.consumption_rule["crest"]
            self.fc_timeline = consume_timeline(self.grant_events(crest, units=True), self.consumption_rule["need"])
            self.before_fc[crest] = self.fc_timeline[0]["held"]
        for condition in {gate(p) for p in clauses(self.chain)}:
            if condition and condition[2] and (not self.timed_crests or condition[0]=="충격"):
                self.consumed[condition[0]] += self.fc*self.g(condition, at_fc=True)
        # Only FC awards and reactions to consumption enter after this check.
        for item, n in self.supply_events(before=False):
            self.supply[item["crest"]] += n*item["amount"]
        self.refresh_grants()
        self.refresh_history()

    def refresh_history(self):
        if self.timed_crests and not self.probe:
            self.histories["정열"] = CrestHistory("정열",self.own_grants("정열"),times=self.times)

    def own_grants(self, crest):
        if self.personal.get("opening") and self.w["crest"] == crest:
            yield 0,self.personal["opening"],0
        for item,n in self.supply_events():
            if item["crest"] == crest and n:
                for t,receipts in self.item_events(item,n):
                    yield t,receipts*item["amount"],receipts

    def supply_events(self, before=None):
        supply = self.x["crestSupply"]
        seen = set()
        for item in supply["self"] + supply["ally"]:
            if item["row"] in seen or not item["active"] or item["uncertain"]:
                continue
            late = item["source"] == "FC추가효과" or "소비 시" in item["trigger"] or "FC 참가" in item["trigger"]
            if before is not None and late == before:
                continue
            if self.carry and "시작" in item["trigger"]:
                continue
            seen.add(item["row"])
            target, crest, amount = item["target"], item["crest"], item["amount"]
            if item not in supply["self"] and ("제외" in target or "전체" not in target
                    or crest != self.x["crest"] or any(p in target and p != self.pos
                    for p in ("프론트", "백", "어시스트") if "프론트·백" not in target)):
                continue
            if not isinstance(amount, (float, int)):
                self.unverified.add(item["trigger"])
                continue
            chance = match_number(r"([\d.]+)[%％]\}?】?の確率", item["text"],
                                  match_number(r"발동 확률 ([\d.]+)%", item["trigger"], 100))/100
            n = self.supply_count(item)*chance
            limit = match_number(r"퀘스트당 최대 (\d+)회", item["trigger"])
            if limit:
                n = min(n, limit)
            yield item, n

    def item_events(self,item,n):
        trigger = item["trigger"]
        if "시작" in trigger:
            yield 0,n
            return
        forced = self.times if self.fc else ()
        if self.conditional_grant(trigger):
            # Weight each eligible swing. Thinning the clock would delay the first receipt.
            count = self.state_attacks(self.normal_rule["state"])
            times = casts(count)
        elif item["source"] == "FC추가효과" or "FC 참가" in trigger or "소비 시" in trigger:
            times,count = forced,self.fc
        elif item["periodSec"]:
            times,count = ticks(item["periodSec"]),WINDOW/item["periodSec"]
        elif "스킬 발동" in trigger and "자신 외" not in trigger:
            times,count = casts(self.skill)+forced,self.skill+self.fc
        elif "회심" in trigger:
            times,count = casts(self.normal)+casts(self.skill)+forced,self.normal+self.skill+self.fc
        else:
            count = self.supply_count(item)
            times = casts(count)
        left = match_number(r"퀘스트당 최대 (\d+)회",trigger,float("inf"))
        for t in sorted(times):
            if count and left>0:
                amount = min(left,n/count)
                yield t,amount
                left -= amount

    def grant_events(self, crest, units=False):
        """Time the same receipts used by refresh_grants. Multiple crests
        from one grant are a single event for on-receipt buffs."""
        if self.probe and crest in self.histories:
            for t,n,r in self.histories[crest].grants:
                if units or r:
                    yield t,n if units else r
            return
        supplied = False
        for item, n in self.supply_events():
            if item["crest"] != crest or not n:
                continue
            trigger = item["trigger"]
            if self.conditional_grant(trigger):
                for time, amount in self.item_events(item,n):
                    yield time, (item["amount"] if units else 1)*amount
                continue
            if "시작" in trigger:
                times, count = (0,), 1
            elif item["source"] == "FC추가효과" or "FC 참가" in trigger:
                times, count = self.times, self.fc
                if "백 전체" in item["target"]:
                    supplied = True
            elif "강화" in trigger and "평타" in trigger:
                count = self.enhanced(trigger)
                times = casts(count)
            elif item["periodSec"]:
                times, count = ticks(item["periodSec"]), WINDOW/item["periodSec"]
            elif "스킬 발동" in trigger:
                times = casts(self.skill) + (self.times if self.fc else ())
                count = self.skill+self.fc
            elif "회심" in trigger:
                times = casts(self.normal) + casts(self.skill) + (self.times if self.fc else ())
                count = self.normal+self.skill+self.fc
            else:
                count = self.supply_count(item)
                times = casts(count)
            if count:
                for time in times:
                    yield time, (item["amount"] if units else 1)*n/count
        if (not units and crest == "정열" and self.section == "P" and self.pos == "백"
                and self.x["crest"] == crest and not supplied):
            for time in FC_TIMES:
                yield time, CONV["passionGrantsPerFC"]

    def consumption_events(self, crest):
        if not self.fc:
            return []
        history = self.histories.get(crest)
        if history and history.cost:
            rows = history.fc
        elif self.fc_timeline and self.consumption_rule["crest"] == crest:
            rows = self.fc_timeline
        else:
            return [(t,self.consumed[crest]/self.fc) for t in self.times]
        return [(r["time"],1) for r in rows if r["used"]]

    def stack_events(self, e, survival=False):
        factor = self.activation(e, survival)
        if not factor or (e.get("lane") and e["lane"] != self.lane):
            return []
        t = e["triggerText"]
        forced = self.times if self.fc else ()
        skills = casts(self.skill) + forced
        event = crest_event(t)
        if e["source"] == "action":
            times = skills
        elif e["source"] == "force_chain" or e["fcDependent"]:
            times = forced
        elif event:
            mode, crest = event
            if "味方が" in t or "自身を除く" in t:
                self.unverified.add(t)
                return []
            if mode == "grant":
                return [(time, factor*n, e["durationSec"]) for time,n in self.grant_events(crest)]
            if MANA_MODEL:
                return [(t,factor*n,e["durationSec"]) for t,n in self.consumption_events(crest)]
            times = forced
            factor *= self.consumed[crest]/self.fc if self.fc else 0
        elif "通常攻撃" in t or "通常回復" in t:
            times = casts(self.enhanced(t))
        elif e.get("periodSec"):
            times = ticks(e["periodSec"])
        elif "会心" in t:
            # One roll per normal or skill cast, regardless of its HIT count.
            times = casts(self.normal) + skills
            factor *= self.p
        elif "スキル発動" in t:
            times = skills
        elif "開始" in t:
            times = (0,)
        else:
            # No invented allies or incoming buff frequency for unknown triggers.
            times = casts(self.count(e))
        condition = gate(t + e["resolved"])
        if e["fcDependent"] and condition and condition[0]=="정열" and "정열" in self.histories:
            floor_rate = 0 if self.probe or survival else CREST["override"].get(str(self.x["id"]),CREST["external"])
            return [(r["time"], e["probability"]*(1 if r["held"]>=condition[1] else floor_rate),e["durationSec"])
                    for r in self.histories["정열"].fc if self.fc]
        return [(time, factor, e["durationSec"]) for time in times]

    def count(self, e, midpoint=False):
        t, body = e["triggerText"], e["sourceText"]
        ratio = TIME["midpoint"]/WINDOW if midpoint else 1
        skill = self.base if midpoint else self.skill
        fc = 0 if midpoint else self.fc
        if e.get("lane") and e["lane"] != self.lane:
            return 0
        if e["source"] == "action":
            return skill*ratio+fc
        if e["source"] == "force_chain" or e["fcDependent"]:
            # Slot 5 replaces a fallen back participant for the revive only.
            # Keep the normal FC count, consumption and other effects unchanged.
            if self.pos == "백" and not self.fc and e["effect"] == "소생":
                return BASE["fc"]
            # Midpoint is just after direct grants, before indirect crit rolls.
            return self.fc
        event = crest_event(t)
        if event:
            kind, crest = event
            if "味方が" in t or "自身を除く" in t:
                self.unverified.add(t)
                return 0
            if kind == "consume":
                return self.consumed[crest]
            if midpoint:
                natural = 0
                for item, n in self.supply_events():
                    if item["crest"] != crest or "시작" in item["trigger"]:
                        continue
                    if item["source"] != "FC추가효과":
                        natural += n
                return natural*ratio + self.grants[crest]-natural
            return self.grants[crest]
        if re.search("敵を倒|敵が戦闘不能", t):
            return CONV["kill"]
        if "戦闘不能" in t:
            return 0
        if re.search(r"紋章：(衝撃|情熱)を\d+消費", body) and "通常攻撃" in body:
            self.unverified.add("반복 소비 시점 · "+t)
            return 0
        if "通常攻撃" in t or "通常回復" in t or "トランス" in t or ("会心時" in t and "次回の通常" in body):
            return self.enhanced(t)*ratio
        if e.get("periodSec"):
            return WINDOW*ratio/e["periodSec"]
        if "常時発動" in t and "通常攻撃" in body and "スキルを" in e["text"]:
            return self.normal*ratio
        for state, (duration, chance) in self.x["states"].items():
            if state in t:
                return self.states.get(state, min(1, average_stacks(self.skill+self.fc, duration)*chance))
        if "会心" in t:
            return (self.normal*ratio + skill*ratio + fc)*self.p
        if "回避時" in t:
            return self.hits*self.dodge*ratio
        if "ダメージを受け" in t:
            return self.hits*(1-self.dodge)*ratio
        if "HP回復を受け" in t:
            return self.received*ratio
        if "回復を行った" in t:
            return (self.normal+skill)*ratio+fc
        if "自身以外" in t and "スキル発動" in t:
            return (SIZE-1)*BASE["skill"]*ratio
        if "スキル発動" in t:
            return skill*ratio+fc
        if "連撃時" in t:
            return (self.normal-self.normal_count(0))*ratio
        if "1人ごと" in e["text"] and "味方バック" in e["text"]:
            return PARTY["back"]
        if t and not gate(t) and not re.search(r"HP|開始|確率|常時", t):
            self.unverified.add(t)
            return CONV["unknown"]
        return 1

    def activation(self, e, survival=False):
        text = e["resolved"]
        cond = gate(e["triggerText"] + text)
        probability = e.get("probability")
        if probability is None:
            self.unverified.add(text)
            return 0
        total = match_number(r"紋章：情熱の合計が(\d+)以上", e["triggerText"]+text) if self.probe else 0
        if e["timing"] in ("spent", "unknown") and not total:
            self.unverified.add(text)
            return 0
        factor = self.g(cond, survival, at_fc=e["fcDependent"])*probability
        if total:
            factor *= sum(v>=total for v in self.fc_totals)/max(1,len(FC_TIMES))
        if re.search(r"HP[^、/]*?(?:以上|以下|ほど)", text):
            factor *= CONV["hpShare"]
        return factor

    def exposure(self, e, survival=False, instant=False):
        factor = self.activation(e, survival)
        if not factor:
            return 0
        duration = e["durationSec"]
        count = self.count(e, midpoint=e["timing"] == "persistent")
        if instant or duration is None:
            return factor * count
        if e["source"] == "action" and e.get("supportFC"):
            return factor * average_stacks(count, duration) + self.fc * self.fc_status_delta(e, survival)
        return factor * average_stacks(count, duration)

    def fc_status_delta(self, e, survival):
        probability, duration = e["probability"], e["durationSec"]
        for change in e["supportFC"]:
            g = self.g(gate(change["text"]), survival, at_fc=True)
            if change["field"] == "durationSec":
                duration += g*(change["value"] - duration)
            else:
                probability += g*(change["value"] - probability)
        return (probability*duration - e["probability"]*e["durationSec"])/WINDOW

    def personal_buffs(self, permanent=False):
        b = Buffs()
        for e in self.self_rows:
            kind = kind_of(e)
            if not e["values"] or kind in ("도발", "대신 받기", "배리어", "자힐"):
                continue
            if permanent and (e["source"] != "ability" or e["triggerText"] or e.get("durationSec")):
                continue
            text = e["resolved"]
            survival = kind in ("최대 HP", "방어력", "회피", "받는 피해 감소") or self.book
            cap = match_number(r"累積\s*/\s*最大([\d.]+)%", text)
            n = (self.stack_events(e, survival) if cap and self.average_cumulative else
                 self.exposure(e, survival, instant=kind == "스킬 차지"))
            if not n:
                continue
            if "1ごとに" in text:
                crest = re.search(r"紋章：(衝撃|情熱)1ごとに", text)
                if crest:
                    family = "충격" if crest[1]=="衝撃" else "정열"
                    history = self.histories.get(family)
                    n = scaled(n, history.mean if history else self.supply[family]*TIME["midpoint"]/WINDOW)
                else:
                    self.unverified.add(text)
                    continue
            if kind.startswith("피해") and kind not in ("피해", "피해스킬"):
                active = self.states.get(kind[2:], 0)
                if not active:
                    continue
                n = scaled(n, active)
                if cap and self.average_cumulative:
                    # State uptime scales the capped result, not the number of grants.
                    cap *= active
            b.put(kind, e["values"][0]/100, n, cap/100 if cap else None, kind=="공격력" and refresh(text))
        return b

    def statuses(self):
        # A state can have several overlapping sources. Cap each enemy after
        # adding all attempts. Self states and non-control debuffs use the
        # same FC success/failure mixture, without duplicating control rows.
        totals = defaultdict(lambda: [0.0]*ENEMIES)
        for state, (duration, probability) in self.x["states"].items():
            if state in OFF["control"]:
                continue
            seconds = (self.skill+self.fc)*duration
            for part in clauses(self.chain):
                changed = match_number(re.escape(state) + r"(?:の付与秒数|の効果時間)?が【([\d.]+)秒】", part)
                if changed:
                    seconds += self.fc*self.g(gate(part), at_fc=True)*(changed-duration)
            size = ENEMIES if "自身に"+state in self.action else enemy_count(self.action)
            for i in range(size):
                totals[state][i] += seconds*probability/WINDOW
        for k, e in self.x["entries"]:
            if k != "행동 제한":
                continue
            exposure = self.exposure(e, survival=self.pos == "프론트")
            size = enemy_count(e["text"], e["scope"])
            if "通常攻撃" in e["sourceText"]:
                size = enemy_count(e["sourceText"])
            for i in range(size):
                totals[e["state"]][i] += exposure
        self.state_targets = {k:[min(1,x) for x in v] for k,v in totals.items()}
        result = {k:sum(v)/ENEMIES for k,v in self.state_targets.items()}
        self.control = sum(r*OFF["control"].get(k,0) for k,r in result.items())
        return result

    def slots(self):
        return self.x.get("_slots") or recipients(self.pos,self.fc,self.x["role"])

    def distribution(self, e, fc=False):
        """One weight per combatant. FC may change the size of a random draw."""
        slots = self.slots()
        text = e["resolved"]
        eligible = [i for i,slot in enumerate(slots)
                    if e["target"] in ("아군","전투",slot["position"])
                    and not (slot["own"] and ("自身以外" in text or "自身を除く" in text))
                    and ("武器：" not in text or slot["weapon"])]
        if "_slots" in self.x:
            target = re.search(r"([火水土光闇無・]+)属性の味方",e.get("targetText",text))
            if target:
                eligible = [i for i in eligible if slots[i]["element"] in target[1]]
        if self.probe and "参加した味方" in text:
            eligible = [i for i in eligible if PARTY["front"] <= i < PARTY["front"]+PARTY["backFC"]]
        if e.get("ownIncluded") and "自身と味方" in text:
            eligible.extend(i for i,slot in enumerate(slots) if slot["own"] and i not in eligible)
        if e["selector"] == "highest":
            # Highest ATK is the first eligible FC dealer in the reference party.
            eligible = [max(eligible, key=lambda i:slots[i]["weight"])] if eligible else []
        count = e["targetCount"] or (1 if e["scope"] == "1명" else len(eligible))
        if fc and e["selector"] == "random":
            count = match_number(r"対象が(\d+)体に変化", self.chain, count)
        fraction = min(1,count/len(eligible)) if eligible else 0
        return [fraction if i in eligible else 0 for i in range(SIZE)]

    def cleanse(self, rows, slots):
        # Incoming control is independent of the caster's own enemy debuffs.
        # One ally can only recover the uptime actually lost in this window.
        duration = CLEANSE["durationSec"]
        active = min(1, CLEANSE["eventsPerAlly"]*duration/WINDOW)
        risk = OFF["control"]
        mean = sum(risk.values())/len(risk)
        remaining = duration*CLEANSE["remainingShare"]/WINDOW
        casts = removed = 0
        saved = [0.0]*len(slots)
        for kind, e in rows:
            if kind != "해제":
                continue
            n = self.exposure(e, instant=True)
            if not n:
                continue
            casts += n
            state = e["cleanseState"]
            if state and state not in risk:
                continue  # Burn has no control loss in this model.
            weights = ([float(slot["own"]) for slot in slots] if e["target"]=="자신"
                       else self.distribution(e, e["fcDependent"]))
            chance = active/len(risk) if state else active
            # A targeted cleanse searches all eligible allies before falling
            # back to a plain heal. It still removes at most one ally's status.
            if e["afflictedFirst"] and e["targetCount"]==1:
                chance = 1-(1-chance)**sum(w>0 for w in weights)
            for i, share in enumerate(weights):
                hits = n*share*chance
                removed += hits
                saved[i] += hits*remaining*risk.get(state, mean)
        gains = [1/(1-min(v, active*mean))-1 for v in saved]
        return casts, removed, gains

    def heals(self):
        normal = self.normal if self.book else 0
        single, full, units, skill_units, hp = normal, 0, normal, 0, 0
        for body in self.x["descriptions"]["ability"]:
            if "通常回復を" not in body:
                continue
            n = self.enhanced(body)
            all_targets = "味方全体" in body
            if "魅了" in body and "通常回復の【" not in body:
                units -= n
                single -= n
                continue
            rate = match_number(r"(?:回復倍率が|通常回復の)【([\d.]+)%】", body, 100)/100
            units += n*(rate*(SIZE if all_targets else 1)-1)
            if all_targets:
                single -= n
                full += n
        received = [healed(single,full)]*SIZE
        for k, e in self.x["entries"]:
            if k != "회복" or not e["values"] or "通常回復を" in e["sourceText"] or "対象がいない" in e["text"]:
                continue
            if e.get("lane") and e["lane"] != self.lane:
                continue
            n = self.exposure(e, True, instant=True)
            share = 1 if "_slots" in self.x else element_share(e["resolved"], self.section)
            weights = self.distribution(e, e["fcDependent"])
            targets = sum(weights)
            for i, weight in enumerate(weights):
                received[i] += n*share*weight
            if targets <= 1:
                single += n*share*targets
            elif targets == SIZE:
                full += n*share
            rate = e["values"][0]/100
            total = rate*n
            if e["source"] == "action":
                changed = match_number(r"回復倍率が【([\d.]+)%】", self.chain)
                if changed:
                    total += self.fc*(changed/100-rate)
            if "最大HP" in e["text"]:
                hp += total*targets*share
            else:
                skill_units += total*targets*share
        return dict(single=single, full=full, perTarget=sum(received)/SIZE, received=received,
                    normalUnits=units, skillUnits=skill_units, hp=hp)

    def gate_at_cast(self, condition, index):
        mean = self.g(condition,at_fc=True)
        if not condition or index is None:
            return mean
        crest,need,consume = condition
        history = self.histories.get(crest)
        if history and history.fc:
            # Keep the external floor, distributing it only among unmet casts.
            own = history.uptime(need,True)
            if history.fc[index]["held"] >= need:
                return 1
            return (mean-own)/(1-own) if own<1 else 0
        if consume and self.fc_timeline and need==self.consumption_rule["need"] and crest==self.consumption_rule["crest"]:
            return int(bool(self.fc_timeline[index]["used"]))
        return mean

    def coefficient(self, single=False, index=None):
        attack = self.x["attack"]
        raw = (attack["allTargets"]/ENEMIES/100) if attack else 0
        variant = raw
        for change in self.x["fcChanges"]:
            if not attack:
                self.unverified.add(self.chain)
                continue
            value = change["rate"] * (1 if attack["split"] else attack["targets"])/ENEMIES
            g = self.gate_at_cast(change["condition"],index)
            if change["state"]:
                g *= self.states.get(change["state"], 0)
            variant += (value-variant)*g
        # Keep D on the original three-enemy scale. Only the single-target
        # ranking weights secondary enemies, after applying the reach limit.
        if attack:
            limit = OFF["skillTargetLimits"].get(str(self.x["id"]), {}).get("targets", ENEMIES)
            split = attack["split"]
            original = 1 if split else attack["targets"]
            targets = min(limit, attack["targets"])
            if ALL_TARGET_WHATIF and self.x["id"] in REF["allTargetIds"]:
                require(not split and "敵全体" in attack["text"] and original==ENEMIES,
                        "전체공격 비교 대상의 스킬 범위 확인 필요")
                # Both FC variants inherit action reach. Normal attacks do not.
                targets = REF["allTargetEnemies"]
            reach = single_target_share(targets, split) if single else (1 if split else targets)
            fc_reach = reach
            if single:
                # A range conversion can have a different gate from the
                # multiplier change. It affects only the forced FC cast.
                for clause in clauses(self.chain):
                    if re.search(r"敵.*にダメージを与える攻撃に変化", clause):
                        changed = min(limit, enemy_count(clause))
                        uptime = self.gate_at_cast(gate(clause),index)
                        fc_reach += (single_target_share(changed, split, caster=self.x["id"])-fc_reach)*uptime
            raw *= reach/original
            variant *= fc_reach/original
        paths = dict(skill=self.skill*raw, fc=self.fc*variant, normal=0)
        a, b = targeting_ratio(self.x["id"])
        fa, fb = fc_targeting_ratio(self.x["id"])
        if index is not None:
            paths["fc"] *= fa/fb
            return paths,0
        enhanced = 0
        for body in self.x["descriptions"]["ability"]:
            if "通常攻撃" not in body:
                continue
            if "通常攻撃のダメージ倍率が" in body:
                rate = match_number(r"通常攻撃のダメージ倍率が【([\d.]+)%】", body)
                n = self.enhanced(body)
                enhanced += n
                paths["normal"] += n*rate/100/ENEMIES
            for m in TOTAL.finditer(body):
                if m[3] is None:
                    self.unverified.add(body)
                    continue
                repeats, split, targets = attack_shape(body)
                if single:
                    targets = single_target_share(enemy_count(body) if split else targets, split)
                n = self.enhanced(body)
                rate = float(m[3])
                for extra in clauses(body):
                    changed = match_number(r"ダメージ倍率が【([\d.]+)%】に変化", extra)
                    if changed:
                        rate += (changed-rate)*self.g(gate(extra))
                paths["normal"] += n*rate/100*targets*repeats/ENEMIES
                enhanced += n
        plain = self.plain_coefficient(enhanced)
        paths["normal"] += plain
        if a != b or fa != fb:
            paths = {k:v*(fa/fb if k=="fc" else a/b) for k,v in paths.items()}
        return paths, enhanced

    def plain_coefficient(self, enhanced):
        # The full enhanced packet is already in paths, including any repeats.
        # Each replacement spends one attack, regardless of hit or target count.
        if not self.ordinary or self.book:
            return 0
        return max(0,self.normal-enhanced)*TIME["ordinary"]["rate"]/ENEMIES

    def personal_result(self, gem):
        s, b = self.stats, self.buffs
        downdef, taken = crystal_state(gem)
        attack = BASE["attack"] + b["공격력"] + self.personal.get("attack", 0)
        atk = integer_stat(s["attack"], attack)
        power = integer_stat(s["attack"], attack+b["회복량"])
        coefficients, enhanced = self.coefficient()
        modifier = 1 + taken + b.packet("skill")
        fallback = MODEL["weapons"]["self"][self.weapon["grade"]] if self.w["kind"] == "추격 공격" and self.weapon_stacks(self.section) > 0 and sum(coefficients.values()) else 1
        base_damage = atk/sqrt(defence(downdef))*self.crit*fallback
        fc_share = 1 if self.x["id"] in CRYSTAL["fcAfterCrystal"] else CRYSTAL["fcShare"]
        skill_bonus = CHARACTER_BONUS.get(str(self.x["id"]), {}).get("damage", 0)
        rank_per_fc = 0
        if self.rank_delta and self.fc and self.x["rankAttack"]:
            rank_per_fc = rank_damage_per_fc(self.x,gem)
        def damage_by_path(rates,single=False):
            on_share = fc_share
            if MANA_MODEL and self.fc and self.x["attack"] and (self.x["fcChanges"] or single):
                # The enhanced cast and the even cast need not coincide.
                casts_fc = [self.coefficient(single,i)[0]["fc"] for i in range(len(self.times))]
                rates["fc"] = sum(casts_fc)/len(casts_fc)
                if fc_share!=1 and rates["fc"]:
                    on_share = sum(casts_fc[1::2])/sum(casts_fc)
            paths = {k:v*base_damage*(1+taken+b.packet(k)) *
                     (1+skill_bonus if k in ("skill","fc") else 1) for k,v in rates.items()}
            # Average two completed hits. The off hit keeps non-crystal modifiers
            # and uses its own integer DEF, including for splash and FC drain.
            unbuffed = 0
            if rates["fc"] and fc_share != 1:
                off = rates["fc"] * (atk/sqrt(defence(0))*self.crit*fallback) * (1+b.packet("fc")) * (1+skill_bonus)
                unbuffed = off*(1-on_share)
                paths["fc"] = unbuffed + paths["fc"]*on_share
            if rank_per_fc:
                paths["crystalRank"] = rank_per_fc*self.fc
            return paths, unbuffed
        damage_paths, unbuffed = damage_by_path(coefficients)
        coefficient = sum(coefficients.values())
        plain = self.plain_coefficient(enhanced)
        numerator, denominator = targeting_ratio(self.x["id"])
        plain *= numerator/denominator
        plain_damage = plain*base_damage*(1+taken+b.packet("normal"))
        D = sum(damage_paths.values())
        share = 1-unbuffed/D if D else 0
        single_parts = {}
        ranked_paths = damage_paths
        if self.pos == "백" and self.x["role"] == "단일딜":
            weighted, _ = self.coefficient(single=True)
            single_paths, unbuffed = damage_by_path(weighted,True)
            ranked = sum(single_paths.values())
            ranked_paths = single_paths
            single_parts = dict(singleTargetD=ranked, singleTargetCoefficients=weighted,
                                withoutSplashCrystalShare=share)
            share = 1-unbuffed/ranked if ranked else 0
        drain = dict.fromkeys(coefficients, 0)
        hp = integer_stat(s["hp"], b["최대 HP"])
        armor = max(REF["minDef"], integer_stat(s["defence"], b["방어력"]+self.personal.get("defence", 0)))
        effective = hp
        for k, e in self.x["entries"]:
            if k != "생존" or e["effect"] not in ("자힐", "배리어") or not e["values"]:
                continue
            rate = e["values"][0]/100
            if "与えたダメージ" in e["text"]:
                path = "fc" if e["fcDependent"] else "normal" if "通常攻撃" in e["sourceText"] else "skill"
                if e["source"] == "action":
                    # The forced use repeats the original action's drain too.
                    for key in ("skill","fc"):
                        drain[key] += damage_paths[key]*rate*ENEMIES
                elif self.count(e) and (not e.get("lane") or self.lane == e["lane"]):
                    packet = damage_paths[path] - (plain_damage if path=="normal" else 0)
                    drain[path] += packet*rate*ENEMIES*self.g(gate(e["resolved"]), True, e["fcDependent"])
            elif "最大HP" in e["text"]:
                effective += hp * rate * self.exposure(e, True, instant=True)
                if e["source"] == "action" and e["effect"] == "자힐":
                    changed = match_number(r"最大HP【([\d.]+)%】分の回復に変化", self.chain)
                    if changed:
                        effective += hp * (changed/100-rate)*self.fc
            else:
                self.unverified.add(e["resolved"])
        effective += sum(drain.values())
        E = effective*sqrt(armor)/(1-self.dodge)/(1-b["받는 피해 감소"])
        if self.pos == "프론트":
            E /= 1-self.control
        heal = self.healing
        H = (heal["normalUnits"]+heal["skillUnits"])*power*self.crit + hp*heal["hp"]
        return dict(**single_parts, D=D, E=E, H=H, atk=atk, armor=armor, hp=hp, power=power, enhanced=enhanced,
                    coefficient=coefficient, skillDamageBonus=skill_bonus, modifier=modifier, p=self.p, C=self.crit, dodge=self.dodge,
                    skill=self.skill, fc=self.fc, normals=self.normal, healing=heal, received=self.received, supply=dict(self.supply),
                    states=dict(self.states), stateTargets=self.state_targets, control=self.control,
                    coefficients=coefficients, damagePaths=damage_paths, fcCrystalShare=fc_share,
                    skillDamageShare=skill_damage_share(ranked_paths),
                    plainNormalD=plain_damage, enhancedNormalD=damage_paths["normal"]-plain_damage,
                    crystalDamageShare=share, rankedFcOff=unbuffed,
                    passionMean=self.histories["정열"].mean if "정열" in self.histories else 0,
                    passionFC=[r["held"] for r in self.histories["정열"].fc] if "정열" in self.histories else [],
                    drain=drain, lane=self.lane,
                    beforeFC=dict(self.before_fc), grants=dict(self.grants), consumed=dict(self.consumed),
                    fcTimeline=self.fc_timeline, cumulativeCapSec=b.cap_time,
                    weaponCharge=self.weapon_charge, chargeGrants=dict(self.charge_grants), personalBuffs={k:b[k] for k in sorted(set(b.added)|set(b.largest)|set(b.cumulative))})

    def weapon_stacks(self, section):
        spec = self.w
        if spec["kind"] == "none":
            return 0
        trigger = spec["trigger"]
        if trigger == "consume":
            n = self.consumed[spec["crest"]]
            if MANA_MODEL and spec["duration"]:
                return sum(rate*min(FIGHT-t,spec["duration"]) for t,rate in self.consumption_events(spec["crest"]))/FIGHT
        elif trigger == "grant":
            if self.timed_grant_stacks and spec.get("stackOnReceipt"):
                history = self.histories.get(spec["crest"]) if self.probe else None
                grants = history.grants if history else sorted(self.own_grants(spec["crest"]))
                return receipt_stacks(grants,spec["need"],spec["duration"])
            grants = self.grants[spec["crest"]]
            n = grants * self.g((spec["crest"], spec["need"], False))
            if self.probe and spec["crest"] in self.histories:
                history = self.histories[spec["crest"]]
                held = n = 0
                for t,units,receipts in history.grants:
                    if held >= spec["need"]:
                        n += receipts * min(spec["duration"],FIGHT-t)/FIGHT
                    held = min(CREST["stackCap"],held+units)
                return n
        elif trigger == "period":
            n = WINDOW/spec["period"]
        elif trigger == "crit":
            n = (self.normal+self.skill+self.fc)*self.p
        elif trigger == "healed":
            n = self.healing["perTarget"]
        elif trigger == "kill":
            n = CONV["kill"] * spec["chance"]
        else:
            n = 1
        return average_stacks(n, spec["duration"]) if spec["duration"] else n

    def grant_times(self, e, count):
        """A count is per window, except opening and limited grants."""
        t = e["triggerText"]
        forced = self.times if self.fc else ()
        if "開始" in t:
            return [(0,count)]
        if e["source"] == "action":
            times,rate = casts(self.skill)+forced,self.skill+self.fc
        elif e["fcDependent"] or crest_event(t):
            times,rate = forced,self.fc
        elif e.get("periodSec"):
            times,rate = ticks(e["periodSec"]),WINDOW/e["periodSec"]
        elif "通常" in t:
            rate = self.enhanced(t)
            times = casts(rate)
        else:
            rate = self.count(e)
            times = casts(rate)
        return [(s,count/rate) for s in times] if rate else []

    def support(self, section, gem, missing=False, weapon_only=False, damage_party=None, gift_sink=None):
        # Keep all seven recipients separate. Enemy effects apply to each
        # recipient, so simultaneous boosts combine before averaging.
        rows = [] if weapon_only else self.x["entries"]
        slots = self.slots()
        buffs = [Buffs() for _ in slots]
        survival_rows = [[] for _ in slots]
        crest_totals = [0.0]*PARTY["backFC"]
        gifts = [[] for _ in range(PARTY["back"])]
        reference = self.party and self.party[gem["bonus"]["crest"]]
        damage_party = damage_party or reference
        def give(j, times, value, fraction, opening=False):
            if not fraction:
                return
            for t,receipts in times:
                gifts[j].append((t,value*receipts*fraction,receipts*fraction))
            if j < len(crest_totals) and opening:
                crest_totals[j] += sum(n for _,n in times)*fraction*value*WINDOW/FIGHT
        crest_attempts = repeated_attempts = 0
        reductions = [[] for _ in range(ENEMIES)]
        # A conditional follow-up cannot supply its own prerequisite.
        attack_down = [0.0]*ENEMIES
        def needs_down(e):
            return "攻撃力DOWNが付与" in e["resolved"]
        for k, e in rows:
            if k == "공격력 감소" and e["values"] and not needs_down(e):
                uptime = self.exposure(e)
                for i in range(enemy_count(e["resolved"], e["scope"])):
                    attack_down[i] = min(1, attack_down[i]+uptime)
        revives = 0
        revive = OFF["revive"]
        vulnerability = [0]*ENEMIES
        damage_down = mana = opening_mana = refund = periodic = crest_units = 0
        weapon_stacks = self.weapon_stacks(section)
        spec = self.w
        fallback = 0
        if spec["kind"] == "문장 부여":
            if reference and spec["target"] in ("백","아군"):
                if spec["crest"] == reference.crest and weapon_stacks:
                    times = weapon_grants(spec)
                    for j in range(len(gifts)):
                        if "_slots" in self.x and spec.get("element") and spec["element"]!=reference.members[j].x["crest"]:
                            continue
                        give(j,times,spec["value"],1,True)
            elif weapon_stacks > 0:
                fallback = MODEL["weapons"]["ally"][self.weapon["grade"]]
        elif spec["kind"] != "추격 공격":
            for i, (slot, buff) in enumerate(zip(slots, buffs)):
                if spec["target"] in ("아군", "회복한 대상", slot["position"]):
                    stacks = (average_stacks(self.healing["received"][i], spec["duration"])
                              if spec["trigger"] == "healed" else weapon_stacks)
                    if "cap" in spec and self.average_cumulative:
                        if spec["trigger"] == "consume":
                            if MANA_MODEL:
                                stacks = [(t,rate,spec["duration"]) for t,rate in self.consumption_events(spec["crest"])] if stacks else []
                            else:
                                stacks = [(t,stacks,spec["duration"]) for t in self.times] if stacks else []
                        else:
                            raise ValueError(f"누적 무기 발동 시점 확인 필요: {spec['trigger']}")
                    buff.put(spec["kind"], spec["value"]/100, stacks,
                             spec["cap"]/100 if "cap" in spec else None)

        for k, e in rows:
            if k == "소생" and e["target"] in ("아군","전투","백","프론트"):
                # A fallen ally is assumed available at the midpoint. The
                # event, lane and pre-cast crest condition still have to fire.
                revives += min(revive["opportunities"], self.exposure(e, instant=True))
                continue
            if k not in ("화력 지원", "방어 보조", "회복 대상 강화", "방어력 감소", "공격력 감소",
                         "받는 피해 증가", "문장수급", "마나충전", "마나 보조", "마나환급", "개막 마나"):
                continue
            if not e["values"] or (e.get("lane") and e["lane"] != self.lane):
                continue
            kind, text = kind_of(e), e["resolved"]
            value = e["values"][0]
            cap = match_number(r"累積\s*/\s*最大([\d.]+)%", text)
            timed_cap = cap and self.average_cumulative and e["target"] != "적"
            n = (self.stack_events(e) if timed_cap else
                 self.exposure(e, instant=kind in ("스킬 차지", "배리어") or k == "문장수급"))
            if not n:
                continue
            if not timed_cap and e.get("fcMagnitude") and value and e.get("durationSec"):
                boost = e["fcMagnitude"]
                n += self.fc * self.g(gate(boost["text"]), at_fc=True) * (boost["value"]/value-1) * e["durationSec"]/WINDOW
            if k == "개막 마나":
                # Keep the one-off amount separate from recurring sources.
                if not self.is_repeat:
                    opening_mana += value*n
                continue
            if "마나" in k:
                mana += value*n
                if k == "마나환급":
                    refund += value*n
                if k == "마나충전":
                    periodic += value*n/WINDOW
                continue
            if k == "문장수급":
                if e["target"] in ("아군", "백", "전투") and kind.startswith(gem["bonus"]["crest"]):
                    # Crest value saturates for each actual FC recipient, once.
                    # "Fewest crests" is spread over tied eligible recipients.
                    repeats = e["repeats"]
                    if "付与回数が増加" in e["sourceText"]:
                        self.unverified.add("레드스타 추가 부여 횟수")
                    crest_attempts += n*repeats
                    if repeats > 1:
                        repeated_attempts += n*repeats
                    distribution = self.distribution(e, e["fcDependent"])
                    times = self.grant_times(e,n*repeats) if reference else []
                    target = re.search(r"([火水土光闇無・]+)属性の味方",e.get("targetText",text))
                    for j in range(len(gifts)):
                        fraction = distribution[PARTY["front"]+j]
                        if reference:
                            if target and reference.members[j].x["element"] not in target[1]:
                                continue
                            # The party timeline already includes the caster's own grants.
                            if gift_sink is None or not slots[PARTY["front"]+j]["own"]:
                                give(j,times,value,fraction)
                        if j < len(crest_totals):
                            once = reference and "開始" in e["triggerText"]
                            crest_totals[j] += value*n*repeats*fraction*(WINDOW/FIGHT if once else 1)
                continue
            value /= 100
            if e["target"] == "적":
                targets = enemy_count(text, e["scope"])
                for i in range(targets):
                    active = n
                    if needs_down(e):
                        active *= sum(attack_down)/ENEMIES if "ランダム" in text else attack_down[i]
                    if kind == "공격력 감소":
                        damage_down += value*active/ENEMIES
                    if kind == "방어력 감소":
                        reductions[i].append((value, active))
                    if kind == "받는 피해 증가":
                        vulnerability[i] = max(vulnerability[i], value*min(n, 1))
                continue
            if kind.startswith("피해") and kind not in ("피해", "피해스킬"):
                active = self.states.get(kind[2:], 0)
                if not active:
                    continue
                n = scaled(n, active)
                if timed_cap:
                    cap *= active
            share = 1 if "_slots" in self.x else element_share(e.get("targetText", text), section)
            # Use separate applications when the forced cast changes magnitude,
            # duration or target count. Never apply a replacement twice.
            applications = [(n,value,e["fcDependent"])]
            if not timed_cap and e["source"] == "action" and (e.get("fcReplacement") or e["selector"]=="random"):
                original = n/(self.skill+self.fc) if self.skill+self.fc else 0
                applications = [(self.skill*original,value,False)]
                changed = e.get("fcReplacement")
                g = self.g(changed["condition"], at_fc=True) if changed else 0
                applications.append((self.fc*(1-g)*original,value,True))
                if changed:
                    applications.append((average_stacks(self.fc*g, changed["duration"]),
                                         changed["value"]/100, True))
            for stacks, magnitude, forced in applications:
                if not stacks:
                    continue
                distribution = self.distribution(e, forced)
                for i, (slot,buff) in enumerate(zip(slots,buffs)):
                    if not distribution[i]:
                        continue
                    if slot["own"] and not (e.get("ownIncluded") or k == "회복 대상 강화"
                                            or e["linkedHeal"] or e["targetCount"]):
                        continue
                    if slot["own"] and self.pos=="프론트" and k=="방어 보조":
                        continue  # already in the tank's E
                    amount = scaled(stacks, distribution[i])
                    if not timed_cap and k == "회복 대상 강화" and "回復を行った" in e["triggerText"]:
                        amount = average_stacks(self.healing["received"][i]*e["probability"], e["durationSec"] or WINDOW)
                    if kind in ("방어력", "최대 HP", "받는 피해 감소", "배리어"):
                        survival_rows[i].append((text,kind,magnitude,amount,cap/100 if cap else None))
                    else:
                        ceiling = cap*(share if timed_cap else 1)/100 if cap else None
                        buff.put(kind, magnitude, scaled(amount, share), ceiling,
                                 kind=="공격력" and refresh(text))

        crest_units = sum(min(1, v/CONV["crestNeed"]) for v in crest_totals)
        down, taken = crystal_state(gem, int(missing))
        ref_def, ref_taken = crystal_state(gem)
        def enemy_state(armor, bonus):
            return [(def_ratio(ref_def, armor, parts), max(bonus, v)) for parts, v in zip(reductions, vulnerability)]
        enemy = enemy_state(down, taken)
        full = enemy_state(ref_def, ref_taken) if missing and self.weight_crystal_loss else None
        reference_share = reference_crystal_share(gem, CRYSTAL["fcShare"]) if self.weight_crystal_loss else 1
        skill_count = BASE["skill"] + BASE["fc"]
        ref_crit = BASE["crit"]+MODEL["equipmentCrit"]
        base_c = critical(ref_crit, BASE["critDamage"])[1]
        per_target = []
        for i,(slot,b) in enumerate(zip(slots, buffs)):
            # The last back slot has no forced cast. It still receives the
            # crystal on all its damage, even when the supplier skips FC.
            late = slot["own"] and self.x["id"] in CRYSTAL["fcAfterCrystal"]
            share = 1 if late or i >= PARTY["front"]+PARTY["backFC"] else reference_share
            attack = 1 + b["공격력"]/(1+BASE["attack"])
            c = critical(ref_crit+b["회심률"], BASE["critDamage"]+b["회심 피해"])[1]/base_c
            skills = 1 + (BASE["skill"]*b["스킬 차지 효율"] + b["스킬 차지"])/skill_count
            scope = {}
            skill_share = 1
            if b["피해스킬"] and self.split_skill_buffs:
                target = self if slot["own"] else damage_party.damage_members[i]
                skill_share = target.personal_result(gem)["skillDamageShare"]
                scope = dict(skillDamageShare=skill_share, skillBuff=b["피해스킬"],
                             skillRecipient=target.x["id"])
            bonus = b.damage(skill_share)
            modifier = sum(r*(1+v+bonus) for r, v in enemy)/ENEMIES/(1+ref_taken)
            if full is not None:
                # Weight only the marginal 4 -> 3 member change. Keep the
                # support's own DEF reductions, including integer thresholds.
                intact = sum(r*(1+v+bonus) for r,v in full)/ENEMIES/(1+ref_taken)
                modifier = intact + share*(modifier-intact)
            gain = attack*c*skills*modifier-1
            ehp = survival_ratio(b, survival_rows[i], section)
            if self.pos != "프론트" and not weapon_only:
                ehp /= 1-self.control
            per_target.append(dict(**slot, **scope, damage=gain, crystalDamageShare=share, survival=ehp/(1-damage_down)-1,
                                   attack=b["공격력"], charge=b["스킬 차지"], efficiency=b["스킬 차지 효율"],
                                   crit=b["회심률"], healCount=self.healing["received"][i]))
        # Uniform draw among the other combatants. Keep the recovered
        # share separate from buffs and crystal factors to avoid compounding.
        candidates = [p for p in per_target if not p["own"]]
        # A wipe prevented is worth more than the raw recovery. Keep the
        # actual trigger count for party calculations and weight only its value.
        weighted = revives * revive["weight"]
        credit = weighted / len(candidates) if candidates else 0
        remaining = (WINDOW-TIME["midpoint"])/WINDOW
        restored = weighted * revive["restoredHp"]/SIZE
        retained = credit * remaining * sum(p["weight"] for p in candidates)
        direct = sum(p["weight"]*p["damage"] for p in per_target)
        for p in candidates:
            if revives:
                p["damage"] += credit * remaining
                p["survival"] += credit * revive["restoredHp"]
        cleanse_casts, cleansed, gains = self.cleanse(rows, slots)
        for p, gain in zip(per_target, gains):
            if cleanse_casts:
                p["cleanseSurvival"] = gain
                p["survival"] += gain
        survival = sum(p["survival"] for p in per_target)/SIZE
        # One extra mana advances 1/cost casts, irrespective of the baseline count.
        mana_unit = PARTY["dealers"]/skill_count/gem["cost"]
        mana_g = mana*mana_unit
        opening_g = opening_mana*mana_unit
        opening_window_g = opening_g*OPENING_SHARE
        party_share = sum(p["weight"]*p["crystalDamageShare"] for p in per_target) if self.weight_crystal_loss else 1
        unit_loss = crystal_unit_loss(gem, party_share)
        crest_g = crest_units*unit_loss*(1 if self.timed_crests else CREST["external"])
        extra = 0
        if gift_sink is not None:
            gift_sink.extend(gifts)
        elif reference and any(gifts):
            for slot, delta in zip(per_target[PARTY["front"]:],reference.compare(self,gem,gifts)):
                slot["crestEffect"] = delta
                extra += slot["weight"]*delta["damage"] + delta["party"]
        damage = (1+direct)*(1+crest_g)-1 + mana_g + opening_window_g + fallback + retained
        damage += extra
        return dict(G=damage, survival=survival, support=damage+survival/EXCHANGE,
                    partyCrystalShare=party_share, crestUnitLoss=unit_loss, crestRecipientG=extra,
                    cleanseCasts=cleanse_casts, cleanseCount=cleansed, cleanseEhp=sum(gains)/SIZE,
                    reviveCount=revives, reviveDamage=retained, reviveSurvival=restored,
                    reviveEhp=restored+EXCHANGE*retained, defenseDown=reductions, attackDownUptime=attack_down,
                    recipients=per_target, mana=mana_g, crest=crest_g, refund=refund, periodic=periodic,
                    openingMana=opening_mana, openingManaG=opening_g, openingManaWindowG=opening_window_g,
                    direct=direct, weaponStacks=weapon_stacks, fallback=fallback,
                    crestTotals=crest_totals, crestAttempts=crest_attempts, repeatedAttempts=repeated_attempts)


def skill_damage_share(paths):
    total = sum(paths.values())
    return (paths["skill"] + paths["fc"]) / total if total else 0


def receipt_stacks(grants, need, duration):
    """Integrate each qualifying application independently, including overlaps."""
    held = seconds = 0
    for time, units, receipts in grants:
        if held >= need:
            seconds += receipts*max(0,min(duration,FIGHT-time))
        held = min(CREST["stackCap"],held+units)
    return seconds/FIGHT


def weapon_grants(spec):
    if spec["trigger"] == "start":
        return [(0,1)]
    if spec["trigger"] == "period":
        return [(t,1) for t in ticks(spec["period"])]
    return []  # No kills on the reference enemy.


class CrestParty:
    """Marginal damage with/without one source on an identical grant clock."""
    unique_armor = True

    def __init__(self, section, crest, sections, estimates, equipment):
        self.section, self.crest = section, crest
        self.members = []
        self.cache = {}
        for j,role in enumerate(CREST["referenceRoles"][section]):
            i = next(i for i in sections[section][role] if estimates[i]["crest"] == crest)
            key = "fcScore" if j < PARTY["backFC"] else "backScore"
            self.members.append(estimates[i]["_windows"][key])
        require(len(self.members) == PARTY["back"],"문장 기준 백 인원")
        fronts = [estimates[sections["F"][role][0]]["_windows"]["fcScore"]
                  for role in PARTY["skillBuffFrontRoles"]]
        self.bind(fronts, equipment)

    def bind(self, fronts, equipment):
        crest = self.crest
        self.damage_members = fronts + self.members
        require(len(self.damage_members) == SIZE, "스킬 피해 기준 인원")
        # One active copy per party (e.g. m_enchantment_details 72).
        # The FC participant precedes the reserve in reference order.
        self.grant_owners = {}
        for member in self.members:
            if member.w["trigger"] == "grant":
                self.grant_owners.setdefault(member.w["family"],member)
        self.cloak = None
        if self.unique_armor and crest=="충격":
            require(equipment["cloak"]["secondImpactCore"]==CREST["impactCloak"]["family"],"E15 망토 확인")
            # The healer takes the elemental cloak. E15 gives the second
            # cloak to an FC support with a shock cost.
            self.cloak = next((w for w in self.members if w.fc and
                               w.x["role"] not in HEAL_ROLES | DEALER_ROLES and
                               any(c and c[0]==crest and c[2] for c in map(gate,clauses(w.chain)))),None)

    def histories(self, source, gifts):
        common = []
        seen = set()
        for w in self.members:
            spec = w.w
            if spec["kind"] != "문장 부여" or spec["crest"] != self.crest or spec["target"]=="프론트":
                continue
            if spec["family"] in seen or spec == source.w:
                continue  # count each party weapon once, never its own counterfactual
            seen.add(spec["family"])
            common.extend((t,spec["value"]*n,n) for t,n in weapon_grants(spec))
        result = []
        for j,w in enumerate(self.members):
            events = list(w.own_grants(self.crest)) + common
            for other in self.members:
                if other is w or other.x["id"] == source.x["id"]:
                    continue
                # The reference healer's all-back grant is already included
                # among her own grants. Other recipients receive it once.
                for item,n in other.supply_events():
                    if item["crest"] == self.crest and "백 전체" in item["target"]:
                        events.extend((t,item["amount"]*r,r) for t,r in other.item_events(item,n))
            if w.x["id"] != source.x["id"] or source.w["kind"] == "문장 부여":
                events.extend(gifts[j])
            cost = self.cost(w)
            result.append(CrestHistory(self.crest,events,cost))
        return result

    def cost(self, w):
        return max((c[1] for c in map(gate,clauses(w.chain))
                    if w.fc and c and c[0]==self.crest and c[2]), default=0)

    def conditioned(self, base, histories, totals):
        w = copy(base)
        w.probe, w.party, w.fc_totals = True, None, totals
        if w.w["trigger"] == "grant" and self.grant_owners.get(w.w["family"],base) is not base:
            w.w = dict(w.w,target="none")
        w.unverified = set()
        w.histories = histories
        w.grants, w.consumed = base.grants.copy(), base.consumed.copy()
        charge = w.personal.get("chargeOnGrant")
        for crest,history in histories.items():
            w.grants[crest] = sum(n for t,units,n in history.grants if t<FIGHT)*WINDOW/FIGHT
            if history.cost:
                w.consumed[crest] = sum(bool(r["used"]) for r in history.fc)*WINDOW/FIGHT
                if "_slots" in w.x and w.consumption_rule and crest == w.consumption_rule["crest"]:
                    w.fc_timeline = history.fc
            if charge and charge["crest"] == crest:
                w.weapon_charge = sum(n*min(FIGHT-t,charge["duration"]) for t,_,n in history.grants)*charge["value"]/100/FIGHT
        w.states = w.statuses()
        b = w.personal_buffs()
        w.skill = w.base*(1+b["스킬 차지 효율"]+w.weapon_charge)+b["스킬 차지"]
        w.update_rates(b)
        w.states = w.statuses()
        w.buffs = w.personal_buffs()
        w.update_rates(w.buffs)
        w.healing = w.heals()
        return w

    def measure(self, base, gem, history, totals):
        key = base.x["id"],tuple(history.grants),totals
        if key in self.cache:
            return self.cache[key]
        w = self.conditioned(base,{self.crest:history},totals)
        own = ranking_damage(w.personal_result(gem))
        # Only direct buffs/debuffs: never recurse into another grant.
        party = w.support(self.section,gem,damage_party=self)["direct"]
        party += self.cloak_gain(base,history)
        self.cache[key] = own,party
        return own,party

    def cloak_gain(self, base, history):
        if base is not self.cloak:
            return 0
        armor = CREST["impactCloak"]
        active = sum(min(armor["duration"],FIGHT-r["time"]) for r in history.fc if r["used"])/FIGHT
        return sum(s["weight"]*armor["efficiency"]*active*BASE["skill"]/
                   (BASE["skill"]+(BASE["fc"] if j<PARTY["backFC"] else 0))
                   for j,s in enumerate(base.slots()[PARTY["front"]:]))

    def compare(self,source,gem,gifts):
        before = self.histories(source,[[] for _ in self.members])
        after = self.histories(source,gifts)
        def totals(histories):
            return tuple(sum(h.fc[i]["held"] for h in histories[:PARTY["backFC"]])
                         for i in range(len(FC_TIMES)))
        first,last = totals(before),totals(after)
        for w,a,b in zip(self.members,before,after):
            d0,g0 = self.measure(w,gem,a,first)
            d1,g1 = self.measure(w,gem,b,last)
            yield dict(id=w.x["id"], heldBefore=a.mean, heldAfter=b.mean,
                       beforeFC=[r["held"] for r in a.fc], afterFC=[r["held"] for r in b.fc],
                       spent=[r["used"] for r in b.fc], damage=d1/d0-1 if d0 else 0, party=g1-g0)


def survival_ratio(base, rows, section):
    # A restricted damage reduction and an unrestricted defence buff must
    # coexist only for recipients who actually qualify for both.
    elements = CONV["familyElements"]
    families = {section:1} if section in elements else {"P":CONV["familyShare"], "S":1-CONV["familyShare"]}
    total = 0
    for family, share in families.items():
        for element in elements[family]:
            b = Buffs()
            for text, kind, value, stacks, cap in rows:
                attrs = re.search(r"([火水土光闇無・]+)属性の味方", text)
                if not attrs or element in attrs[1]:
                    b.put(kind,value,stacks,cap)
            hp = 1+base["최대 HP"]+b["최대 HP"]+b["배리어"]
            armor = 1+base["방어력"]+b["방어력"]
            reduction = max(base["받는 피해 감소"], b["받는 피해 감소"])
            total += share/len(elements[family])*hp*sqrt(armor)/(1-reduction)
    return total


def element_share(text, section):
    m = re.search(r"([火水土光闇無・]+)属性の味方", text)
    if not m:
        return 1
    family = "P" if m[1][0] in "火水土" else "S"
    share = int(section==family) if section in ("P", "S") else CONV["familyShare"]
    return share * len(m[1].split("・"))/CONV["elements"]


def recipients(pos, fc, role):
    third = int(pos == "백" and role in DEALER_ROLES and not fc)
    count = PARTY["backDealers"]
    dealer, extra, other = weights(count, third)
    slots = []
    for i in range(SIZE):
        back = i >= PARTY["front"]
        j = i-PARTY["front"]
        is_dealer = back and j < count
        last = i == SIZE-1
        own = (pos == "프론트" and not i) or (pos == "백" and
               (last if not fc else j == (0 if role in DEALER_ROLES else count)))
        weapon = CONV["weaponRecipients"]
        eligible = back and (j < weapon["dealer"] or count <= j < count+weapon["otherBack"])
        weight = dealer if is_dealer else extra if last and third else other
        slots.append(dict(position="백" if back else "프론트", own=own, dealer=is_dealer or bool(last and third),
                          weapon=eligible, weight=weight))
    return slots


def def_ratio(reference, base, reductions):
    # Fractional uptime is a mixture of integer DEF states, never a fractional DEF.
    states = [(base, 1)]
    for value, count in reductions:
        if count >= 1:
            states = [(d+value*count, p) for d, p in states]
        else:
            states = [(d+v, p*q) for d, p in states for v, q in ((0, 1-count), (value, count)) if q]
    return sum(p*sqrt(defence(reference)/defence(d)) for d, p in states)


def assessment(x, window):
    checks = []
    for item in x["crestSupply"]["conditions"]:
        condition = gate(item["text"])
        status, reason = UNKNOWN, "조건 미확인"
        if condition and item["active"]:
            crest, need, consume = condition
            at_fc = item["source"] == "FC추가효과"
            n = (window.before_fc if at_fc else window.supply)[crest]
            status = SELF if n >= need else EXTERNAL
            rate = window.g(condition, at_fc=at_fc)
            reason = f"자급 {n:.2f}개 / 필요 {need}개 · 적용률 {rate:.1%}"
            if crest in window.histories:
                history = window.histories[crest]
                status = SELF if history.uptime(need,at_fc)>=rate else EXTERNAL
                held = " / ".join(f"{r['held']:g}" for r in history.fc)
                basis = f"FC 직전 {held}개" if at_fc else f"{FIGHT}초 평균 {history.mean:.2f}개"
                reason = f"{basis} · 필요 {need}개 · 적용률 {rate:.1%}"
            if consume and at_fc and window.fc_timeline:
                held = " / ".join(f"{r['held']:g}" for r in window.fc_timeline)
                reason = f"FC 직전 {held}개 · 필요 {need}개 · 적용률 {rate:.1%}"
        checks.append(dict(row=item["row"], status=status, reason=reason))
    verdict = {c["status"] for c in checks}
    return dict(checks=checks, status=next((s for s in (EXTERNAL, UNKNOWN, SELF) if s in verdict), UNKNOWN),
                allyRows=[e["row"] for e in x["crestSupply"]["ally"] if e["active"] and not e["uncertain"]])


def estimate(pos, primary_role, extracted, weapon_evidence, rules, *, secondary=(), owned_uniques=None):
    x = extracted
    cid, crest = x["id"], x["crest"]
    x["role"] = primary_role
    section = {"프론트":"F", "어시스트":"A", "백":"P" if crest=="정열" else "S"}[pos]
    w = choose_weapon(weapon_evidence, crest, cid)
    require(w, f"{cid} 무기 없음")
    w = owned_weapon(w, owned_uniques)
    w.update(standaloneGrade=w["grade"], indexKind="self" if w["effect"]=="추격 공격" else "party")
    if w["trigger"] == "조건부":
        w["crestCheck"] = dict(reason=" · ".join(w["condition"]))
    evidence = []
    conflicts = []
    for k, e in x["entries"]:
        table = x["effectTables"][e["id"]]
        entry = dict(e, kind=k, displayText=display_text(e["text"], table), stacking=stacking(e))
        for key in ("sourceText", "triggerText", "lane", "resolved", "targetText"):
            entry.pop(key, None)
        entry.update(originalText=e.get("originalText",entry["text"]), text=entry["displayText"])
        evidence.append(entry)
        if e.get("durationSec") and e.get("key"):
            stem = e["key"].split(":")[0].rpartition(".")[0]
            values, _ = effect_values(table, stem+".DURATION")
            if len(set(values)) == 1 and values[0] != e["durationSec"]:
                conflicts.append(f"{stem} · 설명 {e['durationSec']:g}초 / 효과 {values[0]:g}초")
    for change in x["fcChanges"]:
        evidence.append(dict(kind="피해", effect="FC 계수", source="force_chain", level=x["basis"]["skillLevel"],
                             id=x["fcId"], key=change["key"], values=change["values"], unit="%",
                             text=f"FC {change['rate']:.1%}", originalText=change["text"]))
    evidence.append(dict(w, kind="무기", displayText=w["text"], stacking=stacking(w)))
    if x["rankAttack"] and Window.rank_delta:
        amounts = {name:rank_damage_per_fc(x,gem) for name,gem in rules["fc"]["crystals"].items()
                   if gem["id"] in x["rankAttack"]}
        detail = " · ".join(f"{name} {value:,.2f}" for name,value in amounts.items())
        evidence.append(dict(kind="피해", effect="크리스탈 Rank 추가 피해", source="model", id="Rank +3",
                             text=f"참가 1회당 {detail}. "+CRYSTAL["rankUnknown"], values=list(amounts.values())))
    units = (["마나/초", "동점"] if primary_role=="마나충전" else ["마나/FC", "동점"] if primary_role=="마나환급"
             else ["줄 원점수", "동점 기준"])
    windows = {}
    for key, fc in (("fcScore", BASE["fc"]), ("backScore", 0)):
        if pos == "프론트" and key == "backScore":
            windows[key] = windows["fcScore"]
            continue
        windows[key] = Window(x, pos, w, fc, CREST["uptime"])
    if pos == "프론트":
        windows["frontWithout"] = Window(x, pos, w, 0, CREST["uptime"])
    on = windows["fcScore"]
    unknown = list(x["unknown"])
    if on.w.get("stackOnReceipt"):
        unknown.append("칠흑의 너클 중첩 상한 미확인")
    if x["stats"]["weaponType"] in TIME["provisional"]:
        unknown.append("평타 주기 미확인")
    if conflicts:
        unknown.extend("불일치 · "+msg for msg in dict.fromkeys(conflicts))
    return dict(id=cid, role=primary_role, secondary=list(secondary), section=section, weapon=w, crest=crest,
                basis=x["basis"], abilityLevels=x["abilityLevels"], manaGrowth=x["mana"], growthEvasion=x["evasion"],
                skillCharge=dict(raw=x["skillCharge"]), crestAssessment=assessment(x, on), changes=[],
                units=units, backUnits=units, unknown=unknown, evidence=evidence, familyScores={}, indexScores={},
                crystal=dict(crest=crest, default=BASE["crystals"]) if pos=="백" else None,
                partyParts={}, _windows=windows)


def piece(window, section, gem):
    role = window.x["role"]
    args = gem, role, window.x["crest"], window.pos == "백" and window.fc
    result = window.personal_result(gem)
    result.update(window.support(section, gem))
    share = result["crystalDamageShare" if role in DEALER_ROLES else "partyCrystalShare"]
    unit_loss = away_loss(*args, share=share if window.weight_crystal_loss else 1, base=True)
    loss = unit_loss * AWAY_FACTOR
    result["weaponG"] = window.support(section, gem, weapon_only=True)["G"]
    result.update(baseL=unit_loss, L=loss)
    if loss and role not in DEALER_ROLES:
        away = window.support(section, gem, missing=True)
        # Missing one member is already priced into this DEF/recipient state.
        # The extra penalty is in party damage units, outside the buffs.
        result.update(awayCrystalG=away["G"], awayG=away["G"]-(loss-unit_loss),
                      awayRecipients=away["recipients"])
    return result


def average_parts(parts):
    first = parts[0]
    if isinstance(first, dict):
        return {k:average_parts([p[k] for p in parts]) for k in first if all(k in p for p in parts)}
    if isinstance(first, list):
        return [average_parts(list(col)) for col in zip(*parts)]
    if type(first) in (int, float):
        return sum(parts)/len(parts)
    return first


def collect_parts(e, gems, healers, party):
    windows = e.pop("_windows")
    for key, window in windows.items():
        has_shock = any(c and c[1:] == (CREST["shock"], True) and c[0] == "충격"
                        for c in map(gate, clauses(window.chain + " / " + window.abilities)))
        needs_heals = not window.book and any("회복을 받을" in r["trigger"]
                                             for r in window.x["crestSupply"]["self"])
        lanes = {entry["lane"] for _,entry in window.x["entries"] if entry.get("lane")}
        lanes.add(window.pos)
        sections = BASE["crystals"] if window.pos == "백" else (e["section"],)
        for section in sections:
            contexts = e["partyParts"].setdefault(section, {})
            by_gem = {}
            selected = {"F":"프론트","A":"어시스트"}.get(section,"백")
            cache = {}
            for name, gem in gems.items():
                n = healers[name] if needs_heals else 0
                def evaluate(lane, shock):
                    token = (n,lane,shock)
                    if token not in cache:
                        cache[token] = (window if not n and lane==window.lane and section==window.section
                                        and window.shock==shock else
                                        Window(window.x,window.pos,window.weapon,window.fc,shock,n,section,lane))
                    w = cache[token]
                    w.party = party
                    part = piece(w,section,gem)
                    if w.fc and not w.fc_timeline and w.supply != w.before_fc and any(w.consumed.values()):
                        # Counterfactual second window. Nothing from it feeds
                        # the first-window score, and opening grants do not recur.
                        repeated = Window(w.x,w.pos,w.weapon,w.fc,shock,n,section,lane,carry=w.supply)
                        part["nextFC"] = dict(beforeFC=dict(repeated.before_fc), consumed=dict(repeated.consumed),
                                              states=dict(repeated.states), weaponStacks=repeated.weapon_stacks(section))
                    e["unknown"].extend(f"발동 미확인 · {s}" for s in sorted(w.unverified))
                    if needs_heals and key=="fcScore" and lane==selected and shock==window.shock:
                        e["crestAssessment"] = assessment(w.x,w)
                    return part
                paths = {}
                for lane in sorted(lanes):
                    path = evaluate(lane,window.shock)
                    if has_shock:
                        path["shock100"] = evaluate(lane,CREST["pairUptime"])
                    paths[lane] = path
                p = dict(paths[selected])
                if len(paths)>1:
                    p["fcPaths"] = paths
                by_gem[name] = p
            contexts[key] = by_gem
    e["unknown"] = list(dict.fromkeys(e["unknown"]))


def model_role(e):
    role = e["role"]
    if role in TANK_ROLES and role != "딜탱" and set(e["secondary"]) & SUPPORT_ROLES:
        return "탱포터"
    return role


def ranking_damage(p):
    return p.get("singleTargetD", p["D"])


def raw_score(e, p, baseline, damage_base, key, before=False):
    role = model_role(e)
    g, survival = p["G"], p["survival"]
    loss = 0 if before else p["L"]
    if role in DEALER_ROLES:
        fc, third, other = weights(PARTY["backDealers"], int(not p["fc"] and e["section"] in ("P","S")))
        weight = other if e["section"]=="F" else (fc if p["fc"] else third)
        main = weight*ranking_damage(p)/damage_base if damage_base else 0
        support = g if role=="딜포터" else p["weaponG"]
        tie = p["E"] if role=="딜탱" else survival if role=="딜포터" else g
        return [main+support-loss, tie]
    utility = sum(any(v["effect"] == k and (p["fc"] or not v.get("fcDependent"))
                      for v in e["evidence"]) for k in OFF["tieOnly"])
    if role in HEAL_ROLES or role == "탱포터":
        stat = "H" if role in HEAL_ROLES else "E"
        main = 100*p[stat]/baseline[stat] if baseline[stat] else 0
        if role == "탱포터":
            main *= MODEL["exchange"]["tankSurvivalWeight"]
        return [main + 100*EXCHANGE*p["support"], p["E"] if stat=="E" else utility]
    if role in TANK_ROLES:
        return [p["E"], g+survival]
    if role == "공격력 감소":
        return [survival, g]
    if role in ("마나충전", "마나환급"):
        return [p["periodic" if role=="마나충전" else "refund"], 0]
    return [p.get("awayG", g) if loss else g, survival]


def index_scale(reference):
    # A zero contribution can be a tiny residual of (1+G)-1.
    return 100/reference if reference > 1e-9 else 0


def line_indices(members, parts, guide, key, aoe=None):
    eligible = [i for i in members if key != "frontWithout" or i != OFF["frontRequired"]]
    eligible = eligible or list(members)
    anchor = next((i for i in guide if i in eligible), None)
    guided = anchor is not None
    if not anchor:
        role = model_role(next(iter(members.values())))
        stat = "H" if role in HEAL_ROLES else "E" if role in TANK_ROLES and role!="딜탱" else "D"
        anchor = max(eligible, key=lambda i: ranking_damage(parts[i]) if stat=="D" else parts[i][stat])
    initial = anchor
    damage_base = aoe if aoe is not None else ranking_damage(parts[initial])
    def score(i, before=False):
        return raw_score(members[i], parts[i], parts[anchor], damage_base, key, before)
    if not guided:
        anchor = max(eligible, key=lambda i: score(i, True))
        if aoe is None:
            damage_base = ranking_damage(parts[anchor])
            # Replacing the strongest D with the support-heavy winner's D can
            # reverse the result. Break that cycle at the original damage scale.
            if (Window.stable_reference and role in DEALER_ROLES and anchor != initial
                    and (not damage_base or max(eligible,key=lambda i:score(i,True)) != anchor)):
                damage_base = ranking_damage(parts[initial])
    reference = score(anchor, True)[0]
    if not index_scale(reference):
        # A guide anchor can lose its only trigger when it sits out the FC.
        alternate = max(eligible,key=lambda i:score(i,True))
        if index_scale(score(alternate,True)[0]):
            anchor, guided = alternate, False
            reference = score(anchor, True)[0]
    if all(parts[i]["L"] and score(i)[0] <= 0 for i in eligible):
        reference = 0  # No viable home or visiting reference after the away cost.
    result = {}
    for i in members:
        raw, before = score(i), score(i, True)
        p = parts[i]
        scale = index_scale(reference)
        result[i] = dict(score=[raw[0]*scale, raw[1]], raw=raw, beforeAway=[before[0]*scale, before[1]],
                         anchor=anchor, guided=guided, reference=reference, damageReference=damage_base,
                         loss=(before[0]-raw[0])*scale,
                         grade=members[i]["weapon"]["grade"], scale=scale)
    return result


def evenly_spaced(n):
    return tuple(FIGHT*(i+.5)/n for i in range(n))


def fc_scenarios(n):
    """Mix whole fights, including zero paired casts when front mana is scarce."""
    low = floor(n)
    return [dict(count=k,weight=round(w,10),times=evenly_spaced(k))
            for k,w in ((low,1-(n-low)),(low+1,n-low)) if w]


def mana_budgets(estimates,rules):
    a, crystals = rules["assist"], rules["fc"]["crystals"]
    costs = {crystals[name]["cost"] for name in BASE["crystals"].values()}
    require(len(costs)==1,"백 크리스탈 비용 일치")
    cost = costs.pop()
    button = crystals[a["supplyCrystal"]]["cost"]
    gemma = estimates[a["slots"][1][0]]
    refund, = [e["values"][0] for e in gemma["evidence"] if e["kind"]=="마나환급"]
    rates = {m["id"]:m for m in a["mana"]}
    budgets = []
    # Keep the original six keys and the reference party (key 0) stable.
    chargers = a["slots"][2]
    require(len(chargers)==2 and set(chargers)==set(rates) and a["manaStacks"],"마나 충전역 중첩 기준")
    for active in [[i] for i in chargers] + [[],chargers]:
        source = dict(chargers=active) if len(active)>1 else dict(charger=active[0] if active else None)
        natural = FIGHT/MODEL["time"]["manaRegenSec"]
        periodic = sum((FIGHT*rates[i]["lv10"]/rates[i]["seconds"] for i in active),0)
        for gem in (True,False):
            presses = MODEL["time"]["gemmaPresses"] if gem else 0
            net = natural+periodic-presses*(button-refund)
            n = round(net/cost,10)
            require(n>=1,"백 FC 최소 1회 필요")
            scenarios = fc_scenarios(n)
            budgets.append(dict(key=str(len(budgets)),**source,gemma=gem,seconds=FIGHT,
                                natural=natural,periodic=periodic,presses=presses,spent=presses*button,
                                refund=presses*refund,cost=cost,net=net,count=n,scenarios=scenarios,
                                fcShare=sum(s["weight"]*(s["count"]//2) for s in scenarios)/n))
    return budgets


@contextmanager
def fight_clock(count, presses):
    global FC_TIMES, ASSIST_TIMES
    saved = FC_TIMES, ASSIST_TIMES, BASE["fc"], CRYSTAL["fcShare"]
    try:
        FC_TIMES, ASSIST_TIMES = evenly_spaced(count), evenly_spaced(presses)
        BASE["fc"] = count*WINDOW/FIGHT
        CRYSTAL["fcShare"] = (count//2)/count if count else 0
        yield
    finally:
        FC_TIMES, ASSIST_TIMES, BASE["fc"], CRYSTAL["fcShare"] = saved


def mix_fights(a,b,q):
    # Complete both fights before averaging. Do not interpolate event times
    # or merge a fifth consumption into the preceding fourth event.
    if type(a) in (int,float) and type(b) in (int,float):
        return a if a==b else a*(1-q)+b*q
    if isinstance(a,dict) and isinstance(b,dict):
        result = {}
        for key in dict.fromkeys([*a,*b]):
            x,y = a.get(key,0),b.get(key,0)
            if key in ("fcTimeline","beforeFC","afterFC","passionFC","spent") and isinstance(x,list):
                result[key] = x if q<.5 else y
            else:
                result[key] = mix_fights(x,y,q)
        if "damagePaths" in a and "damagePaths" in b:
            result["fcScenarios"] = [dict(weight=weight,fc=p["fc"],fcTimeline=p["fcTimeline"],
                                          passionFC=p["passionFC"],fcCrystalShare=p["fcCrystalShare"],
                                          D=p["D"],normal=p["damagePaths"]["normal"],
                                          fcDamage=p["damagePaths"]["fc"],fcOff=p["rankedFcOff"])
                                     for p,weight in ((a,1-q),(b,q))]
            if result["fc"]:
                result["fcCrystalShare"] = sum(s["weight"]*s["fc"]*s["fcCrystalShare"]
                                               for s in result["fcScenarios"])/result["fc"]
        return result
    if isinstance(a,list) and isinstance(b,list) and len(a)==len(b):
        return [mix_fights(x,y,q) for x,y in zip(a,b)]
    return a if q<.5 else b


def prepare_indices(sections, estimates, rules):
    if not MANA_MODEL:
        collect_roster(sections,estimates,rules)
        return normalize_roster(sections,estimates,rules)
    budgets = rules["assist"]["budgets"] = mana_budgets(estimates,rules)
    templates = {i:e.pop("_windows") for i,e in estimates.items()}
    def simulate(count,presses):
        with fight_clock(count,presses):
            roster = {}
            for i,e in estimates.items():
                windows = {}
                for key,base in templates[i].items():
                    rate = presses*WINDOW/FIGHT if base.pos=="어시스트" else BASE["fc"]
                    windows[key] = Window(base.x,base.pos,base.weapon,rate if base.fc else 0,base.shock)
                roster[i] = dict(e,_windows=windows,partyParts={},unknown=list(e["unknown"]),
                                 crestAssessment=assessment(windows["fcScore"].x,windows["fcScore"]))
            collect_roster(sections,roster,rules)
            return roster
    cache = {}
    baseline = {}
    for budget in budgets:
        fights = []
        for scenario in budget["scenarios"]:
            token = scenario["count"],budget["presses"]
            if token not in cache:
                cache[token] = simulate(*token)
            fights.append(cache[token])
        merged = {}
        for i,e in estimates.items():
            a,b = fights[0][i],fights[-1][i]
            q = budget["scenarios"][-1]["weight"] if len(fights)>1 else 0
            parts = mix_fights(a["partyParts"],b["partyParts"],q) if q else a["partyParts"]
            checks = (a if q<.5 else b)["crestAssessment"]
            if q and budget is budgets[0]:
                for j,item in enumerate(checks["checks"]):
                    reasons = [f'{sc["count"]}회 전투 · {fight[i]["crestAssessment"]["checks"][j]["reason"]}'
                               for sc,fight in zip(budget["scenarios"],fights)]
                    if a["crestAssessment"]["checks"][j]["reason"] != b["crestAssessment"]["checks"][j]["reason"]:
                        item["reason"] = " / ".join(reasons)
            merged[i] = dict(e,partyParts=parts,indexScores={},familyScores={},crestAssessment=checks,
                             calculationRole=a["calculationRole"],unknown=list(dict.fromkeys(a["unknown"]+b["unknown"])))
        normalize_roster(sections,merged,rules)
        for i,row in merged.items():
            if budget is budgets[0]:
                baseline[i] = row
                row["budgetScores"] = {}
            else:
                baseline[i]["budgetScores"][budget["key"]] = {
                    s:{k:dict(score=d["score"],byCrystal=d["byCrystal"]) for k,d in group.items()}
                    for s,group in row["indexScores"].items()}
        remaining = {(s["count"],v["presses"]) for v in budgets[int(budget["key"])+1:] for s in v["scenarios"]}
        cache = {k:v for k,v in cache.items() if k in remaining}
    # build_site_data already attached each original dict to its character.
    # Publish only after all budgets have run against the same input fields.
    for i,row in baseline.items():
        estimates[i].update(row)


def collect_roster(sections,estimates,rules):
    gems = {k:v for k,v in rules["fc"]["crystals"].items() if v["slot"]=="back" and v.get("bonus")}
    require(set(gems) == set(BASE["crystals"].values()), "기준 크리스탈 확인 필요")
    require(OFF["frontRequired"] == rules["fc"]["frontRequiredIfOwned"]["id"], "프론트 필수 규칙 확인 필요")
    # A non-healer receives the same single/full heals as each of the other six allies.
    healers = {}
    for name in gems:
        section = CONV["healerReference"][name]
        pool = sections[section]["힐러"]
        lead = next(i for i in pool if i in estimates)
        healer = estimates[lead]["_windows"]["fcScore"]
        if healer.section != section:
            healer = Window(healer.x,healer.pos,healer.weapon,healer.fc,healer.shock,section=section)
        healers[name] = healer.healing["perTarget"]
    party = {crest:CrestParty(s,crest,sections,estimates,rules["equipment"])
             for s,crest in (("P","정열"),("S","충격"))} if Window.timed_crests else None
    for i, e in estimates.items():
        e["calculationRole"] = model_role(e)
        collect_parts(e, gems, healers, party)


def normalize_roster(sections,estimates,rules):
    gems = {k:v for k,v in rules["fc"]["crystals"].items() if v["slot"]=="back" and v.get("bonus")}
    groups = defaultdict(dict)
    for i,e in estimates.items():
        for section in e["partyParts"]:
            groups[section, model_role(e)][i] = e
    for (section, role), members in groups.items():
        guide = sections.get(section, {}).get(role, [])
        keys = next(iter(members.values()))["partyParts"][section]
        for key in keys:
            all_parts = {i:e["partyParts"][section][key] for i,e in members.items()}
            default = BASE["crystals"].get(section)
            for crystal in [*gems, None]:
                if crystal is None and default:
                    continue
                parts = {i:(p[crystal] if crystal else average_parts(list(p.values()))) for i,p in all_parts.items()}
                aoe = None
                if role == "딜포터" and (section, "범위딜") in groups:
                    candidates = groups[section, "범위딜"]
                    values = {i:e["partyParts"][section][key][crystal]["D"] for i,e in candidates.items()}
                    first = next(iter(sections.get(section, {}).get("범위딜", [])), None)
                    aoe = values.get(first, max(values.values()))
                line = line_indices(members, parts, guide, key, aoe)
                for i, detail in line.items():
                    e = members[i]
                    target = e["indexScores"].setdefault(section, {}).setdefault(key, {"byCrystal":{}})
                    if crystal and "partyGrades" in e["weapon"] and not Window.timed_crests:
                        target.setdefault("bowByCrystal", {})[crystal] = {
                            k:(MODEL["weapons"]["ally"][g]-parts[i]["fallback"])*detail["scale"]
                            for k,g in e["weapon"]["partyGrades"].items()}
                    if crystal:
                        target["byCrystal"][crystal] = detail["score"]
                    if crystal and not default:
                        context = next(k for k,v in BASE["crystals"].items() if v == crystal)
                        e["familyScores"].setdefault(context, {})[key] = detail["raw"]
                    if crystal != default:
                        continue
                    target.update(detail, crystal=crystal)
                    if not detail["scale"]:
                        e["unknown"].append(f"{section} {key} 양수 기준값 없음")
                    e["familyScores"].setdefault(section, {})[key] = detail["raw"]
                    if e["section"] == section:
                        e[key] = detail["raw"]
    for e in estimates.values():
        e["score"] = e["fcScore"]
        e["unknown"] = list(dict.fromkeys(e["unknown"]))


def raw_pair(e, section, key):
    return pair(e.get("familyScores", {}).get(section, {}).get(key, e.get(key, e.get("score"))))


def averages(order, scores):
    ranks = {}
    start = 0
    while start < len(order):
        end = start + 1
        while end < len(order) and scores[order[end]] == scores[order[start]]:
            end += 1
        for i in order[start:end]:
            ranks[i] = (start + 1 + end) / 2
        start = end
    return ranks


def correlation(guide, ranks):
    # guide is in ascending rank order and has no ties.
    n = len(guide)
    direction = [(ranks[a] < ranks[b]) - (ranks[a] > ranks[b]) for a, b in combinations(guide, 2)]
    non_ties = sum(abs(d) for d in direction)
    if not non_ties:
        return None, None
    tau = sum(direction) / sqrt(len(direction) * non_ties)
    center = (n + 1) / 2
    x = [j - center for j in range(1, n + 1)]
    y = [ranks[i] - center for i in guide]
    rho = sum(a * b for a, b in zip(x, y)) / sqrt(sum(a * a for a in x) * sum(b * b for b in y))
    return tau, rho


MISSED = "데이터에서 효과를 못 잡음"
FORMULA = "점수식 과대·과소 평가"
EXPERIENCE = "데이터에 없는 가치(모션·실전 체감 등)"
UNDECIDED = "판단 불가"


def compare_guide(sections, estimates, *, natural_back=False):
    key = "backScore" if natural_back else "fcScore"
    moves = []
    lines, mismatches, missing = [], [], []
    for section, groups in sections.items():
        for role, guide in groups.items():
            scores = {}
            for i in guide:
                value = estimates.get(i, {})
                index = value.get("indexScores", {}).get(section, {}).get(key)
                scores[i] = pair(index["score"]) if index else raw_pair(value, section, key)
            valid = [i for i in guide if scores[i] is not None]
            absent = [i for i in guide if scores[i] is None]
            order = sorted(valid, key=lambda i: (-scores[i][0], -scores[i][1], i))
            ranks = averages(order, scores)
            joint_first = [i for i in order if scores[i] == scores[order[0]]]
            tau, rho = correlation(valid, ranks)
            reason = ("1인 줄" if len(guide) == 1 else "유효 점수 2명 미만" if len(valid) < 2
                      else "유효 점수 전원 동점" if tau is None else None)
            first = guide[0] == order[0] if len(guide) >= 2 and not absent else None
            first_reason = "1인 줄" if len(guide) == 1 else "점수 누락" if absent else None
            rows = []
            for rank, i in enumerate(guide, 1):
                predicted = ranks.get(i)
                delta = predicted - rank if predicted is not None else None
                record = dict(section=section, role=role, id=i, guideRank=rank, estimateRank=predicted,
                              delta=delta, absolute=abs(delta) if delta is not None else None, score=scores[i],
                              rawScore=raw_pair(estimates.get(i, {}), section, key),
                              tied=predicted is not None and sum(r == predicted for r in ranks.values()) > 1)
                rows.append(record)
                if delta is None:
                    missing.append(record)
                elif delta:
                    record["causeClass"] = UNDECIDED
                    # Only the human-readable evidence is floored. Keep score and rawScore signed.
                    value = scores[i][0]
                    warning = " · 출장 비추천" if value < 0 else ""
                    if (not natural_back and role == "방어력 감소"
                            and (estimates[i].get("section"), section) in {("S", "P"), ("P", "S")}):
                        warning = " · 손컨으로 방깎을 중첩하는 경우가 아니면 출장 비추천"
                    record["causeEvidence"] = f"가이드 {rank}위 · 계산 {predicted:g}위 · 지수 {max(0, value):.2f}{warning}"
                    mismatches.append(record)
            lines.append(dict(section=section, role=role, guide=guide, order=order + absent, rows=rows, jointFirst=joint_first,
                              tau=tau, rho=rho, firstMatch=first, correlationReason=reason, firstReason=first_reason))
    differences = sorted(mismatches, key=lambda x: -x["absolute"])
    biggest = {}
    for row in differences:
        biggest.setdefault(row["id"], row)
    top = sorted(biggest.values(), key=lambda x: (-x["absolute"], x["id"]))[:10]
    tau = [line["tau"] for line in lines if line["tau"] is not None]
    rho = [line["rho"] for line in lines if line["rho"] is not None]
    first = [line["firstMatch"] for line in lines if line["firstMatch"] is not None]
    causes = Counter(row["causeClass"] for row in differences)
    verdicts = Counter(s["crestAssessment"]["status"] for s in estimates.values() if "crestAssessment" in s)
    counts = dict(lines=len(lines), slots=sum(len(line["guide"]) for line in lines),
                  changed=sum(bool(e.get("changes")) for e in estimates.values()),
                  dataVersion=CREST_VERSION, crestCounts={k: verdicts[k] for k in (SELF, EXTERNAL, UNKNOWN)},
                  causeCounts={kind: causes[kind] for kind in (MISSED, FORMULA, EXPERIENCE, UNDECIDED)},
                  single=sum(len(line["guide"]) == 1 for line in lines),
                  characters=len({i for line in lines for i in line["guide"]}),
                  tau=dict(mean=sum(tau) / len(tau) if tau else None, count=len(tau)),
                  rho=dict(mean=sum(rho) / len(rho) if rho else None, count=len(rho)),
                  first=dict(matches=sum(first) if first else None, count=len(first)))
    counts["moved"] = len(moves)
    return dict(summary=counts, lines=lines, top=top, mismatches=differences, missing=missing,
                hitRate=TIME["frontHitsPerSec"], unlistedMoves=moves,
                rearComparison=dict(id=OFF["rear"][0], enemyCount=ENEMIES, confirmed=True, ratio=OFF["rearRatio"],
                                    skillDamageBonus=CHARACTER_BONUS.get(str(OFF["rear"][0]), {}).get("damage", 0)))


def metrics(comparison):
    s = comparison["summary"]
    return f"τ {s['tau']['mean']:.6f} · ρ {s['rho']['mean']:.6f} · 1위 {s['first']['matches']}/{s['first']['count']}"


def report_guide(comparison, characters, natural_back):
    names = {c["id"]: c["name"] for c in characters}
    result = [f"# 가이드 대조 · {CREST_VERSION}", ""]
    for title, group in (("FC 참가", comparison), ("백·어시스트 FC 비참가", natural_back)):
        result += [f"## {title}", "", metrics(group), "",
                   "| 줄 | 가이드 | 계산 | τ-b | ρ |", "|---|---|---|---|---|"]
        for row in group["lines"]:
            orders = [" → ".join(names[i] for i in row[k]) for k in ("guide", "order")]
            fields = [f"{row[k]:.4f}" if row[k] is not None else "—" for k in ("tau", "rho")]
            result.append("| " + " | ".join([row["section"]+" "+row["role"], *orders, *fields]) + " |")
        result += ["", "### 차이가 있는 자리", ""]
        for row in group["mismatches"]:
            result.append(f"- {row['section']} {row['role']} · {names[row['id']]} · {row['causeEvidence']}")
        result.append("")
    result += ["## 설명문 우선 적용 및 확인할 항목", ""]
    for c in characters:
        if c["estimate"]["unknown"]:
            result.append("- "+c["name"]+" · "+" / ".join(c["estimate"]["unknown"]))
    return "\n".join(result)+"\n"


def review_tests(data, people, near, failures):
    """Exercise the production pieces from prepare(), including the recipients."""
    def check(label, ok):
        if not ok:
            failures.append(label)
    def part(name, section=None, context="fcScore", crystal=None):
        e = people[name]
        section = section or e["section"]
        return e["partyParts"][section][context][crystal or BASE["crystals"].get(section, "붕괴")]
    def buffs(p, key):
        return p["personalBuffs"].get(key,0)
    def row(name, section):
        return people[name]["indexScores"][section]["fcScore"]

    for section in ("S", "P", "M"):
        for context in ("fcScore","backScore"):
            p = part("엘렉트라", section, context)
            near("R3 후방 추가율", p["skillDamageBonus"], .03, 0)
            # Independent endpoints: DEF 13 or taken +60% on, DEF 27 off.
            on = 1.6/sqrt(27) if section=="S" else 1/sqrt(13)
            off = 1/sqrt(27)
            unit = p["atk"]*p["C"]*1.03
            near("R3c 엘렉트라 스킬 "+section+context, p["damagePaths"]["skill"],
                 unit*p["coefficients"]["skill"]*on, 1e-9)
            near("R3c 엘렉트라 FC "+section+context, p["damagePaths"]["fc"],
                 unit*p["coefficients"]["fc"]*(on+off)/2, 1e-9)
            near("R3c 일반 적용률", p["fcCrystalShare"], .5, 0)
            berisa = part("【각성】 베리사",section,context)
            near("R3c 후발 적용률", berisa["fcCrystalShare"], 1, 0)
            near("R3c 베리사 FC "+section+context, berisa["damagePaths"]["fc"],
                 berisa["atk"]*berisa["C"]*1.15*berisa["coefficients"]["fc"]*
                 berisa["modifier"]/sqrt(27 if section=="S" else 13), 1e-9)
            near("R3 비대상", part("에티아",section,context)["skillDamageBonus"], 0)
    check("R3c Rank 피해 제외 재현", "crystalRank" not in part("【각성】 베리사","P")["damagePaths"])
    for section, first in (("S","에티아"), ("P","【각성】 베리사")):
        leader = row(first,section)["score"][0]
        check("R3c 전체 범위딜 선두 "+section, all(
            leader > row(n,section)["score"][0] for n, e in people.items()
            if n!=first and section in e["indexScores"] and e["calculationRole"]=="범위딜"))
    # R3e. Use damage, not the fraction of casts. An unbuffed hit uses DEF 27.
    electra = part("엘렉트라","P")
    near("R3e 엘렉트라 적용 피해", electra["crystalDamageShare"], .7828448662031136, 1e-9)
    near("R3e 엘렉트라 출장", electra["L"], .10357599562310588*.7828448662031136, 1e-9)
    near("R3e 후발 전액", part("【각성】 베리사","S")["L"], .09375, 0)
    near("R3e 비참가", part("엘렉트라","P","backScore")["L"], 0, 0)
    near("R3e 피해 없음", part("마뇰리아","S")["L"], 0, 0)
    a = part("알바","S")
    off = a["atk"]*a["C"]*a["singleTargetCoefficients"]["fc"]*.5/sqrt(27)
    near("R3e 준범위 출장", a["L"], .09375*(1-off/a["singleTargetD"]), 1e-9)
    void_share = .98*(1.5*1.6/(1.5*1.6+.5))+.02
    for name, section in (("아야메","P"), ("샤논","S")):
        p = part(name,section)
        share = .8159092071918528 if section=="P" else void_share
        near("R3e 수혜자 비중 "+name,p["partyCrystalShare"],share,1e-10)
        near("R3e 백 5번 "+name,p["recipients"][-1]["crystalDamageShare"],1,0)
        near("R3e 지원 출장 "+name,p["L"],share*(.10357599562310588 if section=="P" else .09375),1e-10)
        near("R3 지원 추가 차감 "+name, p["awayCrystalG"]-p["awayG"], .5*p["baseL"], 1e-10)
        near("R3 지원 원점수 "+name, row(name,section)["raw"][0], p["awayG"], 1e-10)

    # 1. Display classifications must never determine a denominator in other units.
    e = people["헨리에타"]
    check("1 헨리에타", e["calculationRole"]=="탱포터" and row("헨리에타","F")["anchor"]==people["베스페라"]["id"])
    equal = dict(E=123456, G=0, survival=0, support=0, L=0, D=0, fc=1)
    near("1 동등 E", raw_score(e,equal,equal,0,"fcScore")[0],200)
    check("R1 카라", people["카라"]["calculationRole"]=="딜탱")
    near("1 퓨어탱 기준", row("웬디","F")["score"][0],100)

    # 2. Total HIT numbers are already sums. Repeat only distinct attacks.
    alba, aqua = part("알바"), part("아쿠아")
    near("2 알바",alba["coefficients"]["normal"],alba["normals"]/3*.444)
    # Three independent one-target hits. Only the gated FC strikes
    # two extra enemies. The basic multiplier already includes all HITs.
    near("R2b 두 명 적중", single_target_share(2), 1.25)
    near("R2b 분산", single_target_share(3, split=True), .5)
    for context in ("fcScore", "backScore"):
        fc = int(context == "fcScore")
        for section in ("P", "S"):
            a = part("알바", section, context)
            hits = a["singleTargetCoefficients"]
            near("R2b 알바 강화 평타", hits["normal"], 5.2360515*3*.444/3)
            near("R2b 알바 스킬", hits["skill"], 1.25*2.5/3)
            near("R2b 알바 FC", hits["fc"], fc*3/3*(1+2*.25*.52360515))
            pure = part("에멜다", section, context)
            near("R2b 순수 단일 D "+section, pure["singleTargetD"], pure["D"], 0)
        near("R2b 에멜다 S 지수 "+context,
             people["에멜다"]["indexScores"]["S"][context]["score"][0], 25.68869 if fc else 41.14)
    near("R3c 알바 P 준범위 D", alba["singleTargetD"], 9140.33790)
    near("R3c 알바 기준 아쿠아", row("아쿠아","P")["score"][0], 95.30491)
    check("R2b 범위딜 유지", "singleTargetD" not in part("에티아","S"))
    near("2 아쿠아 연격",aqua["enhanced"],aqua["normals"]-normals(1040))
    g = max(.5,min(1,aqua["supply"].get("정열",0)/15))
    near("2 아쿠아 피해",aqua["coefficients"]["normal"],aqua["enhanced"]*(1.333+(2.791-1.333)*g)/3)
    check("2 연격 발생", aqua["enhanced"]>0)
    for e in people.values():
        if e["calculationRole"]=="단일딜" and "P" in e["indexScores"]:
            line = e["indexScores"]["P"]["fcScore"]
            p = e["partyParts"]["P"]["fcScore"]["붕괴"]
            check("2 정열 기준", line["anchor"]==people["알바"]["id"])
            near("2 정열 단일딜 분모",line["raw"][0],.45*p["singleTargetD"]/alba["singleTargetD"]+p["weaponG"]-p["L"])

    # 3. Unknown conditions are local, never implicit permanent buffs.
    near("3 회심 소진",buffs(alba,"회심 피해"),0)
    near("3 합계 25",max(v["attack"] for v in alba["recipients"]),0)
    near("3 약점",buffs(part("셰릴"),"피해"),0)
    for name, token in (("알바","合計が25"),("알바","発動するまで"),("셰릴","弱点")):
        check("3 미확인 "+token, any(token in m for m in people[name]["unknown"]))

    # 4. Only the matching damage packet can produce drain.
    for key in ("fcScore","frontWithout"):
        p = part("하츠네",context=key)
        for path,rate in (("normal",.156),("fc",.206),("skill",0)):
            near("4 "+key+path,p["drain"][path],p["damagePaths"][path]*rate*3)
        check("4 평타 흡혈",p["drain"]["normal"]>0)
        check("4 FC 흡혈",(p["drain"]["fc"]>0)==(key=="fcScore"))

    # 5. Remove the skill-only term. The normal packet has exactly that multiplier.
    for name in ("코토노","【수영복】 쿠루루"):
        p = part(name)
        bonus = buffs(p,"피해스킬")
        check("5 "+name, bonus>0 and p["enhanced"]>0)
        scale = p["damagePaths"]["skill"]/p["coefficients"]["skill"]/p["modifier"]
        near("5 평타 "+name,p["damagePaths"]["normal"],scale*p["coefficients"]["normal"]*(p["modifier"]-bonus))

    # 6. FC-only grants persist for 75 + 45 + 15 seconds across the fight.
    near("6 히나기 FC",buffs(part("히나기"),"공격력")-buffs(part("히나기",context="backScore"),"공격력"),.082*1.5)
    near("6 안리 FC",buffs(part("안리"),"피해스킬"),.04*1.5)
    near("6 안리 미참가",buffs(part("안리",context="frontWithout"),"피해스킬"),0)
    p = part("엘렉트라")
    near("6 엘렉트라 90초 회심 누적", buffs(p,"공격력"), .27350233651, 1e-7)
    near("6 엘렉트라 상한 시각", p["cumulativeCapSec"]["공격력"], 53.12)
    off = part("엘렉트라","S","backScore")
    near("6 비참가 회심 누적", buffs(off,"공격력"), .26139644762, 1e-7)
    near("6 비참가 상한 시각", off["cumulativeCapSec"]["공격력"], 59.76)
    near("6 지팡이 FC 누적", part("시라에스","S")["recipients"][-1]["crit"], .05*1.5)
    near("6 유리 수신 누적", part("유리")["recipients"][0]["attack"], .018*2.5*.5)
    shared = Buffs()
    shared.put("공격력", .3, [(0,1,None)], cap=.4)
    shared.put("공격력", .2, [(30,1,30)], cap=.3)
    near("6 공동 상한과 만료", shared["공격력"], (.3+.4+.3)/3)
    for section in ("P","S"):
        p = part("에티아", section)
        check("R2c 에티아 충격 "+section, p["fcTimeline"] == [
            dict(time=15,held=5,used=5,left=0), dict(time=45,held=4,used=0,left=4),
            dict(time=75,held=8,used=5,left=3)])
        near("R2c 에티아 첫 보유", p["beforeFC"]["충격"], 5)
        near("R2c 에티아 소비", p["consumed"]["충격"], 2/3)
        near("R2c 에티아 소비 무기", p["weaponG"], .30*.5*2/3/1.3)
        check("R2c 에티아 비참가", not part("에티아",section,"backScore")["fcTimeline"])

    # 7. Debuffs, control and enhanced normals share the same per-enemy clock.
    p = part("필름")
    r = (5*p["skill"]+5+15*p["consumed"]["충격"])/30
    near("7 빙의",p["states"]["ノワール憑依"],r)
    near("7 빙의 평타",p["enhanced"],p["normals"]*r)
    near("7 빙의 공격력",buffs(p,"공격력"),.05+.312*r)
    p = part("에멜다")
    near("7 매료",p["states"]["魅了"],(p["skill"]*6.8+10.3)*.5/30/3)
    p = part("시라에스")
    area = (p["skill"]+1)*6.8*.5/30
    single = p["normals"]/3*17.9*.4/30
    for i,v in enumerate(p["stateTargets"]["喪失"]):
        near("7 상실",v,min(1,area+(single if i==0 else 0)))
    near("7 상태 피해",buffs(p,"피해喪失"),.093*p["states"]["喪失"])
    near("7 행동 제한",p["control"],.25*p["states"]["喪失"])

    # 8. Saturate after combining events for each of the four recipients.
    pico = part("피코",crystal="허공")
    check("8 포화",len(pico["crestTotals"])==4 and min(pico["crestTotals"])>=5)
    near("8 피코 상한",pico["crest"],.125*void_share)
    near("8 플레어 반복",part("플레어",crystal="허공")["repeatedAttempts"],7.5)

    for context in ("fcScore","backScore"):
        fc = context == "fcScore"
        etia = part("에티아", "S", context)
        hits = etia["coefficients"]
        near("R2 에티아 스킬 "+context, hits["skill"], etia["skill"]*1.034*2/3)
        near("R2 에티아 FC "+context, hits["fc"], int(fc)*(2*2.07+1.034)/3*2/3)
        near("R2 에티아 단일 강화 평타 "+context, hits["normal"], etia["normals"]/3*1.791/3)
        emily = part("에밀리", context=context, crystal="허공")
        near("R1 에밀리 "+context, emily["crest"], .05*void_share if fc else 0)
        for gem in ("붕괴", "허공"):
            ep = part("에밀리", "A", context, gem)
            near("R2b 에밀리 개막 1회 "+gem, ep["openingMana"], 4.1)
            near("R2b 에밀리 개막 환산 "+gem, ep["openingManaG"], 4.1*.1125)
            near("R2b 에밀리 반복 마나 "+gem, ep["mana"], 0)
            near("R2f 에밀리 G "+gem, ep["G"], .15375 + (.05*void_share if fc and gem=="허공" else 0), 1e-10)
            for name, mana in (("에밀리",4.1),("베티",1.3),("그라디아",2)):
                p = part(name, "A", context, gem)
                label = f"R2f {name} {context} {gem}"
                near(label+" 개막 1회", p["openingMana"], mana, 1e-10)
                near(label+" 30초 평균", p["openingManaWindowG"], mana*.1125/3, 1e-10)
                near(label+" 합산", p["G"], (1+p["direct"])*(1+p["crest"])-1+mana*.1125/3, 1e-10)
            pp = part("피코", "A", context, gem)
            for recipient in pp["recipients"]:
                near("R2 피코 각성 차지 "+gem, recipient["charge"],
                     .033*.5/5 if recipient["position"]=="백" else 0)
            near("R2 피코 문장 중복 확인 "+gem, pp["G"], (1+pp["direct"])*(1+pp["crest"])-1)
        near("R2f 에밀리 A "+context, people["에밀리"]["indexScores"]["A"][context]["raw"][0],
             .025*void_share*int(fc)+.15375, 1e-10)
        for name, rate in (("멜리사",1.3/15),("【수영복】 헤일리",1.18/20)):
            near("R2f 주기 마나 "+name+" "+context, people[name][context][0], rate, 1e-10)
        near("R2 피코 붕괴 "+context, part("피코","A",context,"붕괴")["crest"], 0)
        pico = part("피코", context=context, crystal="허공")
        near("R1 피코 문장 G "+context,pico["crest"],.125*void_share*min(1,(3*pico["skill"]+3*int(fc)+2/5)/5))
        for total in pico["crestTotals"]:
            near("R1 피코 "+context,total,3*(pico["skill"]+int(fc))+2/5)
        diana = part("디아나", "S", context)
        near("R1 디아나 소비 "+context,diana["consumed"].get("충격",0),.75 if fc else 0)
        if fc:
            check("R1 디아나", diana["beforeFC"].get("충격",0)>4 and diana["D"]<diana["shock100"]["D"])
        paris = part("파리스", "P", context)
        check("R1 파리스 범위 "+context,len(paris["defenseDown"])==ENEMIES)
        for active, downs in zip(paris["attackDownUptime"],paris["defenseDown"]):
            check("R1 파리스 "+context,active>0 and bool(downs))
            if downs:
                near("R1 방깎",downs[0][0],.075)
                near("R1 강화 평타",downs[0][1],paris["normals"]/3*10/30*active)
        for section in ("P","S"):
            a = part("에어리엘",section,context)
            label = "R2 부활 " + section + " " + context
            order = [people[name]["indexScores"][section][context]["score"][0]
                     for name in ("밀티유", "에어리엘", "리코릿")]
            check(label+" 순서", order[0] > order[1] > order[2])
            near(label, a["reviveEhp"], 2*.75*(1/7+4*.98/6*.5))
            near(label+" 100%", a["shock100"]["reviveEhp"], 2*(1/7+4*.98/6*.5))
            for p, rate in ((a, .75), (a["shock100"], 1)):
                near(label+" 횟수", p["reviveCount"], rate)
                near(label+" 딜", p["reviveDamage"], 2*rate*.98/6*.5)
                near(label+" 생존", p["reviveSurvival"], 2*rate/7)
                if not fc:
                    check(label+" 비참가 유지", p["fc"] == 0 and not p["consumed"].get("충격")
                          and p["H"] < part("에어리엘",section)["H"])
    check("R1 무기",people["프레이야"]["weapon"]["grade"]=="B")

    # R3d. A cleanse follows its own cast and recipients, not every heal.
    check("R3d 해제 동점 중복 제외", "해제" not in OFF["tieOnly"])
    check("R3d 해제 대상", {n for n,e in people.items()
                       if any(v["kind"]=="해제" for v in e["evidence"])} == {"밀티유","레이븐","파리스"})
    check("R3d 표기", all(CLEANSE_TEXT.search(t) for t in ("状態異常解除","状態異常を解除"))
          and not CLEANSE_TEXT.search("ブルースターを解除"))
    active = 6.8/30
    for key, fc in (("fcScore",1),("backScore",0)):
        for section in ("P","S"):
            m = part("밀티유",section,key)
            near("R3d 전체 FC 횟수",m["cleanseCasts"],fc,0)
            near("R3d 전체 해제 수",m["cleanseCount"],fc*7*active,1e-10)
            near("R3d 밀티유 EHP",m["cleanseEhp"],fc*.009072684626665528,1e-10)
            for recipient in m["recipients"]:
                near("R3d 밀티유 7명",recipient.get("cleanseSurvival",0),m["cleanseEhp"],1e-10)
            r = part("레이븐",section,key)
            near("R3d 레이븐 자체·강제 시전",r["cleanseCasts"],1+fc,0)
            near("R3d 레이븐 상태이상 우선",r["cleanseCount"],(1+fc)*(1-(1-active)**7),1e-10)
            near("R3d 레이븐 EHP",r["cleanseEhp"],.009548984204073404 if fc else .0047518046482731,1e-10)
            p = part("파리스",section,key)
            near("R3d 염상 해제 경로",p["cleanseCasts"],fc,0)
            near("R3d 염상 제어 손실 없음",p["cleanseEhp"],0,0)

    # 9. Healing, the barrier and the weapon use the original recipients.
    check("9 노에미 배리어", min(v["survival"] for v in part("노에미")["recipients"])>0)
    p,s = part("레이븐","P"),part("레이븐","S")
    near("9 계열 회복",s["healing"]["skillUnits"]-p["healing"]["skillUnits"],.358*7)
    near("9 마도서",s["weaponStacks"]-p["weaponStacks"],.5)
    for i in range(SIZE):
        near("9 회복 횟수",s["healing"]["received"][i]-p["healing"]["received"][i],1)

    # 10. A common buff cannot widen an unrelated restricted effect.
    effects = [("光・闇・無属性の味方全体","받는 피해 감소",.103,1,None),("味方全体","방어력",.093,1,None)]
    for order in (effects,effects[::-1]):
        near("10 나이아 순서",survival_ratio(Buffs(),order,"F"),sqrt(1.093)*(.5+.5/.897),1e-10)
    check("10 나이아 실데이터",part("나이아")["survival"]>0)

    # 11. Focus all effects on the same highest-ATK back dealer.
    p = part("스테미아")
    targets = [v for v in p["recipients"] if v["charge"]>0]
    check("11 집중",len(targets)==1 and targets[0]["dealer"] and targets[0]["efficiency"]>0)
    if targets:
        near("11 집중 차지",targets[0]["charge"],.05*(p["skill"]+1))
    p = part("멜리사")
    for v in p["recipients"]:
        near("11 무작위",v["charge"],.04*(p["skill"]*2/5+3/5) if v["position"]=="백" else 0)

    # 12. Consumption is one event with one gate. Unresolved repeats are not FC casts.
    p = part("안리")
    near("12 소비",p["consumed"]["충격"],.5)
    near("12 소비 차지",buffs(p,"스킬 차지 효율"),.25*.5*.5)
    near("12 소비 공격력",p["recipients"][1]["attack"],.156*.5*.5*.5)
    check("12 정열 수신",min(v["attack"] for v in part("유리")["recipients"])>0)
    check("12 반복 소비 미확인",any("반복 소비" in v for v in people["슈리"]["unknown"]))
    near("12 슈리 미확인 대검",part("슈리")["weaponStacks"],0)

    # 13. Only one of the three mutually exclusive FC lanes is selected.
    p = part("플레어", crystal="허공")
    f,b,a = (p["fcPaths"][lane] for lane in ("프론트","백","어시스트"))
    check("13 경로",p["lane"]=="어시스트" and p["H"]==a["H"]>0 and f["H"]==b["H"]==0)
    check("13 지원",f["survival"]>a["survival"] and b["G"]>a["G"])
    check("13 충격 분리",all(v["shock100"]["lane"]==v["lane"] for v in (f,b,a)))

    # 14. The cast and the forced version must not share magnitude or duration.
    for key in ("fcScore","backScore"):
        p = part("메렘",context=key)
        # §2-1: ability 2 has no valid Lv6/7 row. Lv5 adds 4.6 pp to both fronts.
        check("14 메렘 대상 "+key, Counter(v["position"] for v in p["recipients"]) == {"프론트":2,"백":5})
        healed_crit = (.103*10*p["skill"]+.171*15*p["fc"])/30/7
        for v in p["recipients"]:
            passive = .046 if v["position"] == "프론트" else 0
            near("14 메렘 "+key+" "+v["position"], v["crit"]-passive, healed_crit, 1e-10)

    # 15. Inspect the legacy entry point without invoking the builder or reading a second data tree.
    draft = (PROJECT/"impl_draft/tools/build_data.py").read_text(encoding="utf-8-sig")
    check("15 단일 루트", "from dc_root import DC_ROOT as CENTER" in draft and "dotabyss_datacenter" not in draft)

    # Coordinator decisions. Check the two windows with the same P6 rule.
    p = part("아이샤")
    near("P6 첫 보유",p["beforeFC"].get("충격",0),0)
    near("P6 첫 소비",p["consumed"]["충격"],.5)
    near("P6 첫 석화",p["states"]["石化"],(p["skill"]*.2+.2+(.414-.2)*.5)*5.4/30)
    near("P6 다음 공급",p["supply"]["충격"],3)
    near("P6 첫 지팡이",p["weaponStacks"],.5)
    near("P6 반복 보유",p["nextFC"]["beforeFC"]["충격"],3)
    near("P6 반복",p["nextFC"]["consumed"]["충격"],.6)
    near("P6 반복 석화",p["nextFC"]["states"]["石化"],(p["skill"]*.2+.2+(.414-.2)*.6)*5.4/30)
    near("P6 반복 지팡이",p["nextFC"]["weaponStacks"],.6)
    for name in ("베스페라","샤오레이"):
        p = part(name,context="frontWithout")
        near(name+" 무기 발동",p["weaponStacks"],0)
        near(name+" 무기 대체값",p["fallback"],0)
    for name in ("밀티유","히나기","리코릿"):
        p = part(name,"P")
        check(name+" 마도서 발동",p["weaponCharge"]>0)
        near(name+" 마도서 차지",p["weaponCharge"],p["chargeGrants"]["정열"]*.05*15/30)
        near(name+" 회복당 부여",p["weaponStacks"],p["healing"]["perTarget"]/2)


def score_comparison(before, after, *, opening=False, away=False, crystal=False, cleanse=False, weighted=False):
    """Include index changes caused by a change in the reference score."""
    old = {c["id"]:c["estimate"] for c in before["characters"]}
    names = {c["id"]:c["name"] for c in after["characters"]}
    changes = []
    for c in after["characters"]:
        i, e = c["id"], c["estimate"]
        for section, group in e["indexScores"].items():
            for key, detail in group.items():
                if section == "F" and key == "backScore":
                    continue  # same path as FC
                a = old[i]["indexScores"][section][key]["score"][0]
                b = detail["score"][0]
                if abs(b-a) > 3:
                    # Equal penalties can differ by a few floating-point bits.
                    changes.append((round(abs(b-a), 9), i, f"{section} {e['calculationRole']} {key} {a:.2f} → {b:.2f}"))
    grouped = defaultdict(list)
    for _, i, label in sorted(changes, reverse=True):
        grouped[i].append(label)
    if crystal or cleanse or weighted:
        if weighted:
            title, versions = "R3e 크리스탈 적용 피해 비중", "R3d → R3e"
            roles = ("범위딜","단일딜","방어력 감소")
        elif cleanse:
            title, versions, roles = "R3d 상태이상 해제", "R3c → R3d", ("힐러",)
        else:
            title, versions, roles = "R3c 크리스탈 적용 시점", "R3 → R3c", ("범위딜","단일딜")
        lines = ["", f"### {title} 전후", "",
                 f"지수는 {versions} 순이다. 가이드 순서는 수록자만, 점수는 출장·미수록 후보까지 포함한다.", ""]
        for key, field, mode in (("fcScore","estimateGuide","참가"),("backScore","estimateGuideBack","비참가")):
            for s in ("S","P"):
                for role in roles:
                    def ranking(dataset):
                        group = next(r for r in dataset[field]["lines"] if r["section"]==s and r["role"]==role)
                        return " > ".join(names[i] for i in group["order"])
                    a, b = ranking(before), ranking(after)
                    lines.append(f"- {s} {role} {mode} 가이드 · {a} → {b if a!=b else '유지'}")
                    records = [(c["estimate"]["indexScores"][s][key]["score"], c["id"])
                               for c in after["characters"] if c["estimate"]["calculationRole"]==role
                               and s in c["estimate"]["indexScores"]]
                    labels = []
                    for score, i in sorted(records, key=lambda r:(-r[0][0],-r[0][1],r[1])):
                        prev = old[i]["indexScores"][s][key]["score"][0]
                        labels.append(f"{names[i]} {prev:.2f} → {score[0]:.2f}")
                    lines.append("  - " + " / ".join(labels))
        if cleanse:
            lines.extend(["", f"전 계열 지수 변동 3점 초과 {len(grouped)}명", ""])
        else:
            lines.extend(["", f"전 계열 지수 변동 3점 초과 {len(grouped)}명 중 절대 변동폭 상위 15명까지 표시한다.", ""])
    elif away:
        lines = ["", "### R3 출장 배율만 바꾼 대조", "",
                 f"양쪽 모두 후방 추가 가점을 적용했다. 출장 1배 → {AWAY_FACTOR}배로 3점 넘게 움직인 {len(grouped)}명 중 최대 변동폭 순으로 15명까지 표시한다.", ""]
    elif opening:
        lines = ["", "### R2f 개막 마나 반영 전후", "",
                 f"전투 {FIGHT}초당 1회분을 {WINDOW}초 기준으로 환산했다. 지수가 3점 넘게 바뀐 캐릭터는 {len(grouped)}명이다.", ""]
    else:
        lines = ["", "### R2c 누적 규칙만 바꾼 대조", "",
                 f"양쪽 모두 에티아의 시간별 소비를 적용했다. 3점 초과 {len(grouped)}명 중 최대 변동폭 순으로 15명까지 표시한다.", ""]
    rows = grouped.items() if opening or cleanse else list(grouped.items())[:15]
    for i, labels in rows:
        lines.append(f"- {names[i]} · " + " / ".join(labels))
    return lines + guide_order_changes(before, after)


def guide_order_changes(before, after):
    names = {c["id"]:c["name"] for c in after["characters"]}
    lines = ["", "가이드 수록자 사이의 순서 변화", ""]
    def order(ids):
        return " > ".join(names[i] for i in ids)
    for field, mode in (("estimateGuide","참가"), ("estimateGuideBack","비참가")):
        earlier = {(r["section"],r["role"]):r["order"] for r in before[field]["lines"]}
        for row in after[field]["lines"]:
            s, role = row["section"], row["role"]
            a, b = earlier[s,role], row["order"]
            if a != b:
                lines.append(f"- {s} {role} {mode} · {order(a)} → {order(b)}")
    return lines if len(lines)>3 else lines+["- 없음"]


def r3_candidates(before):
    """Exercise the same FC line normalization for all 12 candidate pairs."""
    results = []
    for factor in (1.25, 1.5, 1.75, 2):
        for bonus in (.03, .05, .08):
            leaders = []
            for section in ("S", "P"):
                members, parts = {}, {}
                for c in before["characters"]:
                    e = c["estimate"]
                    if e["calculationRole"] != "범위딜" or section not in e["partyParts"]:
                        continue
                    i = c["id"]
                    members[i] = e
                    p = parts[i] = dict(e["partyParts"][section]["fcScore"][BASE["crystals"][section]])
                    p["L"] = factor*p["baseL"]
                    if str(i) in CHARACTER_BONUS:
                        p["D"] += bonus*(p["damagePaths"]["skill"]+p["damagePaths"]["fc"])
                guide = next(r["guide"] for r in before["estimateGuide"]["lines"]
                             if r["section"]==section and r["role"]=="범위딜")
                scores = line_indices(members, parts, guide, "fcScore")
                leaders.append(max(scores, key=lambda i: scores[i]["score"]))
            results.append((factor, bonus, leaders))
    return results


def without_uniques(prepare, today, missing=None):
    from unittest.mock import patch
    model = sys.modules[__name__]
    # Validate and join the real weapon options before replacing the effects.
    # All later Window instances (including healers and alternate FCs) see
    # inert effects, but weapon type, base stats and roster stay unchanged.
    join, choose = model.join_masters, model.choose_weapon
    inert = {name:(dict(kind="none", target="none", trigger="none", duration=0, value=0, crest="")
                   if missing is None or name in missing else effect)
             for name,effect in model.REVIEW["weaponEffects"].items()}
    stacks = model.Window.weapon_stacks
    def without_effects(*args, **kwargs):
        joined = join(*args, **kwargs)
        model.REVIEW["weaponEffects"] = inert
        return joined
    def without_bow_grades(*args, **kwargs):
        weapon = choose(*args, **kwargs)
        if missing is None or weapon["name"] in missing:
            weapon.pop("partyGrades", None)
        return weapon
    with patch.dict(model.REVIEW), patch.object(model, "join_masters", without_effects), \
         patch.object(model, "choose_weapon", without_bow_grades), \
         patch.object(model.CrestParty, "unique_armor", missing is not None and model.CrestParty.unique_armor), \
         patch.object(model.Window, "weapon_stacks", lambda self, section:
                      0 if missing is None or self.weapon["name"] in missing else stacks(self,section)):
        bare = prepare(today)
    if missing is not None:
        return bare
    def validate(x):
        if isinstance(x, dict):
            for k, v in x.items():
                if k in ("weaponG","weaponCharge","weaponStacks","fallback") and abs(v)>1e-10:
                    raise ValueError((k,v))
                if k=="bowByCrystal":
                    raise ValueError(k)
                validate(v)
        elif isinstance(x, list):
            for v in x:
                validate(v)
    for c in bare["characters"]:
        validate(c["estimate"]["partyParts"])
        validate(c["estimate"]["indexScores"])
    return bare


def check_grants(data,near,failures):
    def check(label,ok):
        if not ok:
            failures.append("R3f "+label)
    gifts = [(t,2,1) for t in FC_TIMES]
    passion = CrestHistory("정열",gifts,5)
    check("지급 전 판정과 누적",[r["held"] for r in passion.fc]==[0,2,4])
    near("R3f 정열 평균",passion.mean,3,0)
    near("R3f 정열 5",passion.uptime(5),15/90,0)
    near("R3f 정열 비소비",CrestHistory("정열",[(0,7,1)],5).mean,7,0)
    near("R3f 상한",CrestHistory("정열",[(0,99,1)]).mean,CREST["stackCap"],0)
    shock = CrestHistory("충격",[(0,8,1)]+gifts,10)
    check("충격 차감",[r["held"] for r in shock.fc]==[8,10,2] and
          [r["used"] for r in shock.fc]==[0,10,0])
    people = {c["name"]:c["estimate"] for c in data["characters"]}
    for name,e in people.items():
        for section,keys in e["partyParts"].items():
            for key,pieces in keys.items():
                for gem,p in pieces.items():
                    check(name+" 정열 보존",not p["consumed"].get("정열") and
                          p["passionFC"]==sorted(p["passionFC"]))
                    unit = sum(min(1,n/5) for n in p["crestTotals"])
                    near("R3f 직접 지급 "+name,p["crest"],unit*p["crestUnitLoss"],1e-10)
                    extra = 0
                    for target in p["recipients"]:
                        delta = target.get("crestEffect")
                        if delta:
                            extra += target["weight"]*delta["damage"]+delta["party"]
                    near("R3f 수혜자 합산 "+name,p["crestRecipientG"],extra,1e-10)
                    near("R3f 중복 제외 "+name,p["G"],(1+p["direct"])*(1+p["crest"])-1+
                         p["mana"]+p["openingManaWindowG"]+p["fallback"]+p["reviveDamage"]+extra,1e-10)
    def part(name,s,gem,key="fcScore"):
        return people[name]["partyParts"][s][key][gem]
    m = part("밀티유","P","붕괴")
    near("R3f 밀티유 직접",m["crest"],.09014251570448547,1e-9)
    check("밀티유 수혜자",m["crestRecipientG"]>0)
    for target in m["recipients"][PARTY["front"]:]:
        effect = target["crestEffect"]
        if effect["id"] == people["밀티유"]["id"]:
            near("R3f 자기 지급 중복 없음",effect["heldAfter"],effect["heldBefore"],0)
        else:
            for i,(before,after) in enumerate(zip(effect["beforeFC"],effect["afterFC"])):
                near("R3f 같은 FC 제외",after,min(CREST["stackCap"],before+2*i),0)
    check("비참가 정열 누적",part("밀티유","P","붕괴","backScore")["passionMean"]>0)
    check("정열 5 가동",0 < m["personalBuffs"]["연격률"] < .308)
    for key in ("fcScore","backScore"):
        fc = key=="fcScore"
        p = part("피코","A","허공",key)
        if fc:
            check("충격 수혜자 소비",any(sum(t.get("crestEffect",{}).get("spent",[]))>0 for t in p["recipients"]))
        near("R3f 피코",p["crest"],.8310344827586207*.25*min(1,(3*p["skill"]+3*fc+.4)/5),1e-9)
        e = part("에밀리","A","허공",key)
        near("R3f 에밀리",e["crest"],.8310344827586207*.1*fc,1e-9)
        if not fc:
            near("R3f 비참가 에밀리 수혜",e["crestRecipientG"],0,0)


def update_review(before,after, *, marker="crestChanges", version="R3f"):
    changes = {"guide":[],"characters":[]}
    for label,mode in (("estimateGuide","fc"),("estimateGuideBack","back")):
        old = {(v["section"],v["role"]):v["order"] for v in before[label]["lines"]}
        for v in after[label]["lines"]:
            s,r = v["section"],v["role"]
            if old[s,r]!=v["order"]:
                changes["guide"].append(f"{s}:{r}:{mode}")
    def ranks(data):
        groups = defaultdict(list)
        for c in data["characters"]:
            e = c["estimate"]
            for s,group in e["indexScores"].items():
                for key in ("fcScore","backScore"):
                    a,b = group[key]["score"]
                    groups[s,e["calculationRole"],key].append((-a,-b,c["id"]))
        return {(s,i,k):rank for (s,r,k),items in groups.items()
                for rank,(_,_,i) in enumerate(sorted(items))}
    a,b = ranks(before),ranks(after)
    for c in after["characters"]:
        s,i = c["estimate"]["section"],c["id"]
        if not c["guide"] and any(a[s,i,k]!=b[s,i,k] for k in ("fcScore","backScore")):
            changes["characters"].append(i)
    path = PROJECT / "app/site/js/review_baseline.js"
    src = path.read_text(encoding="utf-8")
    line = f"  const {marker} = "+json.dumps(changes,ensure_ascii=False)+f"; // {version}"
    updated,count = re.subn(rf"(?m)^  const {marker} = .*; // {version}$",lambda m:line,src)
    require(count==1,version+" 평가 기준 위치")
    if updated!=src:
        path.write_text(updated,encoding="utf-8")


def grant_report(before,after,bare):
    old,now,no = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,after,bare)]
    lines = ["","### R3f 문장 지급과 수혜 효과 실측","",
             "R3e → R3f. 문장 G는 크리스탈분, 추가 G는 수혜자 피해와 파티 효과의 합이다. A·F는 양 크리스탈 평균이다.",
             "","| 인물·줄 | 문장 G | 추가 G | 지원 G 전체 | 지수 |","|---|---:|---:|---:|---:|"]
    requested = {"밀티유","피코","에밀리","마리나","셰릴","젬마","파리스"}
    for name,e in now.items():
        for s,group in e["indexScores"].items():
            for k,row in group.items():
                if s=="F" and k=="backScore":
                    continue
                a,b = old[name]["indexScores"][s][k]["score"][0],row["score"][0]
                def result(db):
                    choices = db[name]["partyParts"][s][k]
                    return choices[BASE["crystals"][s]] if s in BASE["crystals"] else average_parts(list(choices.values()))
                x,y = result(old),result(now)
                if not (name in requested or abs(b-a)>3 or x["crest"] or y["crest"] or y["crestRecipientG"]):
                    continue
                lines.append(f"| {name} {s} {k} | {x['crest']:.3%} → {y['crest']:.3%} | {y['crestRecipientG']:.3%} | "
                             f"{x['G']:.3%} → {y['G']:.3%} | {a:.2f} → {b:.2f} |")
    lines.extend(["","### R3f 힐러 전체 후보와 유니크 제외 대조",""])
    for s in ("P","S"):
        for k in ("fcScore","backScore"):
            for label,db in (("R3e",old),("R3f",now),("R3f 유니크 제외",no)):
                scores = [(e["indexScores"][s][k]["score"],n) for n,e in db.items() if e["calculationRole"]=="힐러"]
                lines.append(f"- {s} {k} {label} · "+" > ".join(f"{n} {v[0]:.2f}" for v,n in sorted(scores,reverse=True)))
    lines.extend(guide_order_changes(before,after))
    lines.extend(["","### R3f tests.js 기대값 대조",""])
    for line,name,s,field in ((1046,"【각성】 베리사","P","D"),(1048,"【각성】 베리사","S","score"),
                              (1049,"엘렉트라","P","score"),(1051,"베스페라","F","E"),(1052,"베스페라","F","support"),
                              (1054,"스칼렛","F","score"),(1056,"베스페라","F","support"),(1057,"스칼렛","F","score"),
                              (1068,"밀티유","P","weaponCharge"),(1069,"밀티유","P","H"),
                              (1070,"밀티유","P","perTarget"),(1071,"밀티유","P","weaponG"),
                              (1072,"샤논","P","G"),(1074,"아야메","P","score")):
        k = "frontWithout" if line in (1056,1057) else "fcScore"
        e = now[name]
        parts = e["partyParts"][s][k]
        p = parts[BASE["crystals"].get(s,"붕괴")]
        v = (e["indexScores"][s][k]["score"][0] if field=="score" else
             p["healing"][field] if field=="perTarget" else p[field])
        lines.append(f"- {line}행 {name} {s} {field} {v:.10f}")
    return lines


def rear_report(before, data, bare, near, failures):
    old, now, inert = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,data,bare)]
    def score(db,name,s,k):
        return db[name]["indexScores"][s][k]["score"][0]
    def part(db,name,s,k):
        return db[name]["partyParts"][s][k][BASE["crystals"][s]]
    def order(db,names,s,k):
        def sort_key(n):
            a,b = db[n]["indexScores"][s][k]["score"]
            return -a,-b,db[n]["id"]
        return " > ".join(f"{n} {score(db,n,s,k):.2f}" for n in sorted(names,key=sort_key))

    lines = ["","### R3h 후방 계수와 조건부 범위 대조","",
             "| 계열 | FC | 유니크 | 엘렉트라 | 상대 | 상대 지수 | 요청 충족 |",
             "|---|---|---|---:|---|---:|---|"]
    cases = []
    chosen = part(now,"엘렉트라","S","fcScore")["skillDamageBonus"]
    near("R3h 후방 계수",chosen,.075,0)
    near("R3h 장착 S 피해",part(now,"엘렉트라","S","fcScore")["D"],12138.26555,1e-6)
    near("R3h 장착 P 참가",score(now,"엘렉트라","P","fcScore"),98.85907,1e-5)
    near("R3h 장착 S 기준 변경",score(now,"【각성】 베리사","S","fcScore"),71.91001,1e-5)
    near("R3h 일반 3인",single_target_share(3),1.5,0)
    near("R3h 알바 3인 전환",single_target_share(3,caster=now["알바"]["id"]),2,0)
    for s, rival in (("S","에티아"),("P","【각성】 베리사")):
        for k,mode in (("fcScore","참가"),("backScore","비참가")):
            for db,label in ((now,"장착"),(inert,"제외")):
                a,b = (score(db,n,s,k) for n in ("엘렉트라",rival))
                ok = a>b if s=="S" else b>a
                lines.append(f"| {s} | {mode} | {label} | {a:.5f} | {rival} | {b:.5f} | {'충족' if ok else '미충족'} |")
                # Electra has no normal damage. Scaling both paths together
                # preserves her applied-crystal share, loss and weapon support.
                ep,rp = (part(db,n,s,k) for n in ("엘렉트라",rival))
                near("R3h 평타 제외",ep["damagePaths"]["normal"],0,0)
                near("R3h 계수 공통",ep["skillDamageBonus"],chosen,0)
                cases.append((s,k,ep,rp,a/b))

    def margins(bonus):
        for s,k,e,r,_ in cases:
            ed = e["D"]*(1+bonus)/(1+chosen)
            weight = weights(PARTY["backDealers"],int(k=="backScore"))[int(k=="backScore")]
            base = ed if s=="S" else r["D"]
            ratio = ((weight*ed/base+e["weaponG"]-e["L"]) /
                     (weight*r["D"]/base+r["weaponG"]-r["L"]))
            yield ratio-1 if s=="S" else 1-ratio
    for margin,(s,k,e,r,ratio) in zip(margins(chosen),cases):
        near("R3h 상대 지수 "+s+k,margin,(ratio-1)*(1 if s=="S" else -1),1e-9)
    # Once both P back constraints fail, raising the bonus can only widen
    # those gaps. Stop when all S conditions hold and no gap can shrink.
    candidates = []
    for step in range(round(part(old,"엘렉트라","S","fcScore")["skillDamageBonus"]*200), 1001):
        bonus = step/200
        gaps = list(margins(bonus))
        candidates.append((not all(v>0 for v in gaps),sum(max(0,-v) for v in gaps),bonus))
        if min(gaps[:4])>0:
            break
    else:
        failures.append("R3h 계수 탐색 범위 부족")
    conflict, gap, best = min(candidates)
    near("R3h 0.5% 간격 최소 오차",chosen,best,0)
    lines += ["",f"- 전 조건 동시 충족 {'불가' if conflict else '가능'} · 최소 오차 계수 {best:.1%} · 상대 지수 대비 미달률 합 {gap:.4f}"]
    for j,(s,k,e,r,_) in enumerate(cases):
        valid = [v for _,_,v in candidates if list(margins(v))[j]>0]
        boundary = (f"{min(valid):.1%} 이상" if s=="S" else f"{max(valid):.1%} 이하") if valid else "3% 이상에서 불가"
        lines.append(f"- {s} {k} {'제외' if j%2 else '장착'} · {boundary}")

    for s in ("P","S"):
        for k in ("fcScore","backScore"):
            earlier,p = (part(db,"알바",s,k) for db in (old,now))
            raw = p["coefficients"]
            for path in ("skill","normal"):
                near("R3h 알바 "+path,p["singleTargetCoefficients"][path],earlier["singleTargetCoefficients"][path],0)
            # Three enemies. Subtract the primary hit and double only the two extras.
            extra = earlier["singleTargetCoefficients"]["fc"]-raw["fc"]
            if k=="fcScore" and extra<=0:
                failures.append("R3h 알바 범위 전환 누락 "+s)
            near("R3h 알바 추가 대상",p["singleTargetCoefficients"]["fc"],raw["fc"]+2*extra,1e-10)
            near("R3h 알바 비가중 D",p["D"],earlier["D"],0)
            for n,e in now.items():
                if e["calculationRole"]=="단일딜" and s in e["partyParts"] and n!="알바":
                    near("R3h 타인 단일 피해 "+n,ranking_damage(part(now,n,s,k)),ranking_damage(part(old,n,s,k)),0)
    for k in ("fcScore","backScore"):
        names = [n for n,e in now.items() if e["calculationRole"]=="단일딜" and "P" in e["indexScores"]]
        for db,tag in ((old,"R3f"),(now,"R3h")):
            lines.append(f"- P 단일딜 {k} {tag} · "+order(db,names,"P",k))
    lines.extend(guide_order_changes(before,data))
    moved = []
    for n,e in now.items():
        changes = []
        for s,group in e["indexScores"].items():
            for k in group:
                a,b = score(old,n,s,k),score(now,n,s,k)
                if abs(b-a)>3:
                    changes.append((abs(b-a),f"{s} {e['calculationRole']} {k} {a:.2f} → {b:.2f}"))
        if changes:
            moved.append((max(changes)[0],n," / ".join(t for _,t in sorted(changes,reverse=True))))
    lines.extend(["",f"3점 초과 {len(moved)}명 중 최대 변동폭 상위 10명 이내",""])
    lines.extend(f"- {n} · {text}" for _,n,text in sorted(moved,reverse=True)[:10])
    lines.extend(["","tests.js 기대값","",
                  f"- 1047행 엘렉트라 S D {part(now,'엘렉트라','S','fcScore')['D']:.10f}",
                  f"- 1048행 각성 베리사 S {score(now,'【각성】 베리사','S','fcScore'):.10f}",
                  f"- 1049행 엘렉트라 P {score(now,'엘렉트라','P','fcScore'):.10f}"])
    return lines


def fc_margins(data, bare, bonus):
    """Signed index points. Only the FC line is a constraint in R3i."""
    result = []
    for s,rival in (("S","에티아"),("P","【각성】 베리사")):
        for d in (data,bare):
            db = {c["name"]:c["estimate"] for c in d["characters"]}
            gem = BASE["crystals"][s]
            e,r = db["엘렉트라"],db[rival]
            parts = {x["id"]:dict(x["partyParts"][s]["fcScore"][gem]) for x in (e,r)}
            p = parts[e["id"]]
            factor = (1+bonus)/(1+p["skillDamageBonus"])
            paths = p["damagePaths"]
            p["D"] = paths["normal"]+factor*(paths["skill"]+paths["fc"])
            # The crystal-off FC component scales, while ordinary attacks stay on.
            share = 1-factor*p["rankedFcOff"]/p["D"]
            if "fcScenarios" in p:
                share = sum(t["weight"]*(1-factor*t["fcOff"]/(t["normal"]+factor*(t["D"]-t["normal"])))
                            for t in p["fcScenarios"])
            p["L"] = away_loss(d["rules"]["fc"]["crystals"][gem],model_role(e),e["crest"],True,share=share)
            guide = [e["id"],r["id"]] if s=="S" else [r["id"],e["id"]]
            line = line_indices({x["id"]:x for x in (e,r)},parts,guide,"fcScore")
            result.append(line[guide[0]]["score"][0]-line[guide[1]]["score"][0])
    return result


def index_movers(left, right, limit):
    moved = []
    for n,e in right.items():
        changes = []
        for s,group in e["indexScores"].items():
            for k,row in group.items():
                if s=="F" and k=="backScore":
                    continue
                x,y = left[n]["indexScores"][s][k]["score"][0],row["score"][0]
                if abs(x-y)>3:
                    changes.append((abs(x-y),f"{s} {model_role(e)} {k} {x:.2f} → {y:.2f}"))
        if changes:
            moved.append((max(changes)[0],n," / ".join(t for _,t in sorted(changes,reverse=True))))
    return ["",f"3점 초과 {len(moved)}명 중 상위 {limit}명 이내","",
            *(f"- {n} · {t}" for _,n,t in sorted(moved,reverse=True)[:limit])]


def ordinary_report(before,raised,stacked,data,bare,near,failures):
    def people(d):
        return {c["name"]:c["estimate"] for c in d["characters"]}
    def piece_of(db,n,s,k="fcScore"):
        parts = db[n]["partyParts"][s][k]
        return parts[BASE["crystals"].get(s,"붕괴")]
    def score(db,n,s,k="fcScore"):
        return db[n]["indexScores"][s][k]["score"][0]
    now = people(data)
    low = [n for n,e in now.items() if e["basis"]["group"]=="R·SR"]
    near("R3i R·SR 인원",len(low),33,0)
    if "히마리" not in low:
        failures.append("R3l 히마리 R·SR 분류 누락")
    lux = {n:e["basis"] for n,e in now.items() if e["basis"]["group"]=="룩스노바"}
    near("R3l 룩스노바 SSR 인원",len(lux),7,0)
    for n,b in lux.items():
        near("R3l 명함 "+n,b["stage"],0,0)
        near("R3l 스킬 "+n,b["skillLevel"],1,0)
        near("R3l 어빌리티 "+n,max(b["abilityTiers"].values()),0,0)
    for n in low:
        b = now[n]["basis"]
        near("R3i 4돌 "+n,b["stage"],4,0)
        near("R3i 스킬 "+n,b["skillLevel"],5,0)
    near("R3i 10번째 미발동과 중첩",receipt_stacks([(0,9,1),(5,1,1),(6,2,1),(7,1,1),(88,1,1)],10,15),32/90,0)
    kururu = piece_of(now,"쿠루루","F")
    near("R3i 연격과 시전",kururu["normals"],19.33*(30-1.4)/30,1e-9)
    near("R3i 무강화 평타",kururu["coefficients"]["normal"],kururu["normals"]/3,1e-9)
    near("R3i 레비엔느 10개 이전",piece_of(now,"레비엔느","F")["weaponStacks"],0,0)
    lev = piece_of(now,"레비엔느","F")
    near("R3i 세 번째 평타 교체",lev["coefficients"]["normal"],lev["normals"]*(2+1.333)/9,1e-9)
    near("R3i 레비엔느 강화",piece_of(now,"레비엔느","F")["enhanced"],
         piece_of(now,"레비엔느","F")["normals"]/3,1e-9)
    near("R3i 디아나 전부 강화",piece_of(now,"디아나","S")["plainNormalD"],0,0)
    for n,e in now.items():
        for s,group in e["partyParts"].items():
            for k,gems in group.items():
                for p in gems.values():
                    near("R3i 평타 합 "+n,p["damagePaths"]["normal"],p["plainNormalD"]+p["enhancedNormalD"],1e-9)
                    if s=="A" or e["weapon"].get("weaponType")==TIME["healingType"]:
                        near("R3i 비전투 "+n,p["plainNormalD"],0,0)
                    if REVIEW["weaponEffects"][e["weapon"]["name"]].get("stackOnReceipt"):
                        near("R3i 너클 "+n,p["weaponG"],p["weaponStacks"]*.10/1.30,1e-9)
    for k in ("fcScore","frontWithout"):
        leaders = [score(now,n,"F",k) for n,e in now.items() if e["section"]=="F" and model_role(e)=="단일딜"]
        near("R3i 비수록 선두 "+k,max(leaders),100,1e-9)
    # Reproduce the R3f cycle without using character-specific score rules.
    sample = {i:now[n] for i,n in enumerate(("쿠루루","레비엔느"),1)}
    old_parts = {i:dict(D=d,weaponG=g,G=g,survival=0,E=0,L=0,fc=1) for i,d,g in
                 ((1,1574,.156),(2,10949,.064))}
    fixed = line_indices(sample,old_parts,[],"fcScore")
    near("R3i 분모 순환 방지",fixed[2]["damageReference"],10949,0)
    near("R3i 고정 분모",fixed[2]["raw"][0],.02+.064,1e-9)
    lines = ["","### R3i 실측 · 4돌, 너클, 일반 평타","",f"R·SR {len(low)}명 · "+", ".join(low),"",
             "| 단계 | 조건 | F 단일딜 순위 | 쿠루루 중첩 / 무기 G | 레비엔느 중첩 / 무기 G |",
             "|---|---|---|---|---|"]
    for tag,d in (("R3h",before),("4돌만",raised),("중첩·분모까지",stacked),("R3i",data)):
        db = people(d)
        for k in ("fcScore","frontWithout"):
            candidates = sorted(((score(db,n,"F",k),n) for n,e in db.items()
                                 if e["section"]=="F" and model_role(e)=="단일딜"),reverse=True)
            order = " > ".join(f"{n} {v:.2f}" for v,n in candidates)
            cells = []
            for n in ("쿠루루","레비엔느"):
                p = piece_of(db,n,"F",k)
                cells.append(f"{p['weaponStacks']:.5f} / {p['weaponG']:.3%}")
            lines.append(f"| {tag} | {k} | {order} | "+" | ".join(cells)+" |")
    lines += ["","F 단일딜의 기준 피해와 본인 피해 몫 (양 크리스탈 평균)",""]
    for tag,d in (("R3h",before),("R3i",data)):
        db = people(d)
        for n in ("쿠루루","레비엔느"):
            line = db[n]["indexScores"]["F"]["fcScore"]
            parts = average_parts(list(db[n]["partyParts"]["F"]["fcScore"].values()))
            lines.append(f"- {tag} {n} · D {parts['D']:.2f} / 기준 {line['damageReference']:.2f}, "
                         f"본인 {line['raw'][0]-parts['weaponG']:.3%}, 정열 지급 {parts['grants'].get('정열',0):.4f}회/30초")
    lines += ["","| 인물·참가 기준 | 평타 횟수 | 교체 횟수 | 일반 피해 | 강화 피해 | 스킬 + FC | D |",
              "|---|---:|---:|---:|---:|---:|---:|"]
    for n,s in (("레비엔느","F"),("쿠루루","F"),("【각성】 베리사","P"),("엘렉트라","S"),("알바","P"),("디아나","S")):
        p = piece_of(now,n,s)
        paths = p["damagePaths"]
        lines.append(f"| {n} {s} | {p['normals']:.3f} | {p['enhanced']:.3f} | {p['plainNormalD']:.2f} | "
                     f"{p['enhancedNormalD']:.2f} | {paths['skill']+paths['fc']:.2f} | {p['D']:.2f} |")
    selected = piece_of(now,"엘렉트라","S")["skillDamageBonus"]
    candidates = []
    for step in range(1001):
        v = step/200
        m = fc_margins(data,bare,v)
        # Relative shortfalls use the opponent's index as in R3h.
        loss = sum(max(0,-x)/(100-x if j<2 else 100) for j,x in enumerate(m))
        candidates.append((min(m)<=0,loss,v))
        if min(m[:2])>0 and max(m[2:])<0:
            break
    conflict,loss,best = min(candidates)
    near("R3i FC 네 조건 최소 계수",selected,best,0)
    margins = fc_margins(data,bare,selected)
    for j,db in enumerate((now,people(bare))):
        near("R3i S 지수 재현",margins[j],score(db,"엘렉트라","S")-score(db,"에티아","S"),1e-8)
        near("R3i P 지수 재현",margins[j+2],score(db,"【각성】 베리사","P")-score(db,"엘렉트라","P"),1e-8)
    lines += ["",f"FC 네 조건 동시 충족 {'불가' if conflict else '가능'} · 최소 계수 {best:.1%} · 미달률 합 {loss:.5f}",
              "","| 추가율 | S 장착 | S 제외 | P 장착 | P 제외 |","|---|---:|---:|---:|---:|"]
    for v in sorted({selected,.075,*(j/200 for j in range(10,41,5))}):
        lines.append(f"| {v:.1%} | "+" | ".join(f"{x:+.3f}" for x in fc_margins(data,bare,v))+" |")
    lines.extend(["","P 단일딜 참가 가이드 재확인",""])
    for label,d in (("R3h",before),("4돌만",raised),("R3i",data),("R3i 유니크 제외",bare)):
        row = next(v for v in d["estimateGuide"]["lines"] if v["section"]=="P" and v["role"]=="단일딜")
        names = {c["id"]:c["name"] for c in d["characters"]}
        db = people(d)
        lines.append("- "+label+" · "+" > ".join(f"{names[i]} {score(db,names[i],'P'):.2f}" for i in row["order"]))
    for label,a,b,limit in (("4돌만",before,raised,12),("일반 평타와 후방 재산정",stacked,data,15),
                            ("R3h → R3i 전체",before,data,15)):
        left,right = people(a),people(b)
        lines += ["","#### "+label,*guide_order_changes(a,b)]
        lines.extend(index_movers(left,right,limit))
    lines += ["","#### R3i tests.js 숫자 대조",""]
    for line,n,s,field in ((1046,"【각성】 베리사","P","D"),(1047,"엘렉트라","S","D"),
                           (1048,"【각성】 베리사","S","score"),(1049,"엘렉트라","P","score"),
                           (1051,"베스페라","F","E"),(1052,"베스페라","F","support"),(1054,"스칼렛","F","score"),
                           (1056,"베스페라","F","support"),(1057,"스칼렛","F","score"),
                           (1068,"밀티유","P","weaponCharge"),(1069,"밀티유","P","H"),
                           (1070,"밀티유","P","perTarget"),(1071,"밀티유","P","weaponG"),
                           (1072,"샤논","P","G"),(1073,"아야메","S","G"),(1074,"아야메","P","score"),
                           (1076,"아야메","P","L")):
        k = "frontWithout" if line in (1056,1057) else "fcScore"
        p = piece_of(now,n,s,k)
        x = score(now,n,s,k) if field=="score" else p["healing"][field] if field=="perTarget" else p[field]
        lines.append(f"- {line}행 {n} {field} {x:.10f}")
    return lines


def skill_report(before,data,bare,near,failures):
    old,now = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,data)]
    near("R3j 일반 공격력",TIME["ordinary"]["rate"],1,0)
    buffs = Buffs()
    for text in ("スキルで与えるダメージが", "スキル与ダメージUP", "スキルダメージUP"):
        buffs.put(kind_of(dict(text=text,effect="피해")),.20)
    buffs.put(kind_of(dict(text="スキル発動時、自身に与ダメージUP",effect="피해")),.10)
    buffs.put("피해凍結",.05)
    near("R3j 스킬·FC",buffs.damage(1),.35,0)
    near("R3j 일반·강화 평타",buffs.damage(0),.15,0)
    for fc,expected in ((30,.25),(0,.20)):
        fraction = skill_damage_share(dict(skill=10,fc=fc,normal=40 if fc else 30))
        near("R3j 아군 피해 가중",buffs.damage(fraction),expected,0)
    near("R3j 피해 없는 수혜자",skill_damage_share(dict(skill=0,fc=0,normal=0)),0,0)
    lines = ["","### R3j 실측 · R3i → R3j","",
             "| 인물·참가 | 일반 평타 | 강화 평타 | 스킬 | FC | D | 참가 지수 | 비참가 지수 |",
             "|---|---:|---:|---:|---:|---:|---:|---:|"]
    def change(a,b):
        return f"{a:.2f} → {b:.2f}"
    for n,s in (("레비엔느","F"),("쿠루루","F"),("【각성】 베리사","P"),("엘렉트라","S"),("알바","P"),("디아나","S")):
        def cells(db):
            e = db[n]
            p = e["partyParts"][s]["fcScore"][BASE["crystals"].get(s,"붕괴")]
            rows = e["indexScores"][s]
            return (p["plainNormalD"],p["enhancedNormalD"],p["damagePaths"]["skill"],p["damagePaths"]["fc"],
                    p["D"],rows["fcScore"]["score"][0],rows["frontWithout" if s=="F" else "backScore"]["score"][0])
        lines.append(f"| {n} {s} | "+" | ".join(change(a,b) for a,b in zip(cells(old),cells(now)))+" |")
    lines += ["","피해는 F에서 붕괴 기준, 지수는 해당 줄 기준이다. F 비참가는 frontWithout이다.","",
              "| 스킬 피해 지원 | 크리스탈 | 직접 G | 줄 원점수 | 줄 지수 |","|---|---|---:|---:|---:|"]
    for n,e in now.items():
        for s,group in e["partyParts"].items():
            for k,gems in group.items():
                for name,p in gems.items():
                    first = old[n]["partyParts"][s][k][name]
                    for field in ("D","plainNormalD","enhancedNormalD"):
                        near(f"R3j {n} {s} {k} {name} {field}",p[field],first[field],0)
                    targets = [r for r in p["recipients"] if r.get("skillBuff")]
                    if targets and not (s=="F" and k=="backScore"):
                        x,y = (db[n]["indexScores"][s][k] for db in (old,now))
                        lines.append(f"| {n} {s} {k} | {name} | {first['direct']:.3%} → {p['direct']:.3%} | "
                                     f"{x['raw'][0]:.5f} → {y['raw'][0]:.5f} | {change(x['score'][0],y['score'][0])} |")
                        if p["direct"] > first["direct"]+1e-10:
                            failures.append(f"R3j {n} {s} {k} {name} 스킬 한정 후 직접 G 증가")
    for gem,s,n in (("붕괴","P","【각성】 베리사"),("허공","S","엘렉트라")):
        r = now["피코"]["partyParts"]["A"]["fcScore"][gem]["recipients"][PARTY["front"]]
        paths = now[n]["partyParts"][s]["fcScore"][gem]["damagePaths"]
        near("R3j 피코 첫 수혜자",r.get("skillRecipient",-1),now[n]["id"],0)
        fraction = 1-paths["normal"]/sum(paths.values())
        near("R3j 피코 평타 제외",r.get("skillDamageShare",-1),fraction,1e-10)
        taken = 0 if s=="P" else .60
        # R3l: Pico at Lv1 grants 20% skill damage and no unlocked crit tier.
        expected = (1+.062/1.30)*(1+.20*fraction/(1+taken))-1
        near("R3j 피코 실제 수혜 "+n,r["damage"],expected,1e-9)
        if r["damage"] >= old["피코"]["partyParts"]["A"]["fcScore"][gem]["recipients"][PARTY["front"]]["damage"]:
            failures.append("R3j 피코 평타까지 강화 "+gem)
    lines += guide_order_changes(before,data) + index_movers(old,now,12)
    lines += ["","FC 지수 차이 · S는 엘렉트라 − 에티아, P는 각성 베리사 − 엘렉트라. 양수면 충족한다.","",
              "| 추가율 | S 장착 | S 제외 | P 장착 | P 제외 |","|---|---:|---:|---:|---:|"]
    for step in range(41):
        margins = fc_margins(data,bare,step/200)
        lines.append(f"| {step/200:.1%} | "+" | ".join(f"{x:+.3f}" for x in margins)+" |")
    return lines


@contextmanager
def r3l_rules():
    """Replay through R3l at standard SSR stage 2, before the R3m changes."""
    from unittest.mock import patch
    single = MODEL["singleTarget"]
    previous = {i:dict(spec,splashWeight=.5) for i,spec in single["overrides"].items()}
    with patch.dict(MODEL,conditionalUptime={}), patch.dict(REF["stages"], {"통상":2}), patch.dict(single,overrides=previous), \
            patch.dict(OFF,farthest=[],fcTargets={},rearRatio=[7,6]), \
            patch.object(Window,"rank_delta",False), patch.object(sys.modules[__name__],"ALL_TARGET_WHATIF",False):
        yield


def r3m_report(before,data,near,failures):
    old,now = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,data)]
    near("R3m 알바 3인 전환",single_target_share(3,caster=now["알바"]["id"]),2.5,0)
    near("R3m 일반 3인",single_target_share(3),1.5,0)
    lines = ["","### R3m 실측 · R3l → R3m","",
             "| 인물 | 참가 지수 | 비참가 지수 | 참가 시 순위 계산용 피해 |",
             "|---|---:|---:|---:|"]
    for n in ("알바","위스테리아","【각성】 베리사","크리스티","히마리","엘렉트라"):
        for s in ("P","S"):
            x,y = old[n],now[n]
            def cells(e):
                return [e["indexScores"][s][k]["score"][0] for k in ("fcScore","backScore")] + [
                    ranking_damage(e["partyParts"][s]["fcScore"][BASE["crystals"][s]])]
            lines.append(f"| {n} {s} | "+" | ".join(f"{a:.6f} → {b:.6f}" for a,b in zip(cells(x),cells(y)))+" |")
            for k,parts in y["partyParts"][s].items():
                for gem,p in parts.items():
                    prev = x["partyParts"][s][k][gem]
                    label = f"R3m {n} {s} {k} {gem} "
                    for path,value in prev["damagePaths"].items():
                        factor = 6/7 if n=="위스테리아" else 1
                        if n in ("크리스티","히마리") and path in ("skill","fc"):
                            factor = 5/3
                        if n=="엘렉트라" and path=="fc":
                            # Both replays use 7/6. Only FC reach changes from 3 to 4.
                            factor = 4/3
                        near(label+path,p["damagePaths"][path],value*factor,1e-10)
                    if n=="위스테리아":
                        for field in ("plainNormalD","enhancedNormalD","singleTargetD"):
                            near(label+field,p[field],prev[field]*6/7,1e-10)
                    elif n=="알바":
                        raw = prev["coefficients"]["fc"]
                        extra = prev["singleTargetCoefficients"]["fc"]-raw
                        near(label+"추가 대상",p["singleTargetCoefficients"]["fc"],raw+1.5*extra,1e-10)
                        if k=="fcScore" and extra<=0:
                            failures.append(label+"범위 전환 누락")
                    elif n=="【각성】 베리사":
                        # Independent 5-target hit totals per FC, normalized to three enemies.
                        per_fc = {"붕괴":9360.565811300741,"허공":12470.765814495917}[gem]
                        delta = per_fc*4.32/3 if k=="fcScore" else 0
                        near(label+"Rank 추가 피해",p["damagePaths"].get("crystalRank",0),delta,1e-10)
                        near(label+"Rank 포함 D",p["D"],prev["D"]+delta,1e-10)
                        near(label+"지원",p["G"],prev["G"],1e-10)
                        if k=="backScore":
                            near(label+"비참가 지수",y["indexScores"][s][k]["byCrystal"][gem][0],
                                 x["indexScores"][s][k]["byCrystal"][gem][0],1e-10)
    lines += ["","#### 각성 베리사 · 크리스탈 Rank+3","",
              "| 계열 | 크리스탈 | FC당 추가 D | 30초 추가 D | 총 D | 참가 지수 |",
              "|---|---|---:|---:|---:|---:|"]
    berisa = now["【각성】 베리사"]
    electra = now["엘렉트라"]
    near("R3m3 엘렉트라 S 피해",electra["partyParts"]["S"]["fcScore"]["허공"]["D"],24250.501782568906,1e-6)
    near("R3m3 엘렉트라 P 참가",electra["indexScores"]["P"]["fcScore"]["score"][0],80.601734907380,1e-5)
    near("R3m3 각성 베리사 S 참가",berisa["indexScores"]["S"]["fcScore"]["score"][0],108.799069037290,1e-5)
    for s in ("P","S"):
        gem = BASE["crystals"][s]
        p = berisa["partyParts"][s]["fcScore"][gem]
        bonus = p["damagePaths"].get("crystalRank",0)
        index = berisa["indexScores"][s]["fcScore"]["score"][0]
        lines.append(f"| {s} | {gem} | {bonus/p['fc']:.6f} | {bonus:.6f} | {p['D']:.6f} | {index:.6f} |")
    return lines + guide_order_changes(before,data) + index_movers(old,now,15)


def mana_report(before,data,bare,near,failures,before_m=None,before_n=None,before_o=None):
    old,now = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,data)]
    mana_now = {c["name"]:c["estimate"] for c in before_m["characters"]} if before_m else now
    def part(n,s,k="fcScore",gem=None,*,db=now):
        return db[n]["partyParts"][s][k][gem or BASE["crystals"].get(s,"붕괴")]
    def replay_part(n,s,k="fcScore"):
        return part(n,s,k,db=mana_now)
    def index(db,n,s,k):
        return db[n]["indexScores"][s][k]["score"][0]
    budgets = data["rules"]["assist"]["budgets"]
    buffs = Buffs()
    buffs.put("피해",.12)
    buffs.put("피해스킬",.2)
    for path,amount in (("skill",.32),("fc",.32),("normal",.12),("enhanced",.12)):
        near("R3k 스킬 피해 "+path,buffs.packet(path),amount,0)
    lines = ["","### R3k 실측 · 마나 예산","",
             "| 충전 | 자연 | 주기 | 회복 지출 | 환급 | 백 마나 | FC | 짝수 비율 |","|---|---:|---:|---:|---:|---:|---:|---:|"]
    names = {e["id"]:n for n,e in now.items()}
    near("P5 예산 수",len(budgets),8,0)
    for b,n in zip(budgets,(4.32,5.25,3.0075,3.9375,1.32,2.25,6.0075,6.9375)):
        near("R3k 백 비용",b["cost"],4,0)
        near("R3k FC "+b["key"],b["count"],n,0)
        near("R3k 기대 횟수",sum(v["count"]*v["weight"] for v in b["scenarios"]),n,0)
        near("R3k 회복 비용",b["spent"],9 if b["gemma"] else 0,0)
        near("R3k 환급",b["refund"],5.28 if b["gemma"] else 0,0)
        if "chargers" in b:
            near("P5 동시 충전",b["periodic"],18.75,0)
            label = " + ".join(names[i] for i in b["chargers"])
        else:
            label = names.get(b["charger"],"없음")
        lines.append(f"| {label} | {b['natural']:g} | {b['periodic']:g} | "
                     f"{b['spent']:g} | {b['refund']:g} | {b['net']:g} | {n:g} | {b['fcShare']:.3%} |")
    for e in now.values():
        section = e["section"]
        require(e["score"] == e["fcScore"] and "_windows" not in e, f'{e["id"]} 기본 점수 누락')
        for key in e["partyParts"][section]:
            require(e[key] == e["familyScores"][section][key] == e["indexScores"][section][key]["raw"],
                    f'{e["id"]} {key} 기본 마나 예산 불일치')
        near("P5 대체 지수 수",len(e["budgetScores"]),7,0)
        for budget in budgets[1:]:
            for s,group in e["indexScores"].items():
                for k in group:
                    row = e["budgetScores"][budget["key"]][s][k]
                    require(pair(row["score"]) and all(pair(v) for v in row["byCrystal"].values()),"마나별 지수")
    near("R3k 백",replay_part("디아나","S")["fc"],1.44,0)
    near("R3k 비참가",replay_part("디아나","S","backScore")["fc"],0,0)
    near("R3k 어시스트 FC",replay_part("젬마","A")["fc"],1,0)
    near("R3k 환급 1회",replay_part("젬마","A")["refund"],1.76,0)
    near("R3k 짝수",replay_part("엘렉트라","S")["fcCrystalShare"],2/4.32,0)
    near("R3k 후발",replay_part("【각성】 베리사","P")["fcCrystalShare"],1,0)
    for n,rate in (("멜리사",2/15),("【수영복】 헤일리",1.5/20)):
        near("R3k Lv10 "+n,replay_part(n,"A")["periodic"],rate,0)
    near("R3k 개막 마나",replay_part("에밀리","A")["openingManaWindowG"],
         4.1*.9/4*(.68/7+.32/8),0)
    def check_etia(label,db,expected):
        lines.extend(["",label+" · 에티아의 회차별 충격 보유량과 소비",""])
        cases = db["에티아"]["partyParts"]["S"]["fcScore"]["허공"]["fcScenarios"]
        near(label+" 에티아 시나리오 수",len(cases),len(expected),0)
        for case in cases:
            rows = case["fcTimeline"]
            lines.append(f"- {case['weight']:.2%} · "+", ".join(
                f"{v['time']:g}초 {v['held']:g}개({v['used']:g}개 사용)" for v in rows))
            near(label+" 에티아 시계",len(rows),round(case["fc"]*3),0)
            if [v["held"] for v in rows]!=expected.get(len(rows)):
                failures.append(f"{label} 에티아 충격 {rows}")
            for i,row in enumerate(rows):
                near(label+" 시전 시각",row["time"],90*(i+.5)/len(rows),0)
                near(label+" 소비",row["used"],5 if row["held"]>=5 else 0,0)
    with fight_clock(5,3):
        near("R3k 누적",capped_average([(t,.05,None,.4) for t in FC_TIMES])[0],.125,0)
        near("R3k 지급 중첩",receipt_stacks([(0,10,0)]+[(t,1,1) for t in FC_TIMES],10,15),69/90,0)
        near("R3k 충격",sum(r["used"] for r in consume_timeline([(0,4),(9,1),(44,5)],5)),10,0)
    if before_m:
        check_etia("R3k 통상 2돌",mana_now,{4:[5,2,5,3],5:[5,2,4,6,3]})
    lines += ["","| 인물 | 참가 지수 R3j → R3k | 비참가 지수 | 참가 원점수 | 참가 D | 참가 지원 |",
              "|---|---:|---:|---:|---:|---:|"]
    for n,sections in (("레비엔느","F"),("쿠루루","F"),("【각성】 베리사","PS"),("엘렉트라","SP"),
                       ("알바","P"),("디아나","S"),("에티아","SP"),("밀티유","PS"),
                       ("피코","A"),("에밀리","A"),("젬마","A"),("멜리사","A")):
        for s in sections:
            def cells(db):
                e = db[n]
                p = e["partyParts"][s]["fcScore"]
                p = p[BASE["crystals"][s]] if s in BASE["crystals"] else average_parts(list(p.values()))
                return [index(db,n,s,"fcScore"),index(db,n,s,"frontWithout" if s=="F" else "backScore"),
                        e["indexScores"][s]["fcScore"]["raw"][0],p["D"],p["support"]]
            lines.append(f"| {n} {s} | "+" | ".join(f"{x:.5f} → {y:.5f}" for x,y in zip(cells(old),cells(mana_now)))+" |")
    lines += guide_order_changes(before,before_m or data)+index_movers(old,mana_now,15)
    if before_m and before_n:
        lines += r3m_report(before_m,before_n,near,failures)
    r3n = {c["name"]:c["estimate"] for c in before_o["characters"]} if before_o else now
    lines += ["","### R3n 실측 · 통상 SSR 1돌"]
    standard = [e for e in r3n.values() if e["basis"]["group"]=="통상"]
    near("R3n 통상 SSR 인원",len(standard),36,0)
    for e in standard:
        near(f"R3n {e['id']} 돌파",e["basis"]["stage"],1,0)
        near(f"R3n {e['id']} 스킬",e["basis"]["skillLevel"],2,0)
    check_etia("R3n 통상 1돌",r3n,{4:[1,3,6,4],5:[1,3,5,2,4]})
    near("R3n 엘렉트라 P 참가",index(r3n,"엘렉트라","P","fcScore"),82.27875942632473,1e-5)
    near("R3n 각성 베리사 S 참가",index(r3n,"【각성】 베리사","S","fcScore"),106.01064484451967,1e-5)
    near("R3n 각성 베리사 P 피해",part("【각성】 베리사","P",db=r3n)["D"],33131.269301471810,1e-6)
    near("R3n 베스페라 E",part("베스페라","F",db=r3n)["E"],1347067.807296953164,1e-6)
    near("R3n 스칼렛 참가",index(r3n,"스칼렛","F","fcScore"),46.732347666442,1e-5)
    near("R3n 스칼렛 비참가",index(r3n,"스칼렛","F","frontWithout"),57.965834444223,1e-5)
    lines += ["","### R3o 실측 · 후방 보정 7/6 → 5/4","",
              "| 인물 | 계열 | fcScore | backScore |","|---|---|---:|---:|"]
    near("R3o 엘렉트라 S 피해",part("엘렉트라","S")["D"],25982.680481323827,1e-6)
    near("R3o 엘렉트라 P 참가",index(now,"엘렉트라","P","fcScore"),87.06825481416337,1e-5)
    near("R3o 각성 베리사 S 참가",index(now,"【각성】 베리사","S","fcScore"),97.90968500800382,1e-5)
    if before_o:
        for n in ("엘렉트라","【각성】 베리사","위스테리아"):
            # FC reach is already four in R3n. Only the rear ratio changes.
            factor = (5/4)/(7/6) if n=="엘렉트라" else 1
            for s in ("P","S"):
                cells = []
                for k in ("fcScore","backScore"):
                    cells.append(f"{index(r3n,n,s,k):.6f} → {index(now,n,s,k):.6f}")
                    for gem,p in r3n[n]["partyParts"][s][k].items():
                        current = part(n,s,k,gem)
                        for path,value in p["damagePaths"].items():
                            near(f"R3o {n} {s} {k} {gem} {path}",current["damagePaths"][path],value*factor,1e-10)
                if n!="위스테리아":
                    lines.append(f"| {n} | {s} | "+" | ".join(cells)+" |")
    lines += ["","엘렉트라 FC 차이 · S 엘렉트라 − 에티아, P 각성 베리사 − 엘렉트라","",
              "| 추가율 | S 장착 | S 제외 | P 장착 | P 제외 |","|---|---:|---:|---:|---:|"]
    for step in range(41):
        margins = fc_margins(data,bare,step/200)
        lines.append(f"| {step/200:.1%} | "+" | ".join(f"{x:+.3f}" for x in margins)+" |")
        if not step:
            for j,d in enumerate((data,bare)):
                db = {c["name"]:c["estimate"] for c in d["characters"]}
                for offset,s,a,b in ((0,"S","엘렉트라","에티아"),(2,"P","【각성】 베리사","엘렉트라")):
                    near("R3o FC 차이",margins[j+offset],index(db,a,s,"fcScore")-index(db,b,s,"fcScore"),1e-8)
    # Keep the heading and its rows in one block for blank-line based readers.
    lines += ["","#### P3 tests.js 대조"]
    first_row = len(lines)
    for line,n,s,f in ((1046,"【각성】 베리사","P","D"),(1047,"엘렉트라","S","D"),
                       (1048,"【각성】 베리사","S","score"),(1049,"엘렉트라","P","score"),
                       (1051,"베스페라","F","E"),(1052,"베스페라","F","support"),(1054,"스칼렛","F","score"),
                       (1056,"베스페라","F","support"),(1057,"스칼렛","F","score"),
                       (1061,"에어리엘","S","reviveEhp"),(1062,"에밀리","A","crest"),(1064,"피코","A","crest"),
                       (1068,"밀티유","P","weaponCharge"),(1069,"밀티유","P","H"),(1070,"밀티유","P","perTarget"),
                       (1071,"밀티유","P","weaponG"),(1072,"샤논","P","G"),(1073,"아야메","S","G"),
                       (1074,"아야메","P","score"),(1076,"아야메","P","L"),(1077,"【각성】 베리사","S","L")):
        for k in (("frontWithout",) if line in (1056,1057) else ("fcScore","backScore") if 1061<=line<=1064 else ("fcScore",)):
            p = part(n,s,k,"허공" if s=="A" else None)
            value = index(now,n,s,k) if f=="score" else p["healing"][f] if f=="perTarget" else p[f]
            lines.append(f"- {line}행 {n} {k} {f} {value:.12f}")
            if line==1074:
                lines.append(f"- 1075행 {floor(value*10+.5)/10:g}")
    etia = now["에티아"]
    hit = next(v for v in etia["evidence"] if v["source"]=="action" and v["kind"]=="피해")
    near("R3n 에티아 스킬 근거",hit["level"],2,0)
    near("R3n 에티아 총 계수",hit["total"],89.2,0)
    lines.append(f"- 1126행 에티아 [{etia['id']},{hit['level']},{hit['total']:g}]")
    lines.append(f"- 1138행 에티아 e.level==={hit['level']}")
    near("P3 tests.js 대조 행 수",len(lines)-first_row,27,0)
    return lines


def p3_report(before, data, near, failures):
    old, now = [{c["name"]:c["estimate"] for c in d["characters"]} for d in (before,data)]
    name = "크리스티"
    rule = MODEL["conditionalUptime"][str(now[name]["id"])]
    u = rule["uptime"]
    near("P3 조건부 발동률",u,1/3,1e-15)
    for db,label,plain,extra in ((old,"P1",865.20991,25878.66905),(now,"P3",6018.27025,8626.22302)):
        p = db[name]["partyParts"]["P"]["backScore"]["붕괴"]
        near(label+" 크리스티 일반 평타",p["plainNormalD"],plain,1e-7)
        near(label+" 크리스티 강화 평타",p["enhancedNormalD"],extra,1e-7)
    if not any(rule["trigger"] in s and f"사용자 결정으로 {u:.0%}" in s for s in now[name]["unknown"]):
        failures.append("P3 조건부 평타 발동 근거 누락")
    lines = ["","### P3 실측 · 크리스티 30초 기준 P1 → P3","",
             "| 계열 | 자리 | 일반 평타 | 강화 평타 | 평타 합 | 총 D | 지수 | 전체공격 순위 |",
             "|---|---|---:|---:|---:|---:|---:|---:|"]
    moved = []
    for s,group in now[name]["indexScores"].items():
        for key in group:
            def row(db):
                e = db[name]
                scores = [(v["indexScores"][s][key]["score"],-v["id"]) for v in db.values()
                          if s in v["indexScores"] and model_role(v)==model_role(e)]
                score = e["indexScores"][s][key]["score"]
                rank = sorted(scores,reverse=True).index((score,-e["id"]))+1
                gems = e["partyParts"][s][key]
                p = gems[BASE["crystals"][s]] if s in BASE["crystals"] else average_parts(list(gems.values()))
                return (p["plainNormalD"],p["enhancedNormalD"],p["damagePaths"]["normal"],p["D"],score[0]), rank
            a, r = row(old)
            b, t = row(now)
            if r != t:
                moved.append(f"{s} {key} {r}위 → {t}위")
            lines.append(f"| {s} | {key} | "+" | ".join(f"{x:,.2f} → {y:,.2f}" for x,y in zip(a,b))+f" | {r} → {t} |")
            for gem,p in now[name]["partyParts"][s][key].items():
                prev = old[name]["partyParts"][s][key][gem]
                label = f"P3 {s} {key} {gem} "
                plain = prev["normals"]*TIME["ordinary"]["rate"]/ENEMIES
                near(label+"기존 강화 기회 양수",int(prev["enhanced"]>0),1,0)
                near(label+"강화 횟수",p["enhanced"],prev["enhanced"]*u,1e-10)
                near(label+"일반 평타 복원",p["coefficients"]["normal"],
                     prev["coefficients"]["normal"]*u+plain*(1-u),1e-10)
                near(label+"강화당 충격 1개",p["grants"].get("충격",0),p["enhanced"],1e-10)
                near(label+"FC 조건 충격",p["beforeFC"].get("충격",0),p["enhanced"],1e-10)
                near(label+"평타 합",p["damagePaths"]["normal"],p["plainNormalD"]+p["enhancedNormalD"],1e-10)
    return [*lines,"","순위 변동 · "+(", ".join(moved) or "없음")]


def self_test(data, before_cumulative=None, before_opening=None, before_r3=None, before_away=None,
              before_crystal=None, before_cleanse=None, before_weight=None, before_crests=None, bare=None,
              before_h=None, bare_f=None, before_i=None, bare_h=None, raised=None, stacked=None, before_j=None,
              before_k=None, legacy_bare=None, replay_h=None, hand_basis=None, before_m=None, before_n=None,
              before_o=None, before_p3=None):
    failures = []
    def near(label, value, expected, tolerance=.005):
        if not isclose(value, expected, rel_tol=tolerance, abs_tol=1e-10):
            failures.append(f"{label}: {value} ≠ {expected}")
    for ref in (0, 1e-16, -1e-16, -1):
        near("P1 지수 분모 보호", index_scale(ref), 0, 0)
    near("P1 유효한 양수 분모", index_scale(.01), 10000, 0)
    probe = dict(role="방어력 감소",secondary=[],evidence=[],weapon={"grade":"A"})
    tiny = dict(G=1e-16,L=0,survival=0,D=0,fc=0)
    repaired = line_indices({1:probe,2:probe},{1:tiny,2:dict(tiny,G=.05)},[1],"backScore")
    near("P1 비참가 양수 기준 대체",repaired[2]["score"][0],100,0)
    near("P1 전원 출장 손실",line_indices({1:probe},{1:dict(tiny,G=.01,L=.05,awayG=-.04)},
                                        [1],"fcScore")[1]["score"][0],0,0)
    for down, armor, multiple in zip((0,.075,.171,.425,.5,.596,.671,.746,.9,.93,1.5),
                                    (27,24,22,15,13,10,8,6,2,1,1),
                                    (1,1.061,1.108,1.342,1.441,1.643,1.837,2.121,3.674,5.196,5.196)):
        near("DEF", defence(down), armor)
        near("배수", round(sqrt(27/defence(down)), 3), multiple, 0)
    for name, wrong, expected in (("붕괴", "충격", .0691), ("허공", "정열", .0625)):
        gem = data["rules"]["fc"]["crystals"][name]
        for role in ("단일딜", "딜포터", "방어력 감소", "서포터"):
            near(name+" 한 명분", away_loss(gem, role, wrong, True, base=True), expected)
            near(name+" R3", away_loss(gem, role, wrong, True), expected*1.5)
            near(name, away_loss(gem, role, wrong, False), 0)
            near(name, away_loss(gem, role, gem["bonus"]["crest"], True), 0)
        for role in OFF["awayExclude"]:
            near(name, away_loss(gem, role, wrong, True), 0)
    for wt, n in ((1050,9.04),(1040,12.88),(1060,10.71),(1080,0)):
        near("평타", normals(wt), n)
    near("행동 간격", normals(1050, delay=.3), 6.95)
    near("회복 대상", healed(7,2), 3)
    near("스택", average_stacks(15,10), 5)
    near("교환", 100*EXCHANGE*.025, 10)
    near("기본 회심", critical(0,1.5)[0], 0)
    near("확정 회심", critical(.999,1.5)[0], 1)
    near("비참가 3번째", weights(2,1)[1], .15)
    b = Buffs()
    for amount in (.3,.4):
        b.put("공격력", amount, 2, cap=amount)
        b.put("피해", amount, 2)
        b.put("공격력", amount, 2, unique=True)
    b.put("공격력", .1, 5)
    near("공동 상한 + 갱신 + 일반", b["공격력"], 1.3)
    near("최대 피해", b.damage(1), .4)
    check_grants(before_k or data,near,failures)
    # Historical hand calculations were made before grant timing and
    # recipient effects. Preserve their inputs and test the new run above.
    historical = before_crests or data
    people = {c["name"]: c["estimate"] for c in historical["characters"]}
    review_tests(historical, people, near, failures)
    prior_people = {c["name"]: c["estimate"] for c in (before_weight or data)["characters"]}
    if before_weight is not None:
        for name, old in prior_people.items():
            for section, group in old["partyParts"].items():
                for key, gems in group.items():
                    for gem, prev in gems.items():
                        p = people[name]["partyParts"][section][key][gem]
                        label = f"R3e {name} {section} {key} {gem} "
                        for metric in ("D","E","H","direct","mana","openingManaG","survival","weaponG"):
                            near(label+metric,p[metric],prev[metric],0)
                        near(label+"수급",p["crest"],prev["crest"]*p["partyCrystalShare"],1e-10)
                        share = p["partyCrystalShare" if "awayRecipients" in prev else "crystalDamageShare"]
                        near(label+"출장",p["L"],prev["L"]*share,1e-10)
                        if "awayRecipients" in prev:
                            for full, missing, now in zip(prev["recipients"],prev["awayRecipients"],p["awayRecipients"]):
                                near(label+"수혜자",now["damage"]-full["damage"],
                                     (missing["damage"]-full["damage"])*now["crystalDamageShare"],1e-10)
    if before_cleanse is not None:
        for c in before_cleanse["characters"]:
            name = c["name"]
            for section, group in c["estimate"]["partyParts"].items():
                for key, gems in group.items():
                    for gem, prev in gems.items():
                        p = prior_people[name]["partyParts"][section][key][gem]
                        for metric in ("G","H","D","E","weaponG","L"):
                            near(f"R3d {name} {metric}",p[metric],prev[metric],0)
                        near("R3d 생존 "+name,p["survival"]-prev["survival"],p["cleanseEhp"],1e-9)
                        near("R3d 교환 "+name,p["support"]-prev["support"],p["cleanseEhp"]/4,1e-9)
    if before_crystal is not None:
        for c in before_crystal["characters"]:
            name, old = c["name"], c["estimate"]
            current = prior_people[name]
            for section, group in old["partyParts"].items():
                for key, gems in group.items():
                    for gem, prev in gems.items():
                        part = current["partyParts"][section][key][gem]
                        for path in ("skill", "normal"):
                            near(f"R3c {name} {section} {key} {gem} {path}", part["damagePaths"][path],
                                 prev["damagePaths"][path], 0)
                        if name == "엘렉트라" and key == "fcScore":
                            # Isolate the off half using the separate all-on run.
                            off_hit = 2*part["damagePaths"]["fc"] - prev["damagePaths"]["fc"]
                            near("R3c 크리스탈 없는 FC "+gem, off_hit,
                                 8688*1.296525*2.0825*1.03/sqrt(27), 1e-9)
                        for metric in ("L","crest","G","weaponG"):
                            near(f"R3c {name} {metric}", part[metric], prev[metric], 0)
                        if not part["fc"] or c["id"] in CRYSTAL["fcAfterCrystal"]:
                            near(f"R3c {name} 피해 유지", part["D"], prev["D"], 0)
    if before_r3 is not None:
        target = [people[n]["id"] for n in ("엘렉트라","【각성】 베리사")]
        best = next(((m,b) for m,b,leaders in r3_candidates(before_r3) if leaders==target), None)
        chosen = (AWAY_FACTOR, people["엘렉트라"]["partyParts"]["S"]["fcScore"]["허공"]["skillDamageBonus"])
        if best != chosen:
            failures.append(f"R3 최소 조합 {best} ≠ {chosen}")
    if hand_basis is not None:
        near("R3e 각성 베리사 지수 재현",people["【각성】 베리사"]["indexScores"]["S"]["fcScore"]["score"][0],76.07675)
        # Same R3e hand calculations, now using the current Luxnova stages.
        people = {c["name"]:c["estimate"] for c in hand_basis["characters"]}
    cases = [
        ("【각성】 베리사","P","fcScore",100,dict(skill=.7334, atk=6771, C=1.1206, coefficient=4.976, enhanced=3.467, D=12287)),
        ("【각성】 베리사","S","fcScore",98.315188604156,dict(D=13539)),
        ("엘렉트라","S","fcScore",100,dict(skill=1.25, atk=8688, p=.409, C=1.2454, coefficient=3.0625, D=9379.119648613805, weaponG=.1154)),
        ("엘렉트라","P","fcScore",77.89536330451392,dict(D=8634.19894114572)),
        ("베스페라","F","fcScore",100,dict(E=1326300, hp=8385, armor=3791, normals=19.33, dodge=.421, direct=.5229, support=.6405)),
        ("베스페라","F","frontWithout",100,dict(E=1106800, support=.451165, weaponG=0)),
        ("스칼렛","F","fcScore",43.51,dict(E=766100, armor=5133, G=.1978, support=.2074)),
        ("스칼렛","F","frontWithout",54.43,dict(E=755300, support=.1765)),
        ("밀티유","P","fcScore",100,dict(normals=15.91, power=4919, skill=1.075, H=287445.89826339297, weaponCharge=.075, weaponStacks=4.447209991665934, weaponG=.3420930762819949, support=.4048510705414768)),
        ("밀티유","S","fcScore",100,dict(support=.34436124743866153)),
        ("아야메","S","fcScore",100,dict(normals=6.95, weaponStacks=.25, G=.0672)),
        ("아야메","P","fcScore",-21.0,dict(awayCrystalG=.01760757329,awayG=-.01056196287)),
        ("샤논","P","fcScore",100,dict(skill=1.082, weaponStacks=.77, G=.0504)),
    ]
    results = []
    for name, section, context, expected, checks in cases:
        e = people[name]
        parts = e["partyParts"][section][context]
        p = parts[BASE["crystals"][section]] if section in BASE["crystals"] else average_parts(list(parts.values()))
        score = e["indexScores"][section][context]["score"][0]
        # Keep the one-member calculation and the final R3 score distinct.
        if "awayG" in checks:
            near(name+" 한 명분", 100*p["awayCrystalG"]/e["indexScores"][section][context]["reference"], 34.93907005390)
            near(name+" 원지수", score, -20.95832028645)
            near(name+" 표시 지수", round(score, 1), expected, 0)
        else:
            near(name+" 지수", score, expected)
        for key, value in checks.items():
            near(name+" "+key, p[key], value)
        results.append(f"| {name} {section} {context} | {expected} | {score:.5f} | " +
                       " · ".join(f"{k} {v:g} → {p[k]:.6g}" for k,v in checks.items()) + " |")
    h = people["밀티유"]["partyParts"]["P"]["fcScore"]["붕괴"]["healing"]
    for k, n in (("normalUnits",35.67), ("skillUnits",17.43), ("perTarget",8.894419983331868)):
        near(k, h[k], n)
    people = {c["name"]:c["estimate"] for c in data["characters"]}
    v = people["베스페라"]["partyParts"]["F"]["fcScore"]["붕괴"]
    near("75% → 100%", float(v["shock100"]["G"]>v["G"]), 1)
    same = [e["partyParts"]["F"]["fcScore"]["붕괴"]["weaponG"] for e in people.values()
            if e["weapon"]["name"]=="覇光の剣"]
    require(len(same)>1, "동일 무기 착용자 부족")
    for gain in same:
        near("같은 무기 G", gain, .15/1.3)
    # User check (12/16): Milltyu leads the passion healer line when she joins FC. The back slot is left to review.
    for key in ("fcScore",):
        healers = {n:e["indexScores"]["P"][key]["score"][0] for n,e in people.items() if e["role"]=="힐러"}
        if healers.pop("밀티유") <= max(healers.values()):
            failures.append(f"정열 힐러 {key} · {healers}")
    for e in people.values():
        for group in e["indexScores"].values():
            for detail in group.values():
                require(pair(detail["score"]) and all(pair(s) for s in detail["byCrystal"].values()), "지수 형식")
    report = ["# ④ R1 실행 대조", "", f"입력 {DC_ROOT}", "", "| 대상 | R3e 기준 | R3e 대조 | 중간값 (명세 → 코드) |",
              "|---|---:|---:|---|", *results, ""]
    report += ["## 검수 반영 · 심식의 마도서", "",
               "| 인물·자리 | 자체 스킬 | H | 1인당 회복 | 무기 중첩 | 무기 G | 차지 효율 증가 |",
               "|---|---:|---:|---:|---:|---:|---:|"]
    for name in ("밀티유","히나기","리코릿"):
        for section in ("P","S"):
            p = people[name]["partyParts"][section]["fcScore"][BASE["crystals"][section]]
            report.append(f"| {name} {section} | {p['skill']:.6f} | {p['H']:.2f} | {p['healing']['perTarget']:.6f} | "
                          f"{p['weaponStacks']:.6f} | {p['weaponG']:.6%} | {p['weaponCharge']:.6%} |")
    report.append("")
    prior = STAGE/"before/data.json"
    previous = json.loads(prior.read_bytes()) if prior.exists() else {}
    for key in ("estimateGuide", "estimateGuideBack"):
        before = metrics(previous[key]) if key in previous else "미확인"
        report.append(f"- {key} · {before} → {metrics(data[key])}")
    # Refresh only the machine-generated tail, preserving the coordinator's notes.
    marker = "<!-- R1-results -->"
    path = STAGE / "R1_REPORT_KO.md"
    ranks = ["## 실제 실행 순위", "", " · ".join((CREST_VERSION, "자체 검사 실패" if failures else "자체 검사 통과")), ""]
    for section, role, key in (("F","탱포터","fcScore"), ("F","탱포터","frontWithout"),
                               ("S","힐러","fcScore"), ("P","힐러","fcScore"),
                               ("S","힐러","backScore"), ("P","힐러","backScore"),
                               ("P","범위딜","fcScore"), ("P","범위딜","backScore"),
                               ("S","범위딜","fcScore"), ("S","범위딜","backScore"),
                               ("A","문장수급","fcScore"), ("A","문장수급","backScore"),
                               ("A","토템","fcScore"), ("A","토템","backScore"),
                               ("A","마나충전","fcScore"), ("A","마나충전","backScore"),
                               ("P","단일딜","fcScore"), ("P","단일딜","backScore"),
                               ("S","단일딜","fcScore"), ("S","단일딜","backScore")):
        records = [(name, e["indexScores"][section][key]["score"]) for name,e in people.items()
                   if e["calculationRole"] == role and section in e["indexScores"]
                   and (key != "frontWithout" or e["id"] != OFF["frontRequired"])]
        records.sort(key=lambda pair: pair[1], reverse=True)
        ranks.append(f"- {section} {role} {key} 전체 · " + " > ".join(f"{n} {v[0]:.2f}" for n,v in records))
        line = next(l for l in data["estimateGuide"]["lines"] if l["section"]==section and l["role"]==role)
        ranks.append("  - 가이드 수록자 · " + " > ".join(n for n,_ in records if people[n]["id"] in line["guide"]))
        if role == "단일딜":
            # Re-normalize the old D against the old anchor, including visitors.
            members = {people[n]["id"]:people[n] for n,_ in records}
            original = {}
            for i, member in members.items():
                gem = BASE["crystals"][section]
                p = original[i] = dict(member["partyParts"][section][key][gem])
                p.pop("singleTargetD", None)
                p["L"] = away_loss(data["rules"]["fc"]["crystals"][gem], role, member["crest"], p["fc"],
                                   share=p["withoutSplashCrystalShare"])
            old = line_indices(members, original, line["guide"], key)
            changes = []
            for name, score in records:
                previous_score = old[people[name]["id"]]["score"][0]
                if abs(score[0]-previous_score) > 3:
                    changes.append(f"{name} {previous_score:.2f} → {score[0]:.2f}")
            ranks.append("  - R2 대비 3점 초과 · " + (", ".join(changes) or "없음"))
    for context in ("fcScore","backScore"):
        ranks.append("")
        for name,section,gem in (("에어리엘","S","허공"),("디아나","S","허공"),("파리스","P","붕괴"),
                                 ("에밀리","A","허공"),("피코","A","허공")):
            p = people[name]["partyParts"][section][context][gem]
            ranks.append(f"- {name} {context} · 부활 EHP {p['reviveEhp']:.3%}, 충격 보유 {p['beforeFC'].get('충격',0):.3f}, "
                         f"소비 {p['consumed'].get('충격',0):.3f}회, 문장 G {p['crest']:.4%}, 방깎 {p['defenseDown']}")
        for name in ("에밀리", "피코"):
            pieces = list(people[name]["partyParts"]["A"][context].values())
            avg = average_parts(pieces)
            cross = sum(p["direct"]*p["crest"] for p in pieces)/len(pieces)
            ranks.append(f"- {name} A {context} 원점수 {avg['G']:.6f} · 직접 {avg['direct']:.6f}, "
                         f"크리스탈 {avg['crest']:.6f}, 직접×크리스탈 {cross:.6f}, 수혜자 {avg['crestRecipientG']:.6f}, 반복 마나 {avg['mana']:.6f}, "
                         f"개막 마나 G {avg['openingManaWindowG']:.6f}(1회분 {avg['openingManaG']:.6f}), "
                         f"무기 단독 {avg['weaponG']:.6f}, 생존 {avg['survival']:.6f}, H {avg['H']:.2f}")
    if before_cumulative is not None:
        ranks.extend(score_comparison(before_cumulative, before_opening or data))
    if before_opening is not None:
        ranks.extend(score_comparison(before_opening, before_r3 or data, opening=True))
    if before_away is not None:
        ranks.extend(score_comparison(before_away, before_crystal or data, away=True))
    if before_r3 is not None:
        ranks.extend(["", "### R3 두 변경 합산", *guide_order_changes(before_r3, before_crystal or data)])
    if before_crystal is not None:
        ranks.extend(score_comparison(before_crystal, before_cleanse or data, crystal=True))
    if before_cleanse is not None:
        ranks.extend(score_comparison(before_cleanse, before_weight or data, cleanse=True))
    if before_weight is not None:
        ranks.extend(score_comparison(before_weight, historical, weighted=True))
    if before_h and bare:
        ranks.extend(grant_report(before_crests,before_h,bare_f))
        with r3l_rules():
            ranks.extend(rear_report(before_h,replay_h or before_i,bare_h,near,failures))
        if replay_h is not None:
            current_h = {c["name"]:c["estimate"] for c in before_i["characters"]}
            electra = current_h["엘렉트라"]
            near("R3l 명함 R3h S 피해",electra["partyParts"]["S"]["fcScore"]["허공"]["D"],9788.887011902756,1e-6)
            near("R3l 명함 R3h P 참가",electra["indexScores"]["P"]["fcScore"]["score"][0],81.20312664639773,1e-5)
            near("R3l 명함 R3h S 기준",current_h["【각성】 베리사"]["indexScores"]["S"]["fcScore"]["score"][0],93.14841577271024,1e-5)
        ranks.extend(ordinary_report(before_i,raised,stacked,before_j,legacy_bare,near,failures))
        ranks.extend(skill_report(before_j,before_k,legacy_bare,near,failures))
        ranks.extend(mana_report(before_k,data,bare,near,failures,before_m,before_n,before_o))
        if before_p3 is not None:
            ranks.extend(p3_report(before_p3,data,near,failures))
        ranks[2] = " · ".join((CREST_VERSION, "자체 검사 실패" if failures else "자체 검사 통과"))
        if not failures:
            update_review(before_k,before_m or data,marker="manaChanges",version="R3k")
    if path.exists():
        head = path.read_text(encoding="utf-8").partition(marker)[0].rstrip()
        path.write_text("\n".join([head,"",marker,*ranks,""]),encoding="utf-8")
    report += ["", *ranks, "", "## 검사 결과", "", *(failures or ["통과"])]
    print("\n".join(report), flush=True)
    (STAGE/"RUN_KO.md").write_text("\n".join(report)+"\n", encoding="utf-8")
    require(not failures, "\n".join(failures))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.modules["estimate"] = sys.modules[__name__]
    from build_site_data import prepare, datetime, KST
    backup_baseline()
    from unittest.mock import patch
    today = datetime.now(KST).date().isoformat()
    module = sys.modules[__name__]
    # Preserve each historical comparison under that round's assumptions.
    with patch.dict(MODEL,conditionalUptime={}):
        before_p3 = prepare(today)
        with patch.dict(OFF,rearRatio=[7,6]):
            before_o = prepare(today)  # R3n at standard SSR stage 1
            with patch.dict(REF["stages"], {"통상":2}):
                before_n = prepare(today)  # R3m3 with its full targeting and Rank rules
    # P1 used all eligible attacks but treated the Korean grant trigger as unknown (0).
    # Hold that independent input fixed when testing the 100% damage endpoint.
    full = {i:dict(rule,uptime=1) for i,rule in MODEL["conditionalUptime"].items()}
    with patch.dict(MODEL,conditionalUptime=full), patch.object(Window,"conditional_grant",lambda self,t: False):
        replay = prepare(today)
        for c,d in zip(before_p3["characters"],replay["characters"],strict=True):
            for field in ("partyParts","indexScores","budgetScores","score","backScore"):
                require(c["id"]==d["id"] and c["estimate"][field]==d["estimate"][field],
                        f'P3 발동률 100% P1 재현 · {c["name"]} {field}')
        del replay
    with r3l_rules():
        before_m = prepare(today)
    with r3l_rules(), patch.object(module,"MANA_MODEL",False):
        before_k = prepare(today)
        legacy_bare = without_uniques(prepare,today)
        previous_bonus = {i:dict(v,damage=.075) for i,v in CHARACTER_BONUS.items()}
        with patch.object(Window,"split_skill_buffs",False):
            before_j = prepare(today)
        with patch.object(module,"CHARACTER_BONUS",previous_bonus), patch.object(Window,"ordinary",False), \
                patch.object(Window,"split_skill_buffs",False):
            with patch.object(Window,"timed_grant_stacks",False), patch.object(Window,"stable_reference",False):
                raised = prepare(today)
                with patch.dict(REF["stages"],{"R·SR":2}):
                    before_i = prepare(today)
                    with patch.dict(REF["stages"],{"룩스노바":1}):
                        replay_h = prepare(today)
                        bare_h = without_uniques(prepare,today)
            stacked = prepare(today)
        # R3 through R3h replay the decisions made at Luxnova stage 1.
        current_lux = REF["stages"]["룩스노바"]
        with patch.dict(REF["stages"],{"R·SR":2,"룩스노바":1}), patch.object(Window,"ordinary",False), \
                patch.object(Window,"split_skill_buffs",False), \
                patch.object(Window,"timed_grant_stacks",False), patch.object(Window,"stable_reference",False):
            earlier_bonus = {i:dict(v,damage=.03) for i,v in CHARACTER_BONUS.items()}
            with patch.object(module, "CHARACTER_BONUS", earlier_bonus), patch.dict(MODEL["singleTarget"], overrides={}):
                before_h = prepare(today)
                bare_f = without_uniques(prepare,today)
                with patch.object(Window, "timed_crests", False):
                    before_crests = prepare(today)
                    with patch.dict(REF["stages"],{"룩스노바":current_lux}):
                        hand_basis = prepare(today)
            with patch.object(module, "CHARACTER_BONUS", earlier_bonus), patch.dict(MODEL["singleTarget"], overrides={}), \
                    patch.object(Window, "timed_crests", False):
                with patch.object(Window, "weight_crystal_loss", False):
                    with patch.dict(CLEANSE, eventsPerAlly=0), patch.dict(OFF, tieOnly=["해제", *OFF["tieOnly"]]):
                        with patch.dict(CRYSTAL, fcShare=1):
                            with patch.object(module, "AWAY_FACTOR", 1):
                                with patch.object(module, "CHARACTER_BONUS", {}):
                                    with patch.object(module, "OPENING_SHARE", 0):
                                        with patch.object(Window, "average_cumulative", False):
                                            before_cumulative = prepare(today)
                                        before_opening = prepare(today)
                                    before_r3 = prepare(today)
                                before_away = prepare(today)
                            before_crystal = prepare(today)
                        before_cleanse = prepare(today)
                    before_weight = prepare(today)
    self_test(prepare(today), before_cumulative, before_opening, before_r3, before_away,
              before_crystal, before_cleanse, before_weight, before_crests, without_uniques(prepare,today),
              before_h, bare_f, before_i, bare_h, raised, stacked, before_j, before_k, legacy_bare,
              replay_h=replay_h, hand_basis=hand_basis, before_m=before_m, before_n=before_n,
              before_o=before_o, before_p3=before_p3)
