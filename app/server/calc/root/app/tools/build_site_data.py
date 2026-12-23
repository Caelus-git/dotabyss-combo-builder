"""준비된 원본과 확정 기준을 합쳐 file://용 조합 빌더 데이터를 만든다."""
import csv
import json
import re
import shutil
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory

sys.dont_write_bytecode = True

import estimate as scoring

ROOT = scoring.PROJECT / "app"
CONFIG = ROOT / "tools/config"
PREP = ROOT / "data_prep/out"
SITE = ROOT / "site"
RESEARCH = ROOT.parent / "research"
PREFIX = "window.COMBO_DATA = "
POSITIONS = {"front": "프론트", "back": "백", "assist": "어시스트"}
KST = timezone(timedelta(hours=9))


def require(condition, message):
    # Keep validation enabled even with -O.
    if not condition:
        raise AssertionError(message)


def unique(pairs):
    result = {}
    for key, value in pairs:
        require(key not in result, f"JSON 중복 키 {key}")
        result[key] = value
    return result


def parse(text):
    return json.loads(text, object_pairs_hook=unique,
                      parse_constant=lambda x: require(False, f"잘못된 숫자 {x}"))


def load(path):
    return parse(path.read_text(encoding="utf-8-sig"))


def index_csv(relative, count):
    result = {}
    with (RESEARCH / relative).open(encoding="utf-8-sig", newline="") as stream:
        for row in csv.DictReader(stream):
            i = int(row["id"])
            require(i not in result and None not in row and None not in row.values(),
                    f"{relative} 중복 ID 또는 열 오류 {i}")
            result[i] = row
    require(len(result) == count, f"{relative} 행 수 {len(result)}")
    return result


def guide_index(guide):
    tags = defaultdict(list)
    for section, groups in guide["sections"].items():
        for role, ids in groups.items():
            for rank, i in enumerate(ids, 1):
                tags[i].append(dict(section=section, role=role, rank=rank,
                                    source="guide", confidence="G"))
    require(len(tags) == 49 and set(map(str, tags)) == set(guide["notes"]), "가이드 명단 오류")
    return tags


def sheet_catalog(sheet, config, rifle_order):
    """Read only the structured family/ID column, never interpret sheet prose at runtime."""
    catalog = config["catalog"]
    for i, row in sheet.items():
        key = str(i)
        picks = config["characters"][key]
        weapons, armor = row["매칭한 장비 id"].split(" | ")
        options = row["그 무기의 회심 시 공격력 UP 가능 여부"].split(" / ")
        for slot, prefix, group in (("weapon", "무기 ", weapons), ("armor", "방어구 ", armor)):
            require(group.startswith(prefix), f"{i} 시트 {slot} 구분 오류")
            families = []
            for n, item in enumerate(group[len(prefix):].split(" / ")):
                match = re.fullmatch(r"(.+)\(계열 (\d+)\)=\[([\d, ]+)\]", item)
                require(match, f"{i} 장비 계열 형식 {item}")
                name, family, raw_ids = match.groups()
                ids = sorted(int(x) for x in raw_ids.split(","))
                families.append(int(family))
                if family not in catalog:  # Unused third choices, events and assist armor.
                    continue
                entry = catalog[family]
                require(entry["name"] == name and entry.setdefault("ids", ids) == ids
                        and entry["typeId"] == picks[slot + "TypeId"], f"{i} {name} 계열·장착 유형 오류")
                if slot == "weapon":
                    possible = len(entry["crit3Ids"])
                    status = "불가" if not possible else (
                        ("일부 " if possible < len(ids) else "") + f"가능({possible}/{len(ids)} ID")
                    require(options[n].startswith(name + " " + status), f"{i} {name} 3옵 대조 실패")
            expected = families[:2]
            if slot == "armor" and row["포지션"] == "어시스트":
                expected = []
            if slot == "weapon" and i in (1300050, 1300065):
                expected = [406, 403] if i == 1300050 else [809]
            if slot == "weapon" and key in rifle_order:
                # EX1. 원본 시트 순서와 사용자 판정은 따로 대조한다.
                require(expected == ([505] if i == 1300008 else [505, 501]),
                        f"{i} 라이플 원본 재검토")
                expected = rifle_order[key]
            actual = [picks[slot][k] for k in ("first", "second")]
            require(actual == (expected + [None, None])[:2], f"{i} {slot} 시트 순서·예외 재검토")
    for key, item in catalog.items():
        require(item.get("ids") and set(item["crit3Ids"]) <= set(item["ids"]),
                f"장비 ID 또는 3옵 후보 오류 {key}")
    return catalog


