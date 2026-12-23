"""Checks the Japanese texts against the current Korean ones. Exit code 0: everything passed.
python -X utf8 lang_ja/check.py"""
import json
from pathlib import Path
import re
import sys

HERE = Path(__file__).resolve().parent
NEXT = HERE.parent
HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\uac00-\ud7a3]")
SLOT = re.compile(r"\{\w+\}")
LABEL = 14               # Korean texts up to this width without a full stop are buttons, tabs and labels
# Longer than the rule allows, looked at on the pictures of the screen: there is room.
LONG_OK = {
    "scan.cancel": "창의 단추. 폭이 글자에 맞춰진다",
    "mode.manual": "사용자가 고른 말(12/24). 단추 폭이 글자에 맞춰진다",
}
# Korean texts that were announced but may not be in web/strings.json yet: ko_base.json has the new one, this is the old one.
ANNOUNCED = {"scan.cards": "누구인지 확인하지 못한 카드예요. 같은 캐릭터를 골라 주세요."}
errors, notes = [], []


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def flat(data, path=()):
    if isinstance(data, dict):
        for k, v in data.items():
            yield from flat(v, (*path, k))
    elif isinstance(data, list):
        for k, v in enumerate(data):
            yield from flat(v, (*path, str(k)))
    else:
        yield path, data


def width(text):
    """In full characters: a Latin letter or digit counts half, a placeholder one and a half."""
    text = SLOT.sub("xxx", text)
    return sum(.5 if ord(c) < 0x2000 else 1 for c in text)


def words(name, text):
    if not isinstance(text, str) or not text.strip():
        errors.append(f"{name}: 비어 있음")
    elif HANGUL.search(text):
        errors.append(f"{name}: 한글이 남아 있음: {text}")


def compare(what, ko, ja):
    ko, ja = dict(flat(ko)), dict(flat(ja))
    for p in ko.keys()-ja.keys():
        errors.append(f"{what}: 빠진 키 {'.'.join(p)} = {ko[p]}")
    for p in ja.keys()-ko.keys():
        errors.append(f"{what}: 한국어에 없는 키 {'.'.join(p)}")
    if [p for p in ja if p in ko] != [p for p in ko if p in ja]:
        notes.append(f"{what}: 키 순서가 다름(동작에는 상관없음)")
    for p in ko.keys()&ja.keys():
        name, a, b = ".".join(p), ko[p], ja[p]
        words(name, b)
        if sorted(SLOT.findall(a)) != sorted(SLOT.findall(b)):
            errors.append(f"{name}: 자리 표시가 다름 {SLOT.findall(a)} / {SLOT.findall(b)}")
        if b != b.strip() or "  " in b:
            errors.append(f"{name}: 빈칸 확인")
        wa, wb = width(a), width(b)
        label = wa <= LABEL and "." not in a and "?" not in a
        if label and wb > wa*1.4+2:
            (notes if name in LONG_OK else errors).append(f"{name}: 이름표가 김 {wa:g} → {wb:g}: {a} / {b}"+(f" ({LONG_OK[name]})" if name in LONG_OK else ""))
        elif not label and wb > wa*1.45+4:
            errors.append(f"{name}: 문장이 김 {wa:g} → {wb:g}: {b}")
    return len(ko)


def quotes(text):
    return re.sub("[「」『』'‘’\"“”]", "'", text)


ko = load(NEXT/"web/strings.json")
base = dict(flat(load(HERE/"ko_base.json")))
for name, old in ANNOUNCED.items():
    group, key = name.split(".", 1)
    if ko[group][key] == old:
        ko[group][key] = base[group, key]
        notes.append(f"{name}: 새 한국어 문구가 아직 web/strings.json에 없음(일본어는 새 문구 기준)")
count = compare("strings", ko, load(HERE/"strings.ja.json"))
now = dict(flat(ko))
for p in now:
    if quotes(base.get(p) or "") != quotes(now[p]):
        errors.append(f"번역한 뒤에 한국어가 바뀜 {'.'.join(p)}: {base.get(p)} → {now[p]}")

