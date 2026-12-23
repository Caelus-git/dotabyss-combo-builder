"""python app/tools/party_eval.py [input.json | --scenarios | --mana-report] [--self-test].

The model clock is process-global. Run simultaneous requests in separate processes.
"""
import argparse
from datetime import datetime
from hashlib import sha256
import json
from math import isclose
from pathlib import Path
import sys
from unittest.mock import patch

import estimate as m
from build_site_data import KST, ROOT, prepare, require

RESEARCH = ROOT.parent / "research/party_eval"
WORK = ROOT / "work/party_eval"
NAMES = m.TRACKED_UNIQUES
ALL = frozenset(NAMES.values())
LABELS = dict(blackBow="칠흑의 활", blackRifle="칠흑의 라이플", deepRifle="심식의 라이플")
LABELS_LOCAL = {v:LABELS[k] for k,v in NAMES.items()}
TITLES = dict(guideP="정열 기준", guideS="충격 기준", mixedGuide="혼합 가이드 편성",
              passion="정열 표본 42", shock="충격 표본 0", mixed="혼합 표본 20261214")
FACTOR = m.FIGHT / m.WINDOW
MAX_PASSES = 5
COUNT_TOLERANCE = 1e-9


def dumps(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",",":"))


def read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def supported_damage(totals):
    # raw_score adds offense G in units of base party damage. For a fixed
    # lineup that unit is the party's own D, excluding the survival exchange.
    return totals["D"] * (1 + totals["G"])


def front_costs(rules, crystal, q, histories, times):
    """One front press per chain. A discount earned now pays for the next press."""
    wind, passion = rules["wind"], rules["passion"]
    cost = rules["fc"]["crystals"][crystal]["cost"]
    if crystal != wind["crystal"]:
        return [cost]*len(times)
    chihiro, aqua = wind["chihiro"], wind["aqua"]
    refund = chihiro in q.get("frontFC",[])
    discount = wind["discount"]
    core = q["backFC"]
    # No Blue Star timeline exists. As in evaluateFC, allow an explicit state.
    eligible = aqua in core and q.get("blueStar",True)
    supplier = passion["supplier"]
    # CrestHistory excludes all same-time grants. The engine counts Miltyu's
    # earlier attack for Aqua's personal check, not for the crystal bonus.
    earlier = (eligible and supplier in core[:core.index(aqua)] and
               histories[aqua]["element"] in passion["targetElements"])
    costs = []
    pending = 0
    for j,_ in enumerate(times):
        net = cost - pending
        pending = 0
        if refund:
            net -= wind["refund"]
            if histories[chihiro]["충격"].fc[j]["held"] >= wind["extraAtImpactCost"]:
                net -= wind["extraRefund"]
        costs.append(max(0,net))
        if eligible:
            held = histories[aqua]["정열"].fc[j]["held"]
            if held + (passion["backFC"] if earlier else 0) >= discount["minPassion"]:
                pending = discount["nextFront"]
    return costs


def damage_change(current, base):
    delta = current["supportedD"] - base["supportedD"]
    return dict(supportedD=delta, supportedRate=delta/base["supportedD"] if base["supportedD"] else None)


def format_change(change):
    rate = change["supportedRate"]
    percent = "—" if rate is None else f"{rate:+.2%}" if rate else "0.00%"
    amount = change["supportedD"]
    return f"{amount:+,.1f} ({percent})" if amount else f"0.0 ({percent})"


class ActualParty(m.CrestParty):
    """Use the supplied slots instead of searching for reference role holders."""
    def __init__(self, section, crest, front, back, equipment):
        self.section, self.crest, self.members = section, crest, back
        self.cache = {}
        self.bind(front,equipment)