def make_equipment(i, role, picks, catalog, rules):
    def item(family):
        if family is None:
            return None
        entry = catalog[str(family)]
        return dict(family=family, name=entry["name"], ids=entry["ids"])

    def choices(slot):
        return {key: item(picks[slot][key]) for key in ("first", "second")}

    weapon = choices("weapon")
    first = picks["weapon"]["first"]
    dealer = (bool(set(role["roles"]) & set(rules["dealerRoles"]))
              and i not in rules["supportForGear"] and picks["armorTypeId"] != 2030)
    if dealer and catalog[str(first)]["crit3Ids"]:
        weapon["note3opt"] = rules["note3opt"]
    if "byBreakthrough" in picks["weapon"]:
        weapon["byBreakthrough"] = []
        for row in picks["weapon"]["byBreakthrough"]:
            line = dict(label=row["label"], first=item(row["family"]), note=row.get("note", ""))
            if dealer and catalog[str(row["family"])]["crit3Ids"]:
                line["note3opt"] = rules["note3opt"]
            weapon["byBreakthrough"].append(line)
    return dict(weapon=weapon, armor=choices("armor"), dealer=dealer,
                blankSecond=first == rules["healerBook"] and weapon["second"] is None)


def prepare(created_at, role_config=None, *, owned_uniques=None, capture=None, include_variants=False):
    prep = load(PREP / "characters.json")
    effects = load(PREP / "crest_effects.json")
    names, guide, order, roles, gear, rules = (
        load(CONFIG / (key + ".json")) for key in
        ("names", "tags.guide", "order", "roles", "equipment", "rules"))
    if role_config is not None:
        roles = role_config
    masters, weapon_options = scoring.join_masters(ROOT, prep, load(PREP / "manifest.json"), gear, parse)
    # Keep guide ranks separate from unlisted role decisions.
    if role_config is None:
        for edit in load(CONFIG / "tags.user.json"):
            key = str(edit["id"])
            require(key not in roles and edit["listed"] is False and edit["was"] is None,
                    f"{key} 역할 보정 중복 또는 가이드 변경")
            roles[key] = dict(name=edit["name"], roles=[edit["role"]], source="user", ref=edit["ref"],
                              **{k:edit[k] for k in ("note", "recommend") if k in edit})
    sheet = index_csv("equipment/sheet_recommendations.csv", 91)
    ssr = index_csv("ssr_pool/SSR_STANDARD_LIMITED_20261214.csv", 58)
    rows = prep["characters"]
    ids = [c["id"] for c in rows]
    require(len(ids) == len(set(ids)) == 91 and sorted(ids) == order["ids"]
            and order["history"] == [dict(version=1, count=91, deleted=[])], "명단·공유 순번 오류")
    require(set(sheet) == set(ids) and set(ssr) == {c["id"] for c in rows if c["rarity"] == "SSR"},
            "시트·SSR 명단 오류")
    for config in (names, gear["characters"]):
        require(set(config) == set(map(str, ids)), "설정 ID 불일치")
    require(set(roles) <= set(map(str, ids)), "역할 설정 ID 불일치")
    tags = guide_index(guide)
    catalog = sheet_catalog(sheet, gear, rules["review7"]["rifleOrder"])
    require(guide["version"] == prep["guideVer"], "가이드 버전 오류")
    estimates = {}
    expected_sources = Counter()
    additional_excluded = {int(key) for key, manual in roles.items()
                           if isinstance(manual, dict) and manual.get("recommend") is False}
    for c in rows:
        i = c["id"]
        key = str(i)
        name, picks = c["name_ko"], gear["characters"][key]
        manual = roles.get(key)
        if key in roles:
            require(isinstance(manual, dict) and manual.get("name") == name
                    and isinstance(manual.get("roles"), list) and manual["roles"]
                    and all(isinstance(v, str) and v.strip() for v in manual["roles"])
                    and manual.get("source") in {"guide", "user", "web"}
                    and isinstance(manual.get("ref"), str) and manual["ref"].strip()
                    and type(manual.get("recommend", True)) is bool
                    and all(isinstance(manual[v], str) for v in ("note", "line1") if v in manual), f"{i} 역할 설정 오류")
        sheet_name = "각성 베리사" if i == 1300056 else name
        require(name == c["name"] == names[key]["name"]
                and names[key].get("alias", []) == c["alias"]
                and sheet[i]["name_ko"] == sheet_name and sheet[i]["포지션"] == c["pos"],
                f"{i} 이름·별칭·위치 오류")
        if i in ssr:
            require((ssr[i]["name_ko"], ssr[i]["name_ja"]) == (name, c["name_ja"]), f"{i} SSR 이름 오류")
        require(c["guide"] == (i in tags) and c["tags"] == tags.get(i, [])
                and c["guideVer"] == guide["version"], f"{i} 가이드 태그 오류")
        if c["guide"]:
            require(guide["notes"][key][0] == name and (manual is None or
                    (manual["source"] == "guide" and manual["roles"] == list(dict.fromkeys(t["role"] for t in tags[i])))),
                    f"{i} 가이드 역할 오류")
        elif manual is not None:
            require(manual["source"] != "guide", f"{i} 가이드 출처 오류")
        extracted = scoring.extract(masters[i], c["pos"], rules)
        role = scoring.resolve_role(c, manual, tags.get(i, []), extracted, rules)
        options = weapon_options.get(picks["weaponTypeId"], [])
        estimates[i] = scoring.estimate(c["pos"], role["roles"][0], extracted, options, rules,
                                        secondary=role["roles"][1:], owned_uniques=owned_uniques)
        expected_sources[manual["source"] if manual is not None else "guide" if i in tags else "inferred"] += 1
        if role["source"] == "inferred" and role["roles"] == ["미확인"]:
            additional_excluded.add(i)
        notes = [role["note"]] if "note" in role else []
        c.update(roles=role["roles"], roleSource=role["source"], roleRef=role["ref"],
                 recommend=role.get("recommend", True) and i not in rules["formation"]["excluded"],
                 ssrPool=ssr[i]["분류"] if i in ssr else None,
                 weapon_type_id=picks["weaponTypeId"], armor_type_id=picks["armorTypeId"],
                 equipment=make_equipment(i, role, picks, catalog, rules["equipment"]),
                 line1=role.get("line1") or (guide["notes"][key][1] if c["guide"] else " · ".join(role["roles"])),
                 notes=notes, estimate=estimates[i])
    if capture is not None:
        capture.update(sections=guide["sections"], windows={i:e["_windows"] for i,e in estimates.items()})
    scoring.prepare_indices(guide["sections"], estimates, rules)
    comparison = scoring.compare_guide(guide["sections"], estimates)
    natural_back = scoring.compare_guide(guide["sections"], estimates, natural_back=True)
    data = dict(schema=3, app=1, version=scoring.CREST_VERSION,
                meta=dict(createdAt=created_at, criteriaDate=rules["criteriaDate"]),
                sourceTime=prep["sourceTime"], guideVer=guide["version"], roster=order["history"][-1]["version"],
                order=order, rules=rules, equipmentCatalog=catalog, characters=rows, crest_effects=effects,
                estimateGuide=comparison, estimateGuideBack=natural_back)
    validate(data, expected_sources, additional_excluded)
    if include_variants:
        owned = set(scoring.TRACKED_UNIQUES.values())
        require(owned_uniques is None or owned == set(owned_uniques), "단일 미보유 비교는 전부 보유 기준")
        for key,name in scoring.TRACKED_UNIQUES.items():
            variant = prepare(created_at, role_config, owned_uniques=owned-{name})
            add_unique_scores(data, variant, key)
            del variant
    return data