people = {str(c["id"]) for c in load(NEXT/"web/data/characters.json")["characters"]}
names = load(HERE/"characters.ja.json")
if people != names.keys():
    errors.append(f"캐릭터 번호가 다름: {sorted(people^names.keys())}")
for i, n in names.items():
    words(f"캐릭터 {i}", n)
    if re.search(r"】\s|\s【", n):
        errors.append(f"캐릭터 {i}: 】 뒤 빈칸")
if len(set(names.values())) != len(names):
    errors.append("캐릭터 이름이 겹침")

gear = load(NEXT/"web/data/equipment.json")
items = load(HERE/"equipment.ja.json")
want = gear["names"].keys()|{t["code"] for t in gear["tracked"]}
if want != items.keys():
    errors.append(f"장비 번호가 다름: {sorted(want^items.keys())[:20]}")
for i, n in items.items():
    words(f"장비 {i}", n)
for a in ({(n, items.get(i)) for i, n in gear["names"].items()},):
    if len(a) != len({x for x, _ in a}) or len(a) != len({y for _, y in a}):
        errors.append("장비 이름이 한국어와 하나씩 짝이 맞지 않음")

releases = NEXT/"web/data/releases.json"
if releases.exists():
    a, b = load(releases), load(HERE/"releases.ja.json")
    if [p for p, _ in flat(a)] != [p for p, _ in flat(b)] or a["newest"] != b["newest"]:
        errors.append("releases: 모양이나 newest가 다름")
    for key in ("missing", "versions"):
        if len(a[key]) != len(b[key]):
            errors.append(f"releases.{key}: 개수가 다름")
    for x, y in zip(a["missing"], b["missing"]):
        if x["date"] != y["date"]:
            errors.append(f"releases.missing: 날짜가 다름 {x} / {y}")
        words("releases.missing", y["name"])
    for x, y in zip(a["versions"], b["versions"]):
        if x["version"] != y["version"] or len(x["items"]) != len(y["items"]):
            errors.append(f"releases {x['version']}: 버전이나 항목 수가 다름")
        for text in (y["label"], *y["items"]):
            words(f"releases {y['version']}", text)
    if a != load(HERE/"ko_releases_base.json"):
        errors.append("번역한 뒤에 web/data/releases.json이 바뀜")

strings = {".".join(p): v for p, v in flat(load(HERE/"strings.ja.json"))}
# A button named in a sentence must have the name that is on the button.
for name, button in (("scan.cards", "scan.nobody"), ("scan.keptCards", "scan.toCheck"), ("scanReason.noBar", "scan.finish"), ("scanReason.blank", "pictures.open"),
                     ("scanReason.failed", "pictures.open"), ("board.pausedHelp", "work.resume"), ("stage.empty", "stage.own")):
    if f"「{strings[button]}」" not in strings[name]:
        errors.append(f"{name}: 단추 이름이 {button}(「{strings[button]}」)과 다름")
for t in load(HERE/"server.ja.json")["texts"]:
    name = f"{t['file']} {t['name']}"
    words(name, t["ja"])
    if t["same_as"] and strings.get(t["same_as"]) != t["ja"]:
        errors.append(f"{name}: strings.ja.json의 {t['same_as']}와 다름")
    source = (NEXT/t["file"]).read_text(encoding="utf-8")
    find = t["same_as"].split(".")[1] if t["file"] == "server/main.py" else t["ko"].split("/")[0]
    if find not in source:
        errors.append(f"{name}: 원문을 파일에서 찾지 못함")

print(f"문구 {count}개, 캐릭터 {len(names)}명, 장비 {len(items)}개")
for n in notes:
    print("참고", n)
for e in errors:
    print("오류", e)
print("실패" if errors else "통과")
sys.exit(bool(errors))