class Evaluator:
    def __init__(self):
        self.date = datetime.now(KST).date().isoformat()
        capture = {}
        self.data = prepare(self.date, capture=capture)
        self.chars = {c["id"]:c for c in self.data["characters"]}
        self.windows = capture["windows"]
        self.sections = capture["sections"]
        self.rules = self.data["rules"]
        self.gems = {g["bonus"]["crest"]:(name,g) for name,g in self.rules["fc"]["crystals"].items()
                     if g["slot"]=="back" and g.get("bonus")}
        self.types = {name:self.data["equipmentCatalog"][str(m.REVIEW["weaponEffects"][name]["family"])]["typeId"]
                      for name in ALL}

    def template(self,i):
        return self.windows[i]["fcScore"]

    def setup(self, q):
        section = q["section"]
        require(section in ("P","S","M") and q.get("mode","idle") in ("tap","idle"),"계열 또는 모드 오류")
        front,back,assist = (list(q[k]) for k in ("front","back","assist"))
        ids = front+back+assist
        require(front and len(front+back)==m.SIZE and len(assist)<=m.PARTY["assist"]
                and len(set(ids))==len(ids), "전투 7명, 어시스트 최대 3명, 중복 불가")
        for pos,group in (("front",front),("back",back),("assist",assist)):
            require(all(i in self.chars and self.chars[i]["position"]==pos for i in group),pos+" 위치 오류")
        fc = list(q["backFC"])
        require(len(fc)==len(set(fc))==m.PARTY["backFC"] and set(fc)<=set(back),"백 FC 4명 확인")
        back = fc + [i for i in back if i not in fc]
        require(q["crystal"] in [n for n,_ in self.gems.values()],"백 크리스탈 확인")
        slots = self.rules["assist"]["slots"]
        chargers = [i for i in slots[2] if i in assist]
        gemma = slots[1][0] in assist
        field = "chargers" if len(chargers)>1 else "charger"
        source = chargers if len(chargers)>1 else next(iter(chargers),None)
        budget = next(b for b in self.rules["assist"]["budgets"]
                      if b["gemma"]==gemma and field in b and b[field]==source)
        front_fc = set(q.get("frontFC",[]))
        limit = self.rules["fc"]["crystals"][self.rules["assist"]["supplyCrystal"]]["limit"]
        assist_fc = set(q.get("assistFC",assist[:limit] if gemma else []))
        require(len(assist_fc)<=limit,"어시스트 FC 인원 초과")
        require(front_fc<=set(front+assist) and assist_fc<=set(assist) and not front_fc & assist_fc,"FC 경로 중복 또는 위치 오류")
        priority = back+front+assist
        owners = {}
        for key,i in q.get("owners",{}).items():
            name = NAMES.get(key,key)
            require(name in ALL and i in ids and self.chars[i]["weapon_type_id"]==self.types[name]
                    and i not in owners.values() and name not in owners, "유니크 담당 확인")
            owners[name] = i
        for i in ([] if q.get("fixedOwners") else priority):
            name = self.template(i).weapon["name"]
            if name in ALL and i not in owners.values():
                owners.setdefault(name,i)
        if q.get("dressOwner") is not None:
            require(q["dressOwner"] in ids and self.chars[q["dressOwner"]]["armor_type_id"]==
                    self.rules["equipment"]["dress"]["typeId"],"드레스 담당 확인")
        return front,back,assist,front_fc,assist_fc,budget,owners

    def slots(self, front, back):
        dealers = {i for i in back if self.template(i).x["role"] in m.DEALER_ROLES}
        fc = back[:m.PARTY["backFC"]]
        core = len(dealers.intersection(fc))
        if dealers:
            d,late,other = m.weights(core,len(dealers)-core)
        else:
            d = late = other = 1/m.SIZE
        return [dict(id=i,element=self.template(i).x["element"],position=self.template(i).pos,
                     dealer=i in dealers,weapon=self.chars[i]["weapon_type_id"]==m.WEAPON_TYPES["지팡이"],
                     weight=(d if i in fc else late) if i in dealers else other) for i in front+back]

    def fight(self, q, setup, owned, front_crystal=None, costs=None):
        front,back,assist,front_fc,assist_fc,budget,owners = setup
        slots = self.slots(front,back)
        assigned = {i:n for n,i in owners.items()}
        section = q["section"]
        gem = self.rules["fc"]["crystals"][q["crystal"]]
        crest = gem["bonus"]["crest"]
        def make(i,received=0):
            t = self.template(i)
            x = dict(t.x,_slots=[dict(s,own=s["id"]==i) for s in slots])
            weapon = t.weapon
            if i in assigned:
                name = assigned[i]
                weapon = dict(weapon,name=name,family=m.REVIEW["weaponEffects"][name]["family"])
                weapon = m.owned_weapon(weapon,owned)
            else:
                weapon = m.owned_weapon(weapon,set())
            lane = "프론트" if i in front_fc else t.pos
            fc = (m.BASE["fc"] if i in front_fc or i in q["backFC"] else
                  budget["presses"]/FACTOR if i in assist_fc else 0)
            return m.Window(x,t.pos,weapon,fc,t.shock,received,section if i in back else t.section,lane)

        ids = front+back+assist
        ws = [make(i) for i in ids]
        for j,i in enumerate(front+back):
            if any("회복을 받을" in e["trigger"] for e in ws[j].x["crestSupply"]["self"]):
                ws[j] = make(i,sum(w.healing["received"][j] for k,w in enumerate(ws) if j!=k))
        def bind(members):
            parties = {k:ActualParty(section,k,members[:len(front)],members[len(front):m.SIZE],self.rules["equipment"])
                       for k in self.gems}
            for w in members:
                w.party = parties
            return parties
        refs = bind(ws)
        # The same extraction as support(), without a second marginal valuation.
        # Self receipts come from own_grants; an equipped bow is not a self skill.
        events = [{k:list(w.own_grants(k)) for k in refs} for w in ws]
        given = [{k:0 for k in refs} for w in ws]
        for j,w in enumerate(ws):
            for k,(_,g) in self.gems.items():
                gifts = []
                w.support(section,g,gift_sink=gifts)
                for r,grants in enumerate(gifts,len(front)):
                    events[r][k].extend(grants)
                    given[j][k] += sum(n for _,n,_ in grants)
        if q.get("dressOwner") is not None:
            dress = self.rules["equipment"]["dress"]
            for r in range(m.SIZE):
                for time in m.ticks(dress["seconds"]):
                    events[r]["충격"].append((time,dress["impact"],1))
                    given[ids.index(q["dressOwner"])]["충격"] += dress["impact"]
        histories = []
        for j,w in enumerate(ws):
            cost = refs["충격"].cost(w)
            histories.append({k:m.CrestHistory(k,grants,cost,w.times) for k,grants in events[j].items()})
        if front_crystal:
            by_id = {i:dict(h,element=self.chars[i]["element_type"]) for i,h in zip(ids,histories)}
            costs.extend(front_costs(self.rules,front_crystal,q,by_id,m.FC_TIMES))
        totals = tuple(sum(h["정열"].fc[j]["held"] for h in histories[len(front):len(front)+m.PARTY["backFC"]])
                       for j in range(len(m.FC_TIMES)))
        ws = [refs[crest].conditioned(w,h,totals) for w,h in zip(ws,histories)]
        refs = bind(ws)
        members = []
        for i,w,h,sent in zip(ids,ws,histories,given):
            p = w.personal_result(gem)
            g = w.support(section,gem,gift_sink=[])
            cloak = refs["충격"].cloak_gain(w,h["충격"])
            for key in ("G","support","direct"):
                g[key] += cloak
            members.append(dict(id=i,name=self.chars[i]["name"],position=w.pos,fc=w.fc,lane=w.lane,
                                weapon=None if w.weapon.get("inactive") else w.weapon["name"],
                                paths=p["damagePaths"],D=p["D"],E=p["E"] if i not in assist else 0,H=p["H"],
                                support=g["support"],G=g["G"],survival=g["survival"],direct=g["direct"],
                                crestG=g["crest"],weaponStacks=g["weaponStacks"],
                                crests={k:dict(sent=sent[k]/FACTOR,received=sum(v for _,v,_ in a.grants)/FACTOR,
                                               mean=a.mean,uptime=a.uptime(gem["bonus"]["min"]),
                                               spent=sum(row["used"] for row in a.fc)/FACTOR,
                                               fcUptime=a.uptime(gem["bonus"]["min"],True) if w.fc else 0)
                                        for k,a in h.items()}))
        return members

    def _run(self,q,setup,names,front_crystal):
        front,back,_,_,_,initial,_ = setup
        budget = initial
        # Each integer timeline is deterministic for this request and weapon set.
        # Cache only within a run, never across ownership deltas or parties.
        cache = {}
        def scenario(count):
            if count not in cache:
                costs = []
                with m.fight_clock(count,initial["presses"]):
                    rows = self.fight(q,setup,names,front_crystal,costs)
                cache[count] = rows,costs
            return cache[count]

        with patch.dict(m.PARTY,front=len(front),back=len(back)):
            if front_crystal:
                price = self.rules["fc"]["crystals"][front_crystal]["cost"]
                for step in range(1,MAX_PASSES+1):
                    # Weight total mana first, then divide by expected presses.
                    spent = sum(s["weight"]*sum(scenario(s["count"])[1]) for s in budget["scenarios"])
                    mean = spent/budget["count"]
                    n = round(initial["net"]/(initial["cost"]+mean),10)
                    converged = abs(n-budget["count"]) < COUNT_TOLERANCE
                    scenarios = m.fc_scenarios(n)
                    budget = dict(initial,frontCrystal=front_crystal,frontCost=price,frontNetMean=mean,
                                  countBefore=initial["count"],count=n,passes=step,converged=converged,
                                  scenarios=scenarios,fcShare=sum(s["weight"]*(s["count"]//2) for s in scenarios)/n)
                    if converged:
                        break
            # Use the final split even when the iteration limit was reached.
            fights = []
            for sc in budget["scenarios"]:
                rows,costs = scenario(sc["count"])
                if front_crystal:
                    sc["frontCosts"] = costs
                fights.append(rows)
            if front_crystal:
                # On the last nonconverged pass the price used to set count can
                # differ from the one observed on the resulting timelines.
                budget["frontNetMeasured"] = sum(
                    sc["weight"]*sum(sc["frontCosts"]) for sc in budget["scenarios"])/budget["count"]
        rows = fights[0] if len(fights)==1 else m.mix_fights(*fights,budget["scenarios"][1]["weight"])
        totals = {k:sum(row[k] for row in rows) for k in ("D","E","H","support","G","direct","survival","crestG")}
        totals["paths"] = {k:sum(r["paths"].get(k,0) for r in rows)
                           for k in ("skill","normal","fc","crystalRank")}
        totals["supply"] = {k:sum(r["crests"][k]["sent"] for r in rows) for k in self.gems}
        fight = dict(totals,D=totals["D"]*FACTOR,H=totals["H"]*FACTOR,
                     paths={k:v*FACTOR for k,v in totals["paths"].items()},
                     supply={k:v*FACTOR for k,v in totals["supply"].items()})
        for period in (totals,fight):
            period["supportedD"] = supported_damage(period)
        return dict(members=rows,window=totals,fight=fight,budget=budget)

    def evaluate(self,q):
        setup = self.setup(q)
        _,_,_,front_fc,_,_,owners = setup
        crystal = q.get("frontCrystal",self.rules["wind"]["crystal"] if front_fc else None)
        if crystal is not None:
            gem = self.rules["fc"]["crystals"].get(crystal)
            require(gem and gem["slot"]=="front" and len(front_fc)<=gem["limit"],"프론트 크리스탈과 참가 인원 확인")
        else:
            require(not front_fc,"프론트 FC 참가 시 크리스탈 필요")
        owned = frozenset(q.get("ownedUniques",ALL))
        require(owned<=ALL,"보유 무기 이름 확인")
        result = self._run(q,setup,owned,crystal)
        budget = result.pop("budget")
        result.update(version=m.CREST_VERSION,seconds=m.WINDOW,fightSeconds=m.FIGHT,budget=budget,
                      owners={k:i for k,i in owners.items() if k in owned},deltas={})
        if not q.get("deltas", True):
            return result
        for name in sorted(owned):
            alternate = self._run(q,setup,owned-{name},crystal)
            result["deltas"][name] = {}
            for period in ("window","fight"):
                current,base = result[period],alternate[period]
                delta = {k:current[k]-base[k] for k in ("D","E","H","support","direct","survival","crestG")}
                result["deltas"][name][period] = {**delta,**damage_change(current,base)}
        return result

    def check_reference(self,q):
        # Replay the *index* contract separately. Actual-party receipts and the
        # single-copy assignment deliberately replace the index's external floor.
        section = q["section"]
        name = q["crystal"]
        gem = self.rules["fc"]["crystals"][name]
        crest = gem["bonus"]["crest"]
        budget = self.rules["assist"]["budgets"][0]
        expected = {i:self.chars[i]["estimate"]["partyParts"][section][
            "fcScore" if i in q["backFC"] else "backScore"][name] for i in q["back"]}
        sums = {i:dict.fromkeys(("D","E","H","support"),0.) for i in expected}
        for sc in budget["scenarios"]:
            with m.fight_clock(sc["count"],budget["presses"]):
                roster = {}
                for i,templates in self.windows.items():
                    t = templates["fcScore"]
                    if t.pos!="어시스트":
                        roster[i] = dict(crest=t.x["crest"],_windows={
                            k:m.Window(t.x,t.pos,t.weapon,m.BASE["fc"] if k=="fcScore" else 0,t.shock)
                            for k in ("fcScore","backScore")})
                ref = m.CrestParty(section,crest,self.sections,roster,self.rules["equipment"])
                require([w.x["id"] for w in ref.damage_members]==q["front"]+q["back"],"기준 편성 불일치")
                actual = ActualParty(section,crest,ref.damage_members[:len(q["front"])],ref.members,self.rules["equipment"])
                healer = roster[self.sections[m.CONV["healerReference"][name]]["힐러"][0]]["_windows"]["fcScore"]
                if healer.section!=section:
                    healer = m.Window(healer.x,healer.pos,healer.weapon,healer.fc,healer.shock,section=section)
                for t in actual.members:
                    i = t.x["id"]
                    needs = not t.book and any("회복을 받을" in r["trigger"] for r in t.x["crestSupply"]["self"])
                    w = m.Window(t.x,t.pos,t.weapon,t.fc,t.shock,healer.healing["perTarget"] if needs else 0,section)
                    w.party = {crest:actual}
                    p = m.piece(w,section,gem)
                    for k in sums[i]:
                        sums[i][k] += sc["weight"]*p[k]
        for i,row in sums.items():
            for k,value in row.items():
                require(isclose(value,expected[i][k],abs_tol=1e-9),f"기준 {section} {i} {k} {value} != {expected[i][k]}")

    def check_conditional_normals(self):
        from unittest.mock import patch
        # The six published lineups do not field Kristy. Exercise the same
        # own_grants clock that fight() feeds into the actual party histories.
        for cid, rule in m.MODEL["conditionalUptime"].items():
            t = self.template(int(cid))
            crest = t.x["crest"]
            gem = self.gems[crest][1]
            for fc in (0,m.BASE["fc"]):
                paths, events = [], []
                for u in (0,.5,1):
                    with patch.dict(rule,uptime=u):
                        w = m.Window(t.x,t.pos,t.weapon,fc,t.shock)
                        paths.append(w.personal_result(gem)["damagePaths"]["normal"])
                        events.append([(time,n) for time,n,r in w.own_grants(crest) if time>0 and r])
                require(0 < paths[0] < paths[2] and isclose(paths[1],(paths[0]+paths[2])/2),
                        f"{cid} 미발동 시 일반 평타 복원")
                require(not events[0] and events[2] and events[1]==[(t,n/2) for t,n in events[2]],
                        f"{cid} 강화 평타와 충격 지급 시점·수량")

    def check_front_mana(self,inputs):
        cases = {q["key"]:dict(q,deltas=False) for q in inputs}
        # Frozen all-owned fights from the P8 scenarios, before charging front FC.
        frozen = {"passion":664758.576106097, "shock":553603.1592693243, "mixed":606294.7017741642}
        for key,expected in frozen.items():
            q = cases[key]
            result = self.evaluate(q)
            require(result["budget"]==self.setup(q)[5] and result["budget"]["count"]==5.25
                    and isclose(result["fight"]["supportedD"],expected,rel_tol=1e-12),
                    f"P10 프론트 비움 {key} {result['fight']['supportedD']} != {expected}")
        guide = cases["guideP"]
        paid = self.evaluate(guide)["budget"]
        require(paid["countBefore"]==4.32 and isclose(paid["frontNetMean"],3) and
                paid["count"]==round(17.28/7,10) and paid["converged"],"P10 열풍 기본 비용")
        mixed = cases["mixedGuide"]
        chihiro = self.evaluate(mixed)["budget"]
        require(chihiro["count"]<chihiro["countBefore"] and 1<=chihiro["frontNetMean"]<=2
                and chihiro["passes"]<=MAX_PASSES,"P10 치히로 환급")
        require(isclose(chihiro["count"]*(chihiro["cost"]+chihiro["frontNetMean"]),chihiro["net"])
                and all(len(s["frontCosts"])==s["count"] for s in chihiro["scenarios"])
                and (chihiro["converged"] or chihiro["passes"]==MAX_PASSES),"P10 비용과 최종 시계 일치")
        other = self.evaluate(dict(mixed,frontCrystal="파괴",frontFC=mixed["front"]))["budget"]
        require(other["frontNetMean"]==3 and other["count"]==3,"P10 파괴는 열풍 환급 없음")
        scarce = self.evaluate(dict(guide,assist=guide["assistFC"]))["budget"]
        require([s["count"] for s in scarce["scenarios"]]==[0,1] and
                isclose(scarce["count"],5.28/7),"P10 충전역 없이 회복 사용")

        wind = self.rules["wind"]
        supplier, aqua = self.rules["passion"]["supplier"], wind["aqua"]
        times = (15,45,75)
        histories = {
            wind["chihiro"]:{"충격":m.CrestHistory("충격",[(0,10,1),(45,10,1)],10,times)},
            aqua:{"정열":m.CrestHistory("정열",[(0,18,1)],times=times),
                  "element":self.chars[aqua]["element_type"]}}
        def costs(core,star=True):
            q = dict(frontFC=[wind["chihiro"]],backFC=core,blueStar=star)
            return front_costs(self.rules,wind["crystal"],q,histories,times)
        require(costs([supplier,aqua])==[1,0,0],"P10 아쿠아 다음 회차 할인과 0 하한")
        require(costs([aqua,supplier])==costs([supplier,aqua],False)==costs([supplier])==[1,2,1],
                "P10 공격 순서·블루스타·참가 조건과 충격 소비 시점")

    def self_test(self,inputs):
        self.check_conditional_normals()
        self.check_front_mana(inputs)
        slots = self.rules["assist"]["slots"]
        pico, gemma = slots[0][0], slots[1][0]
        melissa, haley = slots[2]
        ref = next(q for q in inputs if q["key"]=="guideS")
        for assist,fc,count in (([pico,melissa,haley],[],6.9375),
                                ([pico,gemma,melissa],[pico,gemma],4.32),
                                ([pico,gemma,haley],[pico,gemma],3.0075)):
            q = dict(ref,frontFC=[],assist=assist,assistFC=fc,
                     roster=ref["front"]+ref["back"]+[pico,gemma,melissa,haley],ownedUniques=[])
            result = self.evaluate(q)
            require(result["budget"]["count"]==count, f"P5 실제 충전역 예산 {assist}")
        require(isclose(supported_damage(dict(D=1000,G=.15,support=.2)),1150),"화력 지원만 환산")
        require(damage_change(dict(supportedD=1),dict(supportedD=0))["supportedRate"] is None,"비율 분모 0")
        def equivalent(db,oracle):
            for a,b in zip(db["characters"],oracle["characters"],strict=True):
                for field in ("indexScores","budgetScores","partyParts","score","backScore"):
                    require(a["id"]==b["id"] and a["estimate"][field]==b["estimate"][field],
                            f'{a["name"]} {field} 보유 비교')
        equivalent(self.data,prepare(self.date,owned_uniques=ALL))
        for name in sorted(ALL):
            equivalent(prepare(self.date,owned_uniques=ALL-{name}),m.without_uniques(prepare,self.date,{name}))
        for q in inputs:
            if q["key"] in ("guideP","guideS"):
                self.check_reference(q)
            baseline = self.evaluate(q)
            require(self.evaluate(dict(q,deltas=False)) == dict(baseline,deltas={}),
                    "장비별 차이 계산 생략 시 파티 수치 일치")
            require(baseline==self.evaluate(dict(q,ownedUniques=sorted(ALL))),"기본 보유값 불일치")
            require(not self.evaluate(dict(q,ownedUniques=[]))["owners"],"미보유 무기 배정")
            for name in ALL:
                require(sum(r["weapon"]==name for r in baseline["members"])<=1,"중복 장착")
                missing = self.evaluate(dict(q,ownedUniques=sorted(ALL-{name})))
                for period in ("window","fight"):
                    full,without = baseline[period],missing[period]
                    diff = baseline["deltas"][name][period]
                    expected = full["D"]-without["D"] + full["D"]*full["G"]-without["D"]*without["G"]
                    require(isclose(diff["supportedD"],expected,abs_tol=1e-8),name+" 지원 포함 피해 차이")
                    require(isclose(diff["supportedRate"]*without["supportedD"],expected,abs_tol=1e-8),
                            name+" 미보유 기준 증가율")
                    loss = damage_change(without,full)
                    require(isclose(loss["supportedRate"]*full["supportedD"],-expected,abs_tol=1e-8),
                            name+" 세 무기 보유 대비 증감률")
                    if full["D"]==without["D"] and full["G"]>without["G"]:
                        require(diff["supportedD"]>0,name+" 지원 전용 효과 누락")
            for row in baseline["members"]:
                require(isclose(sum(row["paths"].values()),row["D"],abs_tol=1e-8),"경로별 피해 합계")
            require(isclose(baseline["fight"]["D"],baseline["window"]["D"]*FACTOR),"전투 환산")
            require(isclose(baseline["fight"]["supportedD"],baseline["window"]["supportedD"]*FACTOR),
                    "지원 포함 전투 환산")
        print("P1 보유·단일 미보유·기준 파티·피해 경로 통과",file=sys.stderr)


def mana_report(ev,inputs):
    """Replay the former free front on the same prepared data without changing the public API."""
    ids = {c["name"]:i for i,c in ev.chars.items()}
    def team(*names):
        return [ids[name] for name in names]
    core = team("밀티유","샤논","알바","【각성】 베리사")
    chargers = team("멜리사","【수영복】 헤일리")
    front = team("스칼렛","치히로")
    pair = dict(section="P",crystal="붕괴",backFC=core,assistFC=[],ownedUniques=sorted(ALL))
    basic = dict(pair,key="정열 기본",front=team("웬디"),frontFC=[],
                 back=core+team("크리스티","루시타"),assist=chargers+team("그라디아"))
    wind = dict(pair,key="정열 열풍",front=front,frontFC=front,
                back=core+team("아쿠아"),assist=team("플레어")+chargers)
    print("편성 | 백 FC 전 → 후 | 90초 지원 포함 피해 전 → 후 | 프론트 평균 순비용 | 반복 | 수렴")
    for q in [*inputs,basic,wind]:
        before = ev._run(q,ev.setup(q),ALL,None)
        after = ev.evaluate(dict(q,deltas=False))
        b = after["budget"]
        print(f"{TITLES.get(q['key'],q['key'])} | {before['budget']['count']:g} → {b['count']:.8g} | "
              f"{before['fight']['supportedD']:,.1f} → {after['fight']['supportedD']:,.1f} | "
              f"{b.get('frontNetMean',0):.6g} | {b.get('passes',0)} | "
              f"{'예' if b.get('converged') else '아니요' if 'passes' in b else '—'}")


def generate(ev,inputs):
    scenarios = []
    report = ["## 파티별 결과", "", "편성을 고정했다. 두 증감 열은 모두 90초 지원 포함 피해 기준이다.",
              "", "| 편성 | 보유 조건 | 지원 포함 피해 | 세 무기 보유 대비 | 무기별 미보유 대비 | 30초 자체 피해 | 90초 자체 피해 | 화력 지원 G | EHP | 90초 회복 | 종합 지원 |",
              "|---|---|---:|---:|---|---:|---:|---:|---:|---:|---:|"]
    for q in inputs:
        cases = [("all",ALL,"세 무기 보유")]
        cases += [(k,ALL-{n},LABELS[k]+" 미보유") for k,n in NAMES.items()]
        cases.append(("none",set(),"세 무기 미보유"))
        for key,owned,label in cases:
            req = dict(q,ownedUniques=sorted(owned))
            result = ev.evaluate(req)
            title = TITLES[q["key"]]
            t = result["fight"]
            if key=="all":
                full = t
            vs_all = damage_change(t,full)
            seen = sha256(dumps([req,result,vs_all]).encode()).hexdigest()
            scenarios.append(dict(key=q["key"]+"-"+key,title=title,condition=label,input=req,result=result,
                                  vsAll=vs_all,seen=seen))
            delta = " · ".join(f'{LABELS_LOCAL[n]} {format_change(v["fight"])}'
                               for n,v in result["deltas"].items()) or "—"
            comparison = "기준" if key=="all" else format_change(vs_all)
            report.append(f'| {title} | {label} | {t["supportedD"]:,.1f} | {comparison} | {delta} | '
                          f'{result["window"]["D"]:,.1f} | {t["D"]:,.1f} | {t["G"]:.2%} | '
                          f'{t["E"]:,.1f} | {t["H"]:,.1f} | {t["support"]:.2%} |')
    payload = dumps(dict(version=m.CREST_VERSION,status="ready",labels=LABELS_LOCAL,scenarios=scenarios))
    WORK.mkdir(parents=True,exist_ok=True)
    (WORK/"scenarios.json").write_text(payload+"\n",encoding="utf-8")
    (ROOT/"site/js/party_scenarios.js").write_text("window.COMBO_PARTIES = "+payload+";\n",encoding="utf-8")
    path = RESEARCH/"P1_REPORT_KO.md"
    marker = "<!-- P1-results -->"
    intro = path.read_text(encoding="utf-8").split(marker)[0]
    path.write_text(intro+marker+"\n"+"\n".join(report)+"\n",encoding="utf-8")
    print(f"P1 {len(scenarios)}건 생성",file=sys.stderr)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("input",nargs="?",type=Path)
    cli.add_argument("--self-test",action="store_true")
    cli.add_argument("--mana-report",action="store_true")
    cli.add_argument("--scenarios",action="store_true")
    args = cli.parse_args()
    ev = Evaluator()
    if args.self_test or args.scenarios or args.mana_report:
        inputs = read(RESEARCH/"sample_parties.json")
        if args.mana_report:
            mana_report(ev,inputs)
        if args.self_test:
            ev.self_test(inputs)
        if args.scenarios:
            generate(ev,inputs)
    else:
        request = read(args.input) if args.input else json.load(sys.stdin)
        print(dumps(ev.evaluate(request)))


if __name__=="__main__":
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stdin.reconfigure(encoding="utf-8-sig")
    main()