def add_unique_scores(data, variant, key):
    # Sparse absolute pairs keep a single omission exact, even at a tie.
    for c,alt in zip(data["characters"],variant["characters"],strict=True):
        require(c["id"] == alt["id"], "무기 비교 명단 불일치")
        e,other = c["estimate"],alt["estimate"]
        for budget,groups in {"0":other["indexScores"],**other["budgetScores"]}.items():
            base = e["indexScores"] if budget=="0" else e["budgetScores"][budget]
            for section,contexts in groups.items():
                for context,row in contexts.items():
                    old = base[section][context]
                    pairs = {gem:pair for gem,pair in row["byCrystal"].items() if pair!=old["byCrystal"][gem]}
                    if row["score"] != old["score"]:
                        pairs[""] = row["score"]
                    if pairs:
                        e.setdefault("uniqueScores",{}).setdefault(key,{}).setdefault(
                            budget,{}).setdefault(section,{})[context] = pairs


def validate(data, expected_sources, additional_excluded):
    rows, effects = data["characters"], data["crest_effects"]
    chars = {c["id"]: c for c in rows}
    rules, catalog = data["rules"], data["equipmentCatalog"]
    assert len(rows) == len(chars) == 91, "캐릭터 ID 중복 또는 누락"
    require(Counter(c["position"] for c in rows) == {"front": 33, "back": 45, "assist": 13}, "위치 인원 오류")
    require(Counter(c["roleSource"] for c in rows) == expected_sources, "역할 출처 오류")
    require(Counter(c["ssrPool"] for c in rows) == {"통상": 36, "한정": 22, None: 33}, "SSR 분류 오류")
    excluded = set(rules["formation"]["excluded"])
    require(excluded == {1300033, 1300055} and {i for i, c in chars.items() if not c["recommend"]}
            == excluded | additional_excluded, "추천 제외 명단 오류")
    require(data["meta"]["criteriaDate"] == rules["criteriaDate"] == "2026-12-14", "기준일 오류")
    require(set(rules["families"]) == {"S", "P", "M"} and rules["version"] == 6, "계열·판 오류")
    flare = rules["impact"]["sources"]["flare"]
    companions = [1200006, 1300042, 1300012, 1300025, 1300043, 1300053, 1300057, 1300064]
    require(flare["required"] == [1300065, 1300060] and flare["companionFrontIds"] == companions
            and all(chars[i]["position"] == "front" for i in companions + [1300060])
            and flare["sameFrontFC"] and flare["crystal"] == "열풍", "Q31 동반 조건 오류")
    for key, family, ids, field, kind, count in (
            ("bow", 406, [14060340, 14060440, 14060540, 14060541], "weapon_type_id", 1040, 11),
            ("dress", 4005, [24020340, 24020440, 24020540], "armor_type_id", 2030, 13)):
        spec = rules["equipment"][key]
        item = catalog[str(family)]
        require(spec["family"] == family and spec["ids"] == ids == item["ids"]
                and item["typeId"] == kind == spec["typeId"]
                and sum(c[field] == kind for c in rows) == count, f"수급 장비 오류 {key}")
    require(len(effects) == 363 and [e["row"] for e in effects] == list(range(2, 365))
            and Counter(e["종류"] for e in effects) == {"공급": 235, "소비": 46, "조건": 82}, "문장 행 오류")
    refs = defaultdict(list)
    for e in effects:
        refs[e["id"]].append(e["row"])
    require(set(refs) == set(chars), "문장 대상 ID 오류")
    for i, c in chars.items():
        require(type(i) is int and type(c["recommend"]) is bool and c["pos"] == POSITIONS[c["position"]]
                and c["element"] == c["element_type"] in range(1, 7)
                and c["crest_type"] == ("정열" if c["element"] in (2, 3, 4) else "충격")
                and c["crest"]["effect_rows"] == refs[i], f"{i} 위치·문장 오류")
        require(isinstance(c["roles"], list) and c["roles"] and c["roleRef"]
                and all(isinstance(role, str) and role.strip() for role in c["roles"]), f"{i} 역할 누락")
        score = c["estimate"]["score"]
        require(score is None or (isinstance(score, list) and scoring.pair(score) is not None), f"{i} 추정 점수 형식 오류")
        back_score = c["estimate"]["backScore"]
        require(c["estimate"]["fcScore"] == score and (back_score is None or scoring.pair(back_score) is not None),
                f"{i} 슬롯별 추정 점수 형식 오류")
        require(c["icon"] == f"icons/{i}.webp" and (PREP / c["icon"]).is_file(), f"{i} 아이콘 오류")
        eq = c["equipment"]
        require(eq["weapon"]["first"] and (eq["armor"]["first"] is None) == (c["position"] == "assist")
                and (c["position"] != "assist" or eq["armor"]["second"] is None), f"{i} 추천 장비 누락·공란 오류")
        for slot in ("weapon", "armor"):
            for rank in ("first", "second"):
                item = eq[slot][rank]
                if item is not None:
                    ref = catalog[str(item["family"])]
                    require(ref["typeId"] == c[slot + "_type_id"] and item["name"] == ref["name"]
                            and item["ids"] == ref["ids"], f"{i} {slot} {rank} 장착 오류")


def summary(data):
    return (f"캐릭터 {len(data['characters'])}명(가이드 49·미수록 42) · 문장 효과 {len(data['crest_effects'])}행"
            f" · 장비 91명 · WebP 91장 · 기준 {data['meta']['criteriaDate']} · 생성 {data['meta']['createdAt']}")


def publish(stage, backup, paths):
    # Publish the managed site files and the comparison report as one staged set.
    installed = []
    try:
        for rel in paths:
            dest = ROOT.parent / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            old = None
            if dest.exists():
                if dest.read_bytes() == (stage / rel).read_bytes():
                    continue
                old = backup / rel
                old.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(dest, old)
            (stage / rel).replace(dest)
            installed.append((dest, old))
    except BaseException:
        for dest, old in reversed(installed):
            if old is None:
                dest.unlink()
            else:
                old.replace(dest)
        raise


def build():
    scoring.backup_baseline()
    today = datetime.now(KST).date().isoformat()
    data = prepare(today, include_variants=True)
    assert data["meta"]["createdAt"] == today, "생성일 오류"
    paths = [c["icon"] for c in data["characters"]]
    require(not ({p.name for p in (SITE / "icons").glob("*.webp")} - {Path(p).name for p in paths}),
            "기존 아이콘 폴더에 명단 밖 WebP가 있어요. 별도로 확인해 주세요.")
    with TemporaryDirectory(dir=ROOT, prefix=".stage1-") as tmp:
        stage = Path(tmp) / "publish"
        site = stage / "app/site"
        (site / "icons").mkdir(parents=True)
        (site / "data").mkdir()
        for rel in paths:
            raw = (PREP / rel).read_bytes()
            require(raw[:4] == b"RIFF" and raw[8:12] == b"WEBP" and len(raw) == int.from_bytes(raw[4:8], "little") + 8,
                    f"WebP 파일 오류 {rel}")
            (site / rel).write_bytes(raw)
        body = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        (site / "data/data.json").write_bytes((body + "\n").encode("utf-8"))
        (site / "data/data.js").write_bytes((PREFIX + body + ";\n").encode("utf-8"))
        report = "research/estimate_score/GUIDE_CHECK_KO.md"
        (stage / report).parent.mkdir(parents=True)
        (stage / report).write_bytes(scoring.report_guide(data["estimateGuide"], data["characters"],
                                                        data["estimateGuideBack"]).encode("utf-8"))
        publish(stage, Path(tmp) / "previous", [f"app/site/{p}" for p in paths + ["data/data.json", "data/data.js"]] + [report])
    print("생성 완료 · " + summary(data))


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    build()
