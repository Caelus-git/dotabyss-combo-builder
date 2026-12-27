//! Immutable inputs shared by all threads: context tables, profiles, party cards.
use crate::dec::Dec;
use crate::val::{Res, Val};
use std::collections::{HashMap, HashSet};
use std::sync::{Arc, Mutex};

/// Codes with a fixed channel index. The first seven are effect_ir.STACKS, in order.
pub const BASE: &[i64] = &[
    10000001, 10000002, 1000001, 1000002, 1000003, 1000004, 1000005, 1, 10, 11, 12, 13, 14, 20, 21, 30, 31, 32, 33, 41,
    42, 43, 51, 52, 53, 54, 55, 56, 70, 71, 80, 81, 90, 91, 110, 111, 120, 121, 130, 131, 140, 141, 160, 170, 190, 200,
    201, 202, 203, 501, 608, 701, 1001, 1002, 1003, 1004, 1011, 1012, 1013, 1014, 1021, 1022, 1023, 1024, 1031, 1032, 1033,
    1034, 1041, 1042, 1043, 1044, 1051, 1052, 1053, 1054, 1061, 1062, 1063, 1064, 3020, 3022, 3024, 3026, 3028, 3030,
    3101, 20000001, 57, 58, 4001, 112, 113, 603, 64, 602, 1065,
];
pub const fn ix(c: i64) -> usize {
    let mut i = 0;
    while i < BASE.len() {
        if BASE[i] == c {
            return i;
        }
        i += 1;
    }
    panic!("code without a fixed index")
}
pub const NSTACK: usize = 7;
pub const PASSION: usize = 0;
pub const IMPACT: usize = 1;

#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Order {
    Hate,
    HighHp,
    LowHp,
    HighRatio,
    LowRatio,
    Attack,
    Distance,
    Near,
    Far,
    Random,
    LowCharge,
    Other,
}
fn order(s: &str) -> Order {
    match s {
        "HighestHate" => Order::Hate,
        "HighestHp" => Order::HighHp,
        "LowestHp" => Order::LowHp,
        "HighestHpRatio" => Order::HighRatio,
        "LowestHpRatio" => Order::LowRatio,
        "HighestAttack" => Order::Attack,
        "Distance" => Order::Distance,
        "MostNearTarget" => Order::Near,
        "MostFarTarget" => Order::Far,
        "Random" => Order::Random,
        "LowestSkillChargeRatio" => Order::LowCharge,
        _ => Order::Other,
    }
}

#[derive(Clone, Copy, Default)]
pub struct Flags {
    pub higher: bool,
    pub additive: bool,
    pub unique: bool,
    pub debuff: bool,
    /// status_effects.STRATEGY: 1 allow, 2 higher, 3 latest, 0 absent.
    pub strategy: u8,
}

#[derive(Default)]
pub struct Names {
    pub codes: Vec<i64>,
    index: HashMap<Vec<i64>, usize>,
    /// The whole code of every index, longer than one number for the filtered damage bonuses.
    pub keys: Vec<Vec<i64>>,
    pub flags: Vec<Flags>,
    owners: HashMap<String, u32>,
}
impl Names {
    fn code(&mut self, k: &[i64], pol: &Policy) -> usize {
        if let Some(&i) = self.index.get(k) {
            return i;
        }
        let i = self.codes.len();
        let plain = k.len() == 1;
        self.index.insert(k.to_vec(), i);
        self.keys.push(k.to_vec());
        self.codes.push(if plain { k[0] } else { -1 });
        self.flags.push(Flags {
            higher: pol.higher.contains(&k[0]),
            additive: plain && pol.additive.contains(&k[0]),
            unique: plain && pol.unique.contains(&k[0]),
            debuff: plain && pol.debuffs.contains(&k[0]),
            strategy: if plain { pol.strategy.iter().find(|s| s.0 == k[0]).map_or(0, |s| s.1 as u8 + 1) } else { 0 },
        });
        i
    }
    fn owner(&mut self, s: &str) -> u32 {
        let n = self.owners.len() as u32;
        *self.owners.entry(s.to_string()).or_insert(n)
    }
}

pub struct Policy {
    higher: Vec<i64>,
    additive: Vec<i64>,
    unique: Vec<i64>,
    debuffs: Vec<i64>,
    strategy: Vec<(i64, i64)>,
}

pub struct Move {
    pub speed: f64,
    pub first: Vec<(f64, f64)>,
    pub start: f64,
    pub period: f64,
    pub repeat: Vec<(f64, f64)>,
}
/// incoming.py: whom one hit of a boss clip looks for.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Aim {
    All,
    Box,
    Front1,
    Nearest,
    RandomFront,
    Random,
    HpHigh,
    GospelMin,
    Ice,
    /// Only with db_boss_buffs: every later action costs HP, the gospel is called in.
    Blizzard,
    Martyr,
    /// Heals the adds in a box around the boss.
    Heal,
    /// A clip that only changes the boss's own ATK and DEF.
    Own,
    /// sp46 runs this counter.
    Counted,
}
pub struct Blow {
    /// Aim::Heal: per mille of max HP, box width.
    pub heal: i64,
    pub width: f64,
    pub t: Dec,
    pub aim: Aim,
    pub rate: i64,
    pub n: i64,
    pub k: usize,
    pub reach: f64,
    pub splash: Option<f64>,
    /// Per mille added per ice layer, faith level.
    pub ice: i64,
    pub faith: Option<i64>,
    /// One more target per ten stacks of resonance.
    pub res: bool,
    /// Per mille added per hunger stack. Then what a hit leaves on a member: hunger, gospel, burn (chance, seconds).
    pub hungry: i64,
    pub hunger: i64,
    pub gospel: i64,
    pub burn: Option<(i64, i64)>,
    /// Stacks the boss feeds on, hit or not.
    pub satiety: i64,
}
pub struct Act {
    pub name: String,
    pub name_r: String,
    pub length: Dec,
    pub normal: bool,
    pub hits: Vec<Blow>,
    /// The action table knows it. Others only stand in the lists of the boss tab.
    pub known: bool,
    pub part: Option<Part>,
}
/// boss_tab.act: what a named action starts besides its hits.
#[derive(Clone, Copy, PartialEq, Debug)]
pub enum Part {
    Barrier,
    Heart,
    Dread,
    Sinner,
    Fanatic,
    Appeal,
    Stardust,
    Cure,
    Grace,
    Flock,
}
#[derive(Clone, Copy)]
pub enum Step {
    Skill(usize, Dec),
    Wait(Dec),
    Pause(Dec),
    Hide,
}
/// Action list of one boss: incoming.json.
pub struct Raid {
    pub name_r: String,
    pub crit: i64,
    pub crit_damage: i64,
    pub interval: Vec<Dec>,
    pub acts: Vec<Act>,
    pub normal: usize,
    /// First pass and loop, by phase.
    pub scripts: Vec<(Vec<Step>, Vec<Step>)>,
}
#[derive(Clone, Copy, PartialEq)]
pub enum Reach {
    Near,
    Far,
    Random,
}
pub struct Raider {
    pub length: Dec,
    pub interval: Dec,
    /// Per mille that the next attack follows at once.
    pub combo: i64,
    pub crit: i64,
    pub crit_damage: i64,
    pub who: Reach,
    pub hits: Vec<(Dec, i64)>,
    /// Its own action is a heal: it waits for somebody hurt.
    pub heals: bool,
    pub attack: i64,
    /// add_heal: seconds to its heal and length of the motion.
    pub mend: Option<(Dec, Dec)>,
}

pub struct Pattern {
    pub raid: Option<Raid>,
    pub name: String,
    pub instance: i64,
    pub commands: Vec<(i64, Vec<i64>)>,
    pub moves: Vec<Move>,
    pub ep: [i64; 6],
    pub ep_add: [i64; 6],
}
#[derive(Clone, Copy)]
pub struct Body {
    pub b: [f64; 3],
    pub attack: [f64; 5],
}
pub struct Foe {
    pub body: Body,
    pub speed: f64,
    pub attack: f64,
    pub flies: bool,
    /// far_adds: a healer does not come nearer than the edge of the battle area.
    pub stays: bool,
    /// aerial: its normal attack reaches flying members.
    pub strikes: bool,
}

pub struct Ctx {
    pub names: Mutex<Names>,
    pol: Policy,
    pub patterns: Vec<Pattern>,
    pub foes: HashMap<i64, Foe>,
    pub set: Vec<(f64, f64)>,
    pub summon: Vec<(f64, f64)>,
    pub faith: Vec<i64>,
    pub meteor: Vec<i64>,
    pub shower: Vec<i64>,
    pub scan: [f64; 4],
    pub impact: [f64; 4],
    pub chain_wait: Dec,
    pub last_wait: Dec,
    /// Normal attacks of the summoned enemies.
    pub raiders: HashMap<i64, Raider>,
    /// Per mille of max HP: burn per second, hunger per second and stack, blizzard per action.
    pub loss: [i64; 3],
    /// Appeal001A by faith: per mille on ATK and DEF, seconds.
    pub blessing: Vec<(i64, i64)>,
}

fn pair(v: &Val) -> Res<(f64, f64)> {
    Ok((v.at(0)?.f()?, v.at(1)?.f()?))
}
fn ints(v: &Val) -> Res<Vec<i64>> {
    v.map(|x| x.i())
}
fn arr<const N: usize>(v: &Val) -> Res<[f64; N]> {
    v.map(|x| x.f())?.try_into().map_err(|_| "array size".to_string())
}
fn six(v: &Val) -> Res<[i64; 6]> {
    ints(v)?.try_into().map_err(|_| "resistance".to_string())
}

fn two(v: &Val) -> Res<(i64, i64)> {
    Ok((v.at(0)?.i()?, v.at(1)?.i()?))
}
fn blow(x: &Val) -> Res<Blow> {
    Ok(Blow {
        t: x.at(0)?.d()?,
        aim: match x.at(1)?.s()? {
            "all" => Aim::All,
            "box" => Aim::Box,
            "front1" => Aim::Front1,
            "nearest" => Aim::Nearest,
            "random_front" => Aim::RandomFront,
            "random" => Aim::Random,
            "hp_high" => Aim::HpHigh,
            "gospel_min" => Aim::GospelMin,
            "ice" => Aim::Ice,
            "blizzard" => Aim::Blizzard,
            "martyr" => Aim::Martyr,
            "heal" => Aim::Heal,
            "integration" => Aim::Own,
            "resonance" | "pulsation" => Aim::Counted,
            w => return Err(format!("unsupported: enemy target rule {w}")),
        },
        rate: x.at(2)?.i()?,
        n: x.at(3)?.i()?,
        k: x.at(4)?.u()?,
        reach: x.at(5)?.f()?,
        splash: x.at(6)?.opt(|s| s.f())?,
        ice: x.at(7)?.i()?,
        faith: x.at(8)?.opt(|s| s.i())?,
        res: x.at(9)?.b()?,
        heal: x.at(10)?.i()?,
        width: x.at(11)?.f()?,
        hungry: x.at(12)?.i()?,
        hunger: x.at(13)?.i()?,
        gospel: x.at(14)?.i()?,
        burn: x.at(15)?.opt(two)?,
        satiety: x.at(16)?.i()?,
    })
}
fn raid(x: &Val, name: &str) -> Res<Raid> {
    let acts = x.at(3)?.map(|a| {
        let name = a.at(0)?.s()?;
        Ok(Act {
            name: name.into(),
            name_r: format!("'{name}'"),
            length: a.at(1)?.d()?,
            normal: name == "Attack001",
            hits: a.at(2)?.map(blow)?,
            known: a.at(3)?.b()?,
            part: match name {
                "Pulsation" => Some(Part::Barrier),
                "BurnHeart" => Some(Part::Heart),
                "Skill001B" => Some(Part::Dread),
                "Skill003A" => Some(Part::Sinner),
                "Skill003B" => Some(Part::Fanatic),
                "Appeal" => Some(Part::Appeal),
                "Stardust" => Some(Part::Stardust),
                "FlameCure" => Some(Part::Cure),
                "Skill003C" => Some(Part::Grace),
                "Appeal001" => Some(Part::Flock),
                _ => None,
            },
        })
    })?;
    let find = |s: &str| acts.iter().position(|a| a.name == s).ok_or(format!("enemy action {s}"));
    let steps = |v: &Val| {
        v.map(|s| {
            Ok(match s.at(0)?.s()? {
                "skill" => Step::Skill(find(s.at(1)?.s()?)?, s.at(2)?.d()?),
                "wait" => Step::Wait(s.at(1)?.d()?),
                "pause" => Step::Pause(s.at(1)?.d()?),
                "hide" => Step::Hide,
                k => return Err(format!("unsupported: enemy script step {k}")),
            })
        })
    };
    Ok(Raid {
        name_r: format!("'{name}'"),
        crit: x.at(0)?.i()?,
        crit_damage: x.at(1)?.i()?,
        interval: x.at(2)?.map(|t| t.d())?,
        normal: find("Attack001")?,
        scripts: x.at(4)?.map(|p| Ok((steps(p.at(0)?)?, steps(p.at(1)?)?)))?,
        acts,
    })
}

fn pattern(x: &Val, raid: Option<Raid>) -> Res<Pattern> {
    Ok(Pattern {
        raid,
        name: x.at(0)?.s()?.into(),
        instance: x.at(1)?.i()?,
        commands: x.at(2)?.map(|c| Ok((c.at(0)?.i()?, ints(c.at(1)?)?)))?,
        moves: x.at(3)?.map(|m| {
            Ok(Move {
                speed: m.at(0)?.f()?,
                first: m.at(1)?.map(pair)?,
                start: m.at(2)?.f()?,
                period: m.at(3)?.f()?,
                repeat: m.at(4)?.map(pair)?,
            })
        })?,
        ep: six(x.at(4)?)?,
        ep_add: six(x.at(5)?)?,
    })
}
fn foe(x: &Val) -> Res<(i64, Foe)> {
    let attack = if x.at(2)?.none() { [1.0, 1.5, 1.8, 0.0, 1.5] } else { arr(x.at(2)?)? };
    let body = Body { b: arr(x.at(1)?)?, attack };
    Ok((x.at(0)?.i()?, Foe { body, speed: x.at(3)?.f()? / 1000.0, attack: x.at(4)?.f()?, flies: x.at(5)?.b()?, stays: x.at(6)?.b()?, strikes: x.at(7)?.b()? }))
}
fn raider(x: &Val) -> Res<(i64, Raider)> {
    let r = Raider {
        length: x.at(1)?.d()?,
        interval: x.at(2)?.d()?,
        combo: x.at(7)?.i()?,
        crit: x.at(3)?.i()?,
        crit_damage: x.at(4)?.i()?,
        who: match x.at(5)?.s()? {
            "near" => Reach::Near,
            "far" => Reach::Far,
            "random" => Reach::Random,
            w => return Err(format!("unsupported: enemy target rule {w}")),
        },
        hits: x.at(6)?.map(|h| Ok((h.at(0)?.d()?, h.at(1)?.i()?)))?,
        heals: x.at(8)?.b()?,
        attack: x.at(9)?.i()?,
        mend: x.at(10)?.opt(|m| Ok((m.at(0)?.d()?, m.at(1)?.d()?)))?,
    };
    Ok((x.at(0)?.i()?, r))
}

/// boss_tab.element_factor by element of the attacker: weak, resistance 0..1. Index 0 is element 1.
pub type Element = [(bool, f64); 6];
#[derive(Clone, Copy)]
pub struct AddNums {
    pub hp: i64,
    pub attack: i64,
    pub defense: i64,
    pub crit: i64,
    pub crit_damage: i64,
    pub combo: i64,
}
/// Minions of one summon skill grow with the boss: command, by resonance / 10 instead of faith, levels.
#[derive(Clone, Copy)]
pub struct Growth {
    pub cmd: i64,
    pub resonance: bool,
    pub levels: usize,
}
/// tab_walk.py: minions go to the member they hate most, some members run to their target during a skill.
pub struct Walk {
    pub every: Dec,
    /// Half a member, threat lost per second.
    pub edge: f64,
    pub fall: f64,
    /// Threat of one hit: normal, special, action skill, force chain.
    pub gain: [f64; 4],
    pub moves: Vec<Option<Dash>>,
}
#[derive(Clone, Copy)]
pub struct Dash {
    pub wait: Dec,
    pub near: f64,
    pub side: f64,
    /// 0 = warp
    pub speed: f64,
    pub stay: f64,
}
pub struct AddRow {
    /// Its own numbers, then those of every level of the boss's summon skill (Growth).
    pub nums: Vec<AddNums>,
    pub ep: [i64; 6],
    pub traits: i64,
    pub element: Element,
    /// Mana for a kill, in thousandths. 0 without Scenario.kill_mana.
    pub drop: i64,
}
#[derive(Clone, Copy)]
pub enum Row {
    /// Action, length.
    Skill(usize, Dec),
    /// Without adds one motion, action and length, replaces the next steps.
    Unless(usize, Dec, usize),
    /// A motion without an effect of its own, also the time on the ground after the break.
    Pose(Dec),
    Wait(Dec),
    /// Seconds, the same as float, speed.
    Walk(Dec, f64, f64),
    Charge(Dec),
    Strike,
    Summon(i64, u8, Option<i64>, bool, Option<Dec>),
    Hush(Dec),
    Resume,
    Nightmare(i64),
    Hibernate(Dec),
    Faith,
    Appeal(bool),
    Predation(Dec),
    Burn(Dec),
    Resonate(i64, Dec),
    Pulse(Dec),
    Meteor(bool),
    Absorb(Dec),
    /// Index into Tab::picks.
    Pick(usize),
}
/// The numbers of one stage: line 1, line 2, line 3, assault.
pub struct Level {
    pub attack: i64,
    pub defense: i64,
    pub every: f64,
    pub every_text: Dec,
}
pub struct Barrier {
    pub hp: i64,
    pub seconds: Dec,
    pub down: Dec,
    pub length: Dec,
    pub resonance: i64,
    pub max_hp: i64,
}
pub struct Heart {
    pub count: Dec,
    pub absorb: Dec,
    pub delay: Dec,
    pub base: i64,
}
/// Dread, sinner and fanatic of 천사: time, extra targets, value and seconds by faith.
pub struct Verdict {
    pub at: Dec,
    pub charge: i64,
    pub targets: i64,
    pub value: Vec<i64>,
    pub seconds: Vec<Dec>,
}
pub struct Statue {
    pub power: f64,
    pub ratio: f64,
    pub every: Dec,
    pub spread: f64,
}
pub struct Trap {
    pub chance: i64,
    pub seconds: Dec,
    pub repair: Dec,
    pub ready: Dec,
}
/// boss_tab.json for one boss, without the parts that the scenario leaves out.
/// Scenario.tab_hand
#[derive(Clone, Copy)]
pub enum Hand {
    /// Press as in the main cards.
    Card,
    /// Manual play that saves: per mille of line 2 from which the hand waits, and the mana at which it presses all the same.
    Save(i64, i64),
    /// AUTO, but at the barrier and from the assault on only the player presses.
    Auto,
}
/// Scenario.foe_rules, foes.py.
pub struct FoeRules {
    pub stone: bool,
    pub weaken: bool,
    pub frozen: bool,
    pub loss: bool,
    pub star: bool,
    pub hp_link: bool,
    pub statue: bool,
    pub taunt: bool,
}
/// Rules that work in the main patterns and in the boss tab.
pub struct Rules {
    /// Scenario.cast_safe: hits, running damage, ailments and debuffs do nothing during the own skill or chain motion.
    pub safe: [bool; 3],
    /// Scenario.hit_rules: one crit roll per attack, equal HP ratios in the order of the formation.
    pub one_crit: bool,
    pub by_seat: bool,
    /// Metres sideways per lane of the formation.
    pub side: f64,
    /// Scenario.heal_atk: attack buffs of the healer raise the heal.
    pub heal_atk: bool,
    /// Scenario.crest_stats: per mille on ATK and crit of every held crest.
    pub crest: i64,
    /// Scenario.burn_hurt: what one second of burning costs the body, by kind of the boss. None = off.
    pub burn: Option<Vec<i64>>,
    pub foes: FoeRules,
    /// Scenario.bond by member: crit chance, charge, per mille. Empty without points. The HP is in Card::party.
    pub bond: Vec<(i64, i64)>,
    pub main: Option<Main>,
    pub aim: AimRules,
}
/// Scenario.aim_rules: which boxes, places and moments the hits of the members and the shots of the minions use.
pub struct AimRules {
    /// clip_box: a check on enemies has the box and centre of its own clip.
    pub clip_box: bool,
    /// ally_box: a check on allies reaches only those inside its box.
    pub ally_box: bool,
    /// far_adds: spatial.FAR, the free part of the range at either end, spatial.RIGHT_EDGE.
    pub far: Option<Far>,
    /// Right edge of the battle area, metres behind the pivot of the boss. A healing minion asks for it without far_adds, too.
    pub edge: f64,
    /// late_branch: a branch inside a projectile is decided when the projectile is made.
    pub late_branch: bool,
    /// near_once: a minion that was near the boss once stays a target, and checks have no such limit.
    pub near_once: bool,
    pub near_speed: f64,
    /// member_hate: threat of one hit of a minion and of a normal attack of the boss, for the member it strikes.
    pub hate: Option<(f64, f64)>,
    /// newborn: no choice and no AUTO count before its first own action. With how far a minion looks that heals.
    pub newborn: bool,
    /// last_two: a hit check leaves out the two newest of the new ones.
    pub last_two: bool,
    pub heal_reach: f64,
    /// sniper: buff 603 looks for the enemy far away. flyer: so do these members.
    pub sniper: bool,
    pub flyer: Option<Vec<bool>>,
    pub hate_first: Option<Steps>,
    /// How often the range of a healing minion counts, the part of it that is free at each end.
    pub add_heal: Option<(f64, f64)>,
    /// plant_box: the box of the plant of 1300019 around its own place.
    pub plant: Option<[f64; 4]>,
    pub aerial: Option<Air>,
    /// cut_first: a check orders and cuts what it searches for before it asks its box.
    pub cut_first: bool,
    /// search_all: a skill or chain with a search of its own looks through all living enemies.
    pub search_all: bool,
    /// flight: a projectile without a throw state is at its target at once, some boxes strike on their way.
    pub flight: bool,
    /// fly_hate: minions that fly go for who is far away, and more so for these members.
    pub fly_hate: Option<Vec<bool>>,
    /// servants: cannon and plant outlive their caster, the plant has no crit, the statue that of the bond, too, and strikes from its place.
    pub servants: bool,
}
/// aerial: a harpy in the air is reached by some actions only, and flying members by some minions only.
pub struct Air {
    /// _isAerialHit by member: normal, enhanced, skill, chain. That of the action, and that of a search of its own.
    pub act: Vec<[bool; 4]>,
    pub search: Vec<[bool; 4]>,
    pub flies: Vec<bool>,
    /// Seconds: the flight, the way down, the rest, from 2.5 m to the height where all reach it, from the birth to that height.
    pub fly: f64,
    pub sink: f64,
    pub ground: f64,
    pub high: f64,
    pub rise_low: f64,
    /// The four parts of a round.
    pub parts: [Dec; 4],
}
/// far_adds: minions that shoot reach `double` as far and keep the part `free` of it. The right edge of the battle area is
/// looked at `every` so many seconds. Who is outside walks in first, `into` metres per second.
#[derive(Clone, Copy)]
pub struct Far {
    pub double: f64,
    pub free: f64,
    pub into: f64,
    pub every: Dec,
    /// Seconds a harpy rises after its birth.
    pub rise: f64,
}
/// hate_first: an action begins only when the enemy with the highest threat is in its range.
pub struct Steps {
    /// Metres per second, seconds per step, metres behind the usual place, mean seconds between two walks, metres past the foremost enemy.
    pub speed: f64,
    pub step: f64,
    pub left: f64,
    pub pause: f64,
    pub line: f64,
    /// hate_walk: it walks there. Otherwise only `far` ones (they fly) and marksmen wait.
    pub walk: bool,
    pub far: Vec<bool>,
    /// fc_place.START_RATIO and RIGHT_EDGE.
    pub start: f64,
    pub edge: f64,
    /// By member: the range of a normal attack, an enhanced one and the skill, and whether that action cannot choose a flying enemy.
    pub member: Vec<[(Option<Range>, bool); 3]>,
}
/// main_rules.py: the new rules of the main patterns. Not in the boss tab.
pub struct Main {
    /// By pattern: minions on the field at the start, with their places.
    pub group: HashMap<String, Vec<(i64, (f64, f64))>>,
    pub late: Late,
    /// Mana for a kill by enemy, in thousandths. None without Scenario.kill_mana.
    pub drop: Option<HashMap<i64, i64>>,
    /// BurnHeart of 연옥 and when the burning members are counted, seconds after the begin of line 1.
    pub heart: Option<(Heart, Vec<Dec>)>,
    pub add_seat: bool,
    pub walk: Option<Walk>,
}
fn late(v: &Val) -> Res<Late> {
    Ok(match v.s()? {
        "" => Late::Off,
        "minions" => Late::Minions,
        "carry" => Late::Carry,
        "full" => Late::Full,
        x => return Err(format!("unsupported: late_death {x}")),
    })
}
fn walk(x: &Val) -> Res<Walk> {
    let n = |k: usize| x.at(k)?.f();
    Ok(Walk {
        every: x.at(0)?.d()?,
        edge: n(1)?,
        fall: n(2)?,
        gain: [n(3)?, n(4)?, n(5)?, n(6)?],
        moves: x.at(7)?.map(|m| {
            m.opt(|m| {
                let n = |k: usize| m.at(k)?.f();
                Ok(Dash { wait: m.at(0)?.d()?, near: n(1)?, side: n(2)?, speed: n(3)?, stay: n(4)? })
            })
        })?,
    })
}
fn heart(x: &Val) -> Res<Heart> {
    Ok(Heart { count: x.at(0)?.d()?, absorb: x.at(1)?.d()?, delay: x.at(2)?.d()?, base: x.at(3)?.i()? })
}
fn places(v: &Val) -> Res<Vec<(i64, (f64, f64))>> {
    v.map(|x| Ok((x.at(0)?.i()?, (x.at(1)?.f()?, x.at(2)?.f()?))))
}
impl Rules {
    fn new(v: &Val) -> Res<Rules> {
        let on = |k: usize, j: usize| v.at(k)?.at(j)?.b();
        Ok(Rules {
            safe: [on(0, 0)?, on(0, 1)?, on(0, 2)?],
            crest: v.at(6)?.i()?,
            burn: v.at(7)?.opt(|x| x.map(|p| p.i()))?,
            foes: FoeRules {
                stone: on(8, 0)?,
                weaken: on(8, 1)?,
                frozen: on(8, 2)?,
                loss: on(8, 3)?,
                star: on(8, 4)?,
                hp_link: on(8, 5)?,
                statue: on(8, 6)?,
                taunt: on(8, 7)?,
            },
            one_crit: on(1, 0)?,
            by_seat: on(1, 1)?,
            side: if on(1, 2)? { 0.5 } else { 1.0 },
            heal_atk: v.at(2)?.b()?,
            bond: v.at(3)?.map(two)?,
            main: v.at(4)?.opt(|x| {
                Ok(Main {
                    group: x.at(0)?.map(|p| Ok((p.at(0)?.s()?.to_string(), places(p.at(1)?)?)))?.into_iter().collect(),
                    late: late(x.at(1)?)?,
                    drop: x.at(2)?.opt(|x| Ok(x.map(two)?.into_iter().collect()))?,
                    heart: x.at(3)?.opt(|x| Ok((heart(x.at(0)?)?, x.at(1)?.map(|t| t.d())?)))?,
                    add_seat: x.at(4)?.b()?,
                    walk: x.at(5)?.opt(walk)?,
                })
            })?,
            aim: AimRules {
                clip_box: on(5, 0)?,
                ally_box: on(5, 1)?,
                far: v.at(5)?.at(2)?.opt(|x| Ok(Far { double: x.at(0)?.f()?, free: x.at(1)?.f()?, into: x.at(3)?.f()?, every: x.at(4)?.d()?, rise: x.at(5)?.f()? }))?,
                edge: v.at(5)?.at(16)?.f()?,
                cut_first: on(5, 17)?,
                search_all: on(5, 18)?,
                flight: on(5, 19)?,
                fly_hate: v.at(5)?.at(20)?.opt(|x| x.map(|b| b.b()))?,
                servants: on(5, 21)?,
                late_branch: on(5, 3)?,
                near_once: on(5, 4)?,
                near_speed: v.at(5)?.at(14)?.f()?,
                hate: v.at(5)?.at(5)?.opt(|x| Ok((x.at(0)?.f()?, x.at(1)?.f()?)))?,
                newborn: on(5, 6)?,
                last_two: on(5, 7)?,
                heal_reach: v.at(5)?.at(8)?.f()?,
                sniper: on(5, 9)?,
                flyer: v.at(5)?.at(10)?.opt(|x| x.map(|b| b.b()))?,
                add_heal: v.at(5)?.at(12)?.opt(|x| Ok((x.at(0)?.f()?, x.at(1)?.f()?)))?,
                plant: v.at(5)?.at(13)?.opt(arr)?,
                aerial: v.at(5)?.at(15)?.opt(|x| {
                    let four = |v: &Val| v.map(|m| Ok([m.at(0)?.b()?, m.at(1)?.b()?, m.at(2)?.b()?, m.at(3)?.b()?]));
                    let [fly, sink, ground, high, rise_low] = arr(x.at(2)?)?;
                    Ok(Air {
                        search: four(x.at(0)?)?,
                        act: four(x.at(4)?)?,
                        flies: x.at(1)?.map(|b| b.b())?,
                        fly, sink, ground, high, rise_low,
                        parts: [x.at(3)?.at(0)?.d()?, x.at(3)?.at(1)?.d()?, x.at(3)?.at(2)?.d()?, x.at(3)?.at(3)?.d()?],
                    })
                })?,
                hate_first: v.at(5)?.at(11)?.opt(|x| {
                    let n = |k: usize| x.at(k)?.f();
                    Ok(Steps {
                        speed: n(0)?,
                        step: n(1)?,
                        left: n(2)?,
                        start: n(3)?,
                        edge: n(4)?,
                        pause: n(6)?,
                        line: n(7)?,
                        walk: x.at(8)?.b()?,
                        far: x.at(9)?.map(|b| b.b())?,
                        member: x.at(5)?.map(|m| {
                            let one = |k: usize| Ok::<_, String>((m.at(k)?.at(0)?.opt(range)?, m.at(k)?.at(1)?.b()?));
                            Ok([one(0)?, one(1)?, one(2)?])
                        })?,
                    })
                })?,
            },
        })
    }
}
pub struct Tab {
    /// The pattern the card is bound to.
    pub index: usize,
    pub pattern: Pattern,
    pub foes: HashMap<i64, Foe>,
    pub raiders: HashMap<i64, Raider>,
    pub adds: HashMap<i64, AddRow>,
    pub traits: i64,
    pub element: Element,
    pub level: Vec<Level>,
    pub line: i64,
    pub assault: i64,
    pub last: i64,
    pub faith: usize,
    pub soul: i64,
    pub breath_ice: i64,
    pub member_ep: i64,
    pub frozen: i64,
    pub crit: i64,
    pub crit_damage: i64,
    pub satiety_crit: i64,
    pub satiety_interval: i64,
    pub absorb_taken: i64,
    pub absorb_crit: i64,
    pub absorb_crit_damage: i64,
    pub entry_cut: (usize, i64, Dec),
    pub entry_fire: i64,
    pub entry_resonance: i64,
    pub entry_burn: Option<(i64, i64)>,
    pub orbs: (i64, Dec, Dec),
    pub barrier: Option<Barrier>,
    pub heart: Option<Heart>,
    pub dread: Option<Verdict>,
    pub sinner: Option<Verdict>,
    pub fanatic: Option<Verdict>,
    /// Time, real length and planned length of the motion without adds.
    pub grace: Option<(Dec, Dec, Dec)>,
    /// Time, code, per mille, seconds.
    pub appeal: Option<(Dec, usize, i64, Dec)>,
    /// Time, per mille per add, seconds.
    pub stardust: Option<(Dec, i64, Dec)>,
    /// Time, per mille of HP, more per burning member, crests.
    pub cure: Option<(Dec, i64, i64, i64)>,
    /// Per mille, seconds.
    pub stars: Option<(i64, Dec)>,
    pub shower: Option<(i64, Dec)>,
    /// Per cent of max HP per stack, seconds.
    pub beta: Option<(i64, Dec)>,
    /// Seconds, per mille of HP, layers.
    pub hibernation: (Dec, i64, i64),
    pub statue: Option<Statue>,
    pub trap: Option<Trap>,
    /// Assault, then line 3: first pass and loop.
    pub lists: [[Vec<Row>; 2]; 2],
    pub picks: Vec<Vec<Row>>,
    pub hand: Hand,
    /// Minions on the field at the start, with their places.
    pub group: Vec<(i64, (f64, f64))>,
    pub growth: Option<Growth>,
    pub walk: Option<Walk>,
    pub late: Late,
    pub jam: Option<Jam>,
}
/// Scenario.jam (jam.py): charm, loss, petrification and paralysis act on the boss and its minions.
pub struct Jam {
    /// Skills of the boss that charm or loss can take away.
    pub skills: Vec<String>,
    /// Per mille while charmed.
    pub charm: i64,
}
/// Scenario.late_death: what waits for the end of a force chain that is running.
#[derive(Clone, Copy, PartialEq, Eq, Default)]
pub enum Late {
    #[default]
    Off,
    /// The death of minions.
    Minions,
    /// Also the end of line 1. What went beyond is taken off the next line.
    Carry,
    /// The same, and what went beyond is lost.
    Full,
}
fn element(v: &Val) -> Res<Element> {
    v.map(|x| Ok((x.at(0)?.b()?, x.at(1)?.f()?)))?.try_into().map_err(|_| "element table".to_string())
}
fn row(v: &Val, raid: &Raid, picks: &mut Vec<Vec<Row>>) -> Res<Row> {
    let find = |k: usize| {
        let s = v.at(k)?.s()?;
        raid.acts.iter().position(|a| a.name == s).ok_or(format!("enemy action {s}"))
    };
    let at = |k: usize| v.at(k)?.d();
    Ok(match v.at(0)?.s()? {
        "skill" => Row::Skill(find(1)?, at(2)?),
        "unless_adds" => Row::Unless(find(1)?, at(2)?, v.at(3)?.u()?),
        "pose" => Row::Pose(at(1)?),
        "wait" => Row::Wait(at(1)?),
        "move" => Row::Walk(at(1)?, v.at(2)?.f()?, v.at(3)?.f()?),
        "charge" => Row::Charge(at(1)?),
        "assault_skill" => Row::Strike,
        "summon" => Row::Summon(
            v.at(1)?.i()?,
            match v.at(2)?.s()? {
                "direct" => 0,
                "skill" => 1,
                k => return Err(format!("unsupported: summon {k}")),
            },
            v.at(3)?.opt(|x| x.i())?,
            v.at(4)?.b()?,
            v.at(5)?.opt(|x| x.d())?,
        ),
        "pause_normal" => Row::Hush(at(1)?),
        "resume_normal" => Row::Resume,
        "nightmare" => Row::Nightmare(v.at(1)?.i()?),
        "hibernate" => Row::Hibernate(at(1)?),
        "faith" => Row::Faith,
        "appeal" => Row::Appeal(v.at(1)?.b()?),
        "predation" => Row::Predation(at(1)?),
        "burn" => Row::Burn(at(1)?),
        "resonate" => Row::Resonate(v.at(1)?.i()?, at(2)?),
        "pulse" => Row::Pulse(at(1)?),
        "meteor" => Row::Meteor(v.at(1)?.b()?),
        "absorb" => Row::Absorb(at(1)?),
        "pick" => {
            let list = v.at(1)?.map(|x| row(x, raid, &mut vec![]))?;
            if list.is_empty() || list.iter().any(|x| matches!(x, Row::Pick(_))) {
                return Err("unsupported: nested choice of steps".into());
            }
            picks.push(list);
            Row::Pick(picks.len() - 1)
        }
        k => return Err(format!("unsupported: step {k}")),
    })
}
fn verdict(v: &Val) -> Res<Verdict> {
    let x = Verdict {
        at: v.at(0)?.d()?,
        charge: v.at(1)?.i()?,
        targets: v.at(2)?.i()?,
        value: ints(v.at(3)?)?,
        seconds: v.at(4)?.map(|t| t.d())?,
    };
    if x.value.len() != 6 || x.seconds.len() != 6 {
        return Err("values by faith".into());
    }
    Ok(x)
}
impl Tab {
    fn new(v: &Val, r: &mut Rd) -> Res<Tab> {
        let p = v.at(1)?;
        let raid = raid(v.at(2)?, p.at(0)?.s()?)?;
        let mut picks = vec![];
        let mut list = |k: usize| v.at(12)?.at(k)?.map(|x| row(x, &raid, &mut picks));
        let lists = [[list(0)?, list(1)?], [list(2)?, list(3)?]];
        let n = |k: usize| v.at(8)?.at(k)?.i();
        let entry = v.at(9)?;
        let orbs = v.at(10)?;
        let part = |k: usize| v.at(11)?.at(k);
        let level = v.at(6)?.map(|x| {
            Ok(Level { attack: x.at(0)?.i()?, defense: x.at(1)?.i()?, every: x.at(2)?.f()?, every_text: x.at(3)?.d()? })
        })?;
        if level.len() != 4 {
            return Err("stages".into());
        }
        let mut code = |v: &Val| -> Res<usize> {
            let k = v.i()?;
            if ![52, 54, 56].contains(&k) {
                return Err(format!("unsupported: damage cut {k}"));
            }
            r.code(v)
        };
        Ok(Tab {
            index: v.at(0)?.u()?,
            foes: v.at(3)?.map(foe)?.into_iter().collect(),
            raiders: v.at(4)?.map(|x| raider(x.at(1)?))?.into_iter().collect(),
            adds: v.at(4)?.map(|x| {
                let a = AddRow {
                    nums: x.at(2)?.map(|r| {
                        let n = |k: usize| r.at(k)?.i();
                        Ok(AddNums { hp: n(0)?, attack: n(1)?, defense: n(2)?, crit: n(3)?, crit_damage: n(4)?, combo: n(5)? })
                    })?,
                    ep: six(x.at(3)?)?,
                    traits: x.at(4)?.i()?,
                    element: element(x.at(5)?)?,
                    drop: x.at(6)?.i()?,
                };
                Ok((x.at(0)?.i()?, a))
            })?.into_iter().collect(),
            traits: v.at(5)?.at(0)?.i()?,
            element: element(v.at(5)?.at(1)?)?,
            level,
            line: v.at(7)?.at(0)?.i()?,
            assault: v.at(7)?.at(1)?.i()?,
            last: v.at(7)?.at(2)?.i()?,
            group: places(v.at(14)?)?,
            growth: v.at(15)?.opt(|x| Ok(Growth { cmd: x.at(0)?.i()?, resonance: x.at(1)?.b()?, levels: x.at(2)?.u()? }))?,
            walk: v.at(16)?.opt(walk)?,
            jam: v.at(18)?.opt(|x| Ok(Jam { skills: x.at(0)?.map(|s| Ok(s.s()?.to_string()))?, charm: x.at(1)?.i()? }))?,
            late: late(v.at(17)?)?,
            hand: match v.at(13)?.at(0)?.s()? {
                "" => Hand::Card,
                "save" => two(v.at(13)?.at(1)?).map(|(part, full)| Hand::Save(part, full))?,
                "auto" => Hand::Auto,
                x => return Err(format!("unsupported: hand {x}")),
            },
            faith: n(0)? as usize,
            soul: n(1)?,
            breath_ice: n(2)?,
            member_ep: n(3)?,
            frozen: n(4)?,
            crit: n(5)?,
            crit_damage: n(6)?,
            satiety_crit: n(7)?,
            satiety_interval: n(8)?,
            absorb_taken: n(9)?,
            absorb_crit: n(10)?,
            absorb_crit_damage: n(11)?,
            entry_cut: if entry.at(1)?.i()? == 0 { (0, 0, Dec::ZERO) } else { (code(entry.at(0)?)?, entry.at(1)?.i()?, entry.at(2)?.d()?) },
            entry_fire: entry.at(3)?.i()?,
            entry_resonance: entry.at(4)?.i()?,
            entry_burn: entry.at(5)?.opt(two)?,
            orbs: (orbs.at(0)?.i()?, orbs.at(1)?.d()?, orbs.at(2)?.d()?),
            barrier: part(0)?.opt(|x| {
                Ok(Barrier {
                    hp: x.at(0)?.i()?,
                    seconds: x.at(1)?.d()?,
                    down: x.at(2)?.d()?,
                    length: x.at(3)?.d()?,
                    resonance: x.at(4)?.i()?,
                    max_hp: x.at(5)?.i()?,
                })
            })?,
            heart: part(1)?.opt(heart)?,
            dread: part(2)?.opt(verdict)?,
            sinner: part(3)?.opt(verdict)?,
            fanatic: part(4)?.opt(verdict)?,
            grace: part(5)?.opt(|x| Ok((x.at(0)?.d()?, x.at(1)?.d()?, x.at(2)?.d()?)))?,
            appeal: part(6)?.opt(|x| Ok((x.at(0)?.d()?, code(x.at(1)?)?, x.at(2)?.i()?, x.at(3)?.d()?)))?,
            stardust: part(7)?.opt(|x| Ok((x.at(0)?.d()?, x.at(1)?.i()?, x.at(2)?.d()?)))?,
            cure: part(8)?.opt(|x| Ok((x.at(0)?.d()?, x.at(1)?.i()?, x.at(2)?.i()?, x.at(3)?.i()?)))?,
            stars: part(9)?.opt(|x| Ok((x.at(0)?.i()?, x.at(1)?.d()?)))?,
            shower: part(10)?.opt(|x| Ok((x.at(0)?.i()?, x.at(1)?.d()?)))?,
            beta: part(11)?.opt(|x| Ok((x.at(0)?.i()?, x.at(1)?.d()?)))?,
            hibernation: { let x = part(12)?; (x.at(0)?.d()?, x.at(1)?.i()?, x.at(2)?.i()?) },
            statue: part(13)?.opt(|x| Ok(Statue { power: x.at(0)?.f()?, ratio: x.at(1)?.f()?, every: x.at(2)?.d()?, spread: x.at(3)?.f()? }))?,
            trap: part(14)?.opt(|x| Ok(Trap { chance: x.at(0)?.i()?, seconds: x.at(1)?.d()?, repair: x.at(2)?.d()?, ready: x.at(3)?.d()? }))?,
            lists,
            picks,
            pattern: pattern(p, Some(raid))?,
        })
    }
}

impl Ctx {
    pub fn new(v: &Val) -> Res<Ctx> {
        if v.at(0)?.i()? != 1 {
            return Err("export format".into());
        }
        let p = v.at(1)?;
        let pol = Policy {
            higher: ints(p.at(0)?)?,
            additive: ints(p.at(1)?)?,
            unique: ints(p.at(2)?)?,
            debuffs: ints(p.at(3)?)?,
            strategy: p.at(4)?.map(|x| Ok((x.at(0)?.i()?, x.at(1)?.i()?)))?,
        };
        let patterns = v.at(2)?.map(|x| {
            let name = x.at(0)?.s()?;
            let r = v.at(13)?.opt(|r| {
                let row = r.at(0)?.l()?.iter().find(|p| p.at(0).and_then(|n| n.s()).is_ok_and(|n| n == name));
                raid(row.ok_or("enemy script")?.at(1)?, name)
            })?;
            pattern(x, r)
        })?;
        let foes = v.at(3)?.map(foe)?.into_iter().collect();
        let mut names = Names::default();
        for c in BASE {
            names.code(&[*c], &pol);
        }
        let w = v.at(11)?;
        Ok(Ctx {
            names: Mutex::new(names),
            pol,
            patterns,
            foes,
            set: v.at(4)?.map(pair)?,
            summon: v.at(5)?.map(pair)?,
            faith: ints(v.at(6)?)?,
            meteor: ints(v.at(7)?)?,
            shower: ints(v.at(8)?)?,
            scan: arr(v.at(9)?)?,
            impact: arr(v.at(10)?)?,
            chain_wait: w.at(0)?.d()?,
            last_wait: w.at(1)?.d()?,
            raiders: v.at(13)?.opt(|r| r.at(1)?.map(raider))?.unwrap_or_default().into_iter().collect(),
            loss: v.at(13)?.opt(|r| ints(r.at(2)?)?.try_into().map_err(|_| "enemy losses".to_string()))?.unwrap_or_default(),
            blessing: v.at(13)?.opt(|r| r.at(3)?.map(two))?.unwrap_or_default(),
        })
    }
}

#[derive(Clone, Copy)]
pub enum Cond {
    Crit,
    Stack(usize, i64, bool),
    Lane(u8, bool),
    Spend(usize, i64, bool),
    Held(usize, i64, bool),
}

pub struct Tgt {
    pub mode: i64,
    pub side: i64,
    pub count: usize,
    pub row: i64,
    pub self_ok: bool,
    pub assist: bool,
    pub element: i64,
    pub weapon: i64,
    pub q: i64,
    pub option: i64,
    pub order: Order,
    pub filter: Vec<usize>,
}

#[derive(Clone, Copy)]
pub struct Buff {
    pub code: usize,
    pub v: i64,
    pub dur: Dec,
    pub limit: i64,
}

pub struct SummonSpec {
    pub life: Dec,
    pub ratio: i64,
    pub off: (f64, f64),
    /// owner repr, first hit, step, rate
    pub hits: Option<(Box<str>, Dec, Dec, f64)>,
    /// first fire, step, speed, delay, damage
    pub shot: Option<(Dec, Dec, Dec, Dec, f64)>,
    /// targetOffset of the clip that threw the seed.
    pub aim: (f64, f64),
    /// A second body of the caster (foes.py).
    pub mirror: bool,
}

/// mode, dx, width, depth and the anchor flag of a hit box.
pub type HitBox = ([f64; 4], bool);

pub enum Do {
    Check(Option<HitBox>),
    Fire { delay: Dec, time: bool, amount: Dec, missing: Option<(f64, f64, Box<str>)>, count: i64, spacing: f64, fly: Fly },
    Damage { raw: f64, raw_d: Dec, enhance: Vec<(i64, f64)>, drain: i64, split: bool },
    Linked { base: i64, step: i64, code: usize },
    Buff(Buff),
    Heal(Heal),
    Status { k: i64, base: i64, dur: Dec },
    Dot { code: usize, v: i64, span: Dec, period: Dec },
    Barrier { damage: i64, barrier: i64, dur: Dec },
    Gauge(i64),
    Mana(Dec),
    Cancel(usize),
    Revive(i64),
    /// Ailment to end, 0 = all.
    Cleanse(i64),
    Mining,
    Share { base: i64, mult: i64, code: usize },
    Summon(SummonSpec),
}
#[derive(Clone, Copy)]
pub struct Heal {
    pub kind: i64,
    pub source: i64,
    pub rate: f64,
    pub cap: i64,
    pub fixed: i64,
}

/// Names of one effect source as they appear in keys.
pub struct Tag {
    pub id: u32,
    pub owner: Box<str>,
    pub owner_r: Box<str>,
    pub key_r: Box<str>,
    pub once: bool,
    pub noncumul: bool,
}

pub struct Op {
    pub kind: Box<str>,
    pub tag: Tag,
    pub off: Dec,
    pub cond: Vec<Cond>,
    pub tgt: Tgt,
    pub what: Do,
    pub kids: Vec<Op>,
    /// skill_plan.late_costs of a projectile with a branch on stacks inside it. None = no such branch.
    pub late: Option<Vec<(usize, i64)>>,
    /// Its clip has a value of its own: it reaches those in the air.
    pub airy: bool,
}

/// clip_dispatch.flying_clips: thrown, at its target at once, or a box that strikes on its way.
#[derive(PartialEq)]
pub enum Fly {
    Thrown,
    Still,
    /// once: the first contact is the only one, else each body once. kids: the children that fly with the box, the first check among them is the box.
    Sweep {
        once: bool,
        kids: Vec<usize>,
    },
}
#[derive(PartialEq)]
pub struct Branch {
    pub steps: Vec<u8>,
    pub limit: i64,
    pub code: usize,
    pub cost: i64,
    pub fallback_n: bool,
    /// kind, code, amount, threshold
    pub cond: Option<[i64; 4]>,
    pub cond_code: usize,
    interval: Option<String>,
}
#[derive(Clone, Copy, PartialEq)]
pub enum Mode {
    None,
    Always,
    Once,
}
pub struct Plan {
    pub mode: Mode,
    pub source: bool,
    pub duration: Dec,
    pub special_duration: Dec,
    pub interval: Option<Dec>,
    pub special_interval: Option<Dec>,
    pub wait: Dec,
    pub combo: [i64; 3],
    /// 0 = default, then the choices.
    pub branches: Vec<Branch>,
    /// First branch with equal content. Python compares branches by value.
    pub canon: Vec<usize>,
    pub has_context: bool,
    pub has_special: bool,
    pub healer: bool,
    pub context: String,
    pub special: String,
}

pub struct Skill {
    pub context: String,
    pub prep: Dec,
    pub body: Dec,
    pub search: Option<Op>,
    pub roots: Vec<Op>,
    pub costs: Vec<(usize, i64)>,
    pub requires_empty: bool,
    /// It looks for an enemy and only for enemies (skill_runtime.wants_enemy).
    pub wants: bool,
}

#[derive(Clone, Copy)]
pub enum Test {
    HasBuff(usize, i64),
    HpLe(i64),
    HpGe(i64),
    TargetHpGe(i64),
    Row(i64),
    Element(i64),
}
#[derive(Clone, Copy)]
pub enum Scale {
    One,
    Stack(usize),
    Party { include: bool, limited: bool, cap: i64 },
    /// AbilityHpLinkedBuff: HP per mille from and to, value there.
    Hp(f64, f64, f64, f64),
}
#[derive(Clone)]
pub enum Dst {
    None,
    Own,
    Recipient,
    Assigned,
    Enemy(Vec<usize>),
    Friends { ex: bool, row: i64, element: i64, union: i64 },
}
#[derive(Clone)]
pub enum Give {
    Value(usize, i64),
    Mana(Dec),
    Charge(i64),
    Rule(usize, Vec<i64>),
}
pub struct Node {
    pub key_r: Box<str>,
    pub effect: i64,
    pub p: i64,
    pub dst: Dst,
    pub outs: Vec<Give>,
    pub scale: Scale,
    pub cond: Vec<Test>,
    pub period: i64,
    pub duration: i64,
    pub built_in: bool,
}

#[derive(Clone, Copy, PartialEq, Eq, Debug)]
#[repr(u8)]
pub enum Topic {
    GiveDamage,
    NormalAttackCount,
    ReceiveBuff,
    ReceiveBuffFromOtherAlly,
    SpendBuff,
    Critical,
    GiveRecovery,
    ReceiveRecovery,
    ReceiveDamage,
    BelowHp,
    DestroyEnemy,
    AttackContinuous,
    OreMining,
    Duration,
    Revived,
    ServantSummonExist,
    ReceiveBuffExceptAbility,
    // party-wide below (subscriptions.OWNER_TOPICS above)
    ReceiveBuffAlly,
    ReceiveBuffOtherAlly,
    OtherAllyActivateActionSkill,
    ActivateForceChainAssignedOnlyOnStart,
    AllyReceiveAbnormal,
    DeadEnemy,
    ActivateForceChain,
    AllySpendBuff,
    StartBattle,
}
pub const NTOPIC: usize = 26;
pub const TOPICS: [(&str, Topic); NTOPIC] = {
    use Topic::*;
    [
        ("GiveDamage", GiveDamage),
        ("NormalAttackCount", NormalAttackCount),
        ("ReceiveBuff", ReceiveBuff),
        ("ReceiveBuffFromOtherAlly", ReceiveBuffFromOtherAlly),
        ("SpendBuff", SpendBuff),
        ("Critical", Critical),
        ("GiveRecovery", GiveRecovery),
        ("ReceiveRecovery", ReceiveRecovery),
        ("ReceiveDamage", ReceiveDamage),
        ("BelowHp", BelowHp),
        ("DestroyEnemy", DestroyEnemy),
        ("AttackContinuous", AttackContinuous),
        ("OreMining", OreMining),
        ("Duration", Duration),
        ("Revived", Revived),
        ("ServantSummonExist", ServantSummonExist),
        ("ReceiveBuffExceptAbility", ReceiveBuffExceptAbility),
        ("ReceiveBuffAlly", ReceiveBuffAlly),
        ("ReceiveBuffOtherAlly", ReceiveBuffOtherAlly),
        ("OtherAllyActivateActionSkill", OtherAllyActivateActionSkill),
        ("ActivateForceChainAssignedOnlyOnStart", ActivateForceChainAssignedOnlyOnStart),
        ("AllyReceiveAbnormal", AllyReceiveAbnormal),
        ("DeadEnemy", DeadEnemy),
        ("ActivateForceChain", ActivateForceChain),
        ("AllySpendBuff", AllySpendBuff),
        ("StartBattle", StartBattle),
    ]
};
impl Topic {
    pub fn owned(self) -> bool {
        (self as u8) <= Topic::ReceiveBuffExceptAbility as u8
    }
    pub fn name(self) -> &'static str {
        TOPICS[self as usize].0
    }
}

pub struct Gate {
    pub limit: Option<i64>,
    pub costs: Vec<(usize, i64)>,
    pub every: i64,
    pub random: usize,
    pub search: i64,
    pub action_skill: bool,
    pub chain_skill: bool,
    pub include_self: bool,
    pub buff_type: Option<usize>,
    pub stack_count: i64,
    pub abnormal: i64,
    pub exclude_self: bool,
    pub threshold: i64,
    pub exclude: Vec<i64>,
    pub specify: bool,
    pub critical_only: bool,
    pub hp_threshold: i64,
    pub skill_flag: i64,
    pub ms: i64,
    pub linked: Option<usize>,
}
#[derive(Clone, Copy)]
pub struct Append {
    pub delay: Dec,
    pub rate: f64,
    pub order: i64,
    pub count: usize,
    pub width: f64,
    pub depth: f64,
}
pub enum Out {
    Append(Append),
    Charge(i64),
    Revive(i64, Dec),
    Heal(Heal),
    Buff(Buff),
}
pub struct Listener {
    pub topic: Topic,
    pub append: bool,
    pub revive: bool,
    pub tag: Tag,
    pub effect: i64,
    pub p: i64,
    pub g: Gate,
    pub dst: Dst,
    pub outs: Vec<Out>,
}

pub struct Profile {
    pub id: i64,
    pub atk: i64,
    pub defence: i64,
    pub hp: i64,
    pub crit: i64,
    pub crit_damage: i64,
    pub dodge: i64,
    pub element: i64,
    pub row: i64,
    pub weapon: i64,
    pub union: i64,
    pub gauge: Option<i64>,
    pub chain: [bool; 3],
    pub plan: Plan,
    pub normal: Vec<Op>,
    pub special: Vec<Op>,
    pub skill: [Option<Skill>; 2],
    pub nodes: Vec<Node>,
    pub subs: Vec<Listener>,
    /// Hit rule and reach for modes 0, 48, 20, 30.
    pub rules: [(Option<HitBox>, f64); 4],
}

struct Rd<'a> {
    n: &'a mut Names,
    pol: &'a Policy,
}

fn boxed(v: &Val) -> Res<HitBox> {
    let a = v.l()?.iter().take(4).map(|x| x.f()).collect::<Res<Vec<_>>>()?;
    Ok((a.try_into().map_err(|_| "box".to_string())?, v.at(4)?.b()?))
}
fn heal(x: &Val, k: usize) -> Res<Heal> {
    Ok(Heal {
        kind: x.at(k)?.i()?,
        source: x.at(k + 1)?.i()?,
        rate: x.at(k + 2)?.f()?,
        cap: x.at(k + 3)?.i()?,
        fixed: x.at(k + 4)?.i()?,
    })
}

impl Rd<'_> {
    fn code(&mut self, v: &Val) -> Res<usize> {
        Ok(self.n.code(&[v.i()?], self.pol))
    }
    fn code_t(&mut self, v: &Val) -> Res<usize> {
        let k = ints(v)?;
        if k.is_empty() {
            return Err("channel code".into());
        }
        Ok(self.n.code(&k, self.pol))
    }
    fn tag(&mut self, owner: &Val, owner_r: &Val, key: &Val, once: bool, noncumul: bool) -> Res<Tag> {
        Ok(Tag {
            id: self.n.owner(owner.s()?),
            owner: owner.s()?.into(),
            owner_r: owner_r.s()?.into(),
            key_r: key.s()?.into(),
            once,
            noncumul,
        })
    }
    fn tgt(&mut self, v: &Val) -> Res<Tgt> {
        if v.none() {
            // A mining signal has no target clip and never selects one.
            return Ok(Tgt {
                mode: 4,
                side: 3,
                count: 0,
                row: 0,
                self_ok: true,
                assist: true,
                element: -1,
                weapon: -1,
                q: 100,
                option: 0,
                order: Order::Other,
                filter: vec![],
            });
        }
        let n = |k: usize| v.at(k)?.i();
        Ok(Tgt {
            mode: n(0)?,
            side: n(1)?,
            count: v.at(2)?.u()?,
            row: n(3)?,
            self_ok: n(4)? != 0,
            assist: n(5)? != 0,
            element: n(6)?,
            weapon: n(7)?,
            q: n(8)?,
            option: n(9)?,
            order: order(v.at(10)?.s()?),
            filter: v.at(11)?.map(|c| self.code(c))?,
        })
    }
    fn buff(&mut self, x: &Val, k: usize) -> Res<Buff> {
        Ok(Buff { code: self.code(x.at(k)?)?, v: x.at(k + 1)?.i()?, dur: x.at(k + 2)?.d()?, limit: x.at(k + 3)?.i()? })
    }
    fn op(&mut self, v: &Val) -> Res<Op> {
        let kind = v.at(0)?.s()?;
        let x = v.at(7)?;
        let what = match kind {
            "검사" => Do::Check(x.opt(boxed)?),
            "발사" => Do::Fire {
                time: x.at(0)?.b()?,
                delay: x.at(1)?.d()?,
                amount: x.at(2)?.d()?,
                missing: x.at(3)?.opt(|m| Ok((m.at(0)?.f()?, m.at(1)?.f()?, m.at(2)?.s()?.into())))?,
                count: x.at(4)?.i()?,
                spacing: x.at(5)?.f()?,
                fly: match x.at(6)?.i()? {
                    0 => Fly::Thrown,
                    1 => Fly::Still,
                    k => Fly::Sweep { once: k == 2, kids: x.at(7)?.map(|e| Ok(e.i()? as usize))? },
                },
            },
            "피해" | "피해(흡수)" | "피해(분산)" => Do::Damage {
                raw: x.at(0)?.f()?,
                raw_d: x.at(1)?.d()?,
                enhance: x.at(2)?.map(|e| Ok((e.at(0)?.i()?, e.at(1)?.f()?)))?,
                drain: x.at(3)?.i()?,
                split: kind == "피해(분산)",
            },
            "피해(스택연동)" => Do::Linked { base: x.at(0)?.i()?, step: x.at(1)?.i()?, code: self.code(x.at(2)?)? },
            "부여" | "일회부여" => Do::Buff(self.buff(x, 0)?),
            "회복" => Do::Heal(heal(x, 0)?),
            "상태이상" => Do::Status { k: x.at(0)?.i()?, base: x.at(1)?.i()?, dur: x.at(2)?.d()? },
            "DoT" => Do::Dot { code: self.code(x.at(0)?)?, v: x.at(1)?.i()?, span: x.at(2)?.d()?, period: x.at(3)?.d()? },
            "배리어" => Do::Barrier { damage: x.at(0)?.i()?, barrier: x.at(1)?.i()?, dur: x.at(2)?.d()? },
            "충전(게이지)" => Do::Gauge(x.at(0)?.i()?),
            "충전(마나)" => Do::Mana(x.at(0)?.d()?),
            "해제" => Do::Cancel(self.code(x.at(0)?)?),
            "부활" => Do::Revive(x.at(0)?.i()?),
            "상태이상해제" => Do::Cleanse(x.at(0)?.i()?),
            "채굴신호" => Do::Mining,
            "문장분배" => Do::Share { base: x.at(0)?.i()?, mult: x.at(1)?.i()?, code: self.code(x.at(2)?)? },
            "소환" => Do::Summon(SummonSpec {
                life: x.at(0)?.d()?,
                ratio: x.at(1)?.i()?,
                off: pair(x.at(2)?)?,
                hits: x.at(3)?.opt(|h| Ok((h.at(1)?.s()?.into(), h.at(2)?.d()?, h.at(3)?.d()?, h.at(4)?.f()?)))?,
                shot: x.at(4)?.opt(|h| Ok((h.at(0)?.d()?, h.at(1)?.d()?, h.at(2)?.d()?, h.at(3)?.d()?, h.at(4)?.f()?)))?,
                aim: pair(x.at(5)?)?,
                mirror: x.at(6)?.b()?,
            }),
            _ => return Err(format!("unsupported: operation {kind}")),
        };
        let cond = v.at(5)?.map(|c| {
            let (n, want) = (c.at(2)?.i()?, c.at(3)?.b()?);
            Ok(match c.at(0)?.s()? {
                "crit" => Cond::Crit,
                "stack" => Cond::Stack(self.code(c.at(1)?)?, n, want),
                "lane" => Cond::Lane(c.at(1)?.u()? as u8, want),
                "BuffSpend" => Cond::Spend(self.code(c.at(1)?)?, n, want),
                "HasBuffStack" | "HasBuff" => Cond::Held(self.code(c.at(1)?)?, n, want),
                g => return Err(format!("unsupported: condition {g}")),
            })
        })?;
        let (mut gated, mut paid) = (false, vec![]);
        for kid in v.at(8)?.l()? {
            for c in kid.at(5)?.l()? {
                let gate = c.at(0)?.s()?;
                gated |= gate != "lane";
                if gate == "BuffSpend" {
                    paid.push((c.at(1)?.i()?, c.at(2)?.i()?));
                }
            }
        }
        paid.sort_unstable();
        paid.dedup();
        Ok(Op {
            kind: kind.into(),
            airy: v.at(9)?.b()?,
            late: gated.then(|| paid.into_iter().map(|(k, n)| (self.n.code(&[k], self.pol), n)).collect()),
            tag: self.tag(v.at(1)?, v.at(2)?, v.at(3)?, kind == "일회부여", false)?,
            off: v.at(4)?.d()?,
            cond,
            tgt: self.tgt(v.at(6)?)?,
            what,
            kids: v.at(8)?.map(|k| self.op(k))?,
        })
    }
    fn dst(&mut self, v: &Val) -> Res<Dst> {
        Ok(match v.at(0)?.s()? {
            "none" => Dst::None,
            "self" => Dst::Own,
            "recipient" => Dst::Recipient,
            "assigned" => Dst::Assigned,
            "enemy" => Dst::Enemy(v.at(1)?.map(|c| self.code(c))?),
            "friends" => Dst::Friends {
                ex: v.at(1)?.b()?,
                row: v.at(2)?.i()?,
                element: v.at(3)?.i()?,
                union: v.at(4)?.i()?,
            },
            d => return Err(format!("unsupported: destination {d}")),
        })
    }
    fn scale(&mut self, v: &Val) -> Res<Scale> {
        if v.none() {
            return Ok(Scale::One);
        }
        if v.at(0)?.s()? == "hp" {
            return Ok(Scale::Hp(v.at(1)?.f()?, v.at(2)?.f()?, v.at(3)?.f()?, v.at(4)?.f()?));
        }
        Ok(if v.at(0)?.s()? == "stack" {
            Scale::Stack(self.code(v.at(1)?)?)
        } else {
            Scale::Party { include: v.at(1)?.b()?, limited: v.at(2)?.b()?, cap: v.at(3)?.i()? }
        })
    }
    fn tests(&mut self, v: &Val) -> Res<Vec<Test>> {
        v.map(|c| {
            let a = c.at(1)?.i()?;
            Ok(match c.at(0)?.s()? {
                "ConditionParameterHasBuff" => Test::HasBuff(self.code(c.at(1)?)?, c.at(2)?.i()?),
                "ConditionParameterHpBelowOrEqual" => Test::HpLe(a),
                "ConditionParameterHpAboveOrEqual" => Test::HpGe(a),
                "ConditionParameterTargetHpAboveOrEqual" => Test::TargetHpGe(a),
                "PartyMemberConditionPartyPosition" => Test::Row(a),
                "PartyMemberConditionElementType" => Test::Element(a),
                t => return Err(format!("unsupported: node condition {t}")),
            })
        })
    }
    fn node(&mut self, v: &Val) -> Res<Node> {
        Ok(Node {
            key_r: v.at(0)?.s()?.into(),
            effect: v.at(1)?.i()?,
            p: v.at(2)?.i()?,
            dst: self.dst(v.at(3)?)?,
            outs: v.at(4)?.map(|o| {
                Ok(match o.at(0)?.s()? {
                    "value" => Give::Value(self.code_t(o.at(1)?)?, o.at(2)?.i()?),
                    "mana" => Give::Mana(o.at(1)?.d()?),
                    "charge" => Give::Charge(o.at(1)?.i()?),
                    _ => Give::Rule(o.at(1)?.u()?.min(3), ints(o.at(2)?)?),
                })
            })?,
            scale: self.scale(v.at(5)?)?,
            cond: self.tests(v.at(6)?)?,
            period: v.at(7)?.i()?,
            duration: v.at(8)?.i()?,
            built_in: v.at(9)?.b()?,
        })
    }
    fn listener(&mut self, v: &Val) -> Res<Listener> {
        let t = v.at(0)?.s()?;
        let topic = TOPICS.iter().find(|x| x.0 == t).ok_or(format!("unsupported: topic {t}"))?.1;
        let g = v.at(7)?;
        let kind = v.at(1)?.s()?;
        let b = |k: usize| g.at(k)?.b();
        let i = |k: usize| g.at(k)?.i();
        Ok(Listener {
            topic,
            append: kind == "AppendSkill",
            revive: kind == "Revive",
            tag: self.tag(v.at(3)?, v.at(4)?, v.at(2)?, false, false)?,
            effect: v.at(5)?.i()?,
            p: v.at(6)?.i()?,
            g: Gate {
                limit: g.at(0)?.opt(|x| x.i())?,
                costs: g.at(1)?.map(|c| Ok((self.code(c.at(0)?)?, c.at(1)?.i()?)))?,
                every: i(2)?.max(1),
                random: g.at(3)?.u()?,
                search: i(4)?,
                action_skill: b(5)?,
                chain_skill: b(6)?,
                include_self: b(7)?,
                buff_type: g.at(8)?.opt(|x| self.code(x))?,
                stack_count: i(9)?,
                abnormal: i(10)?,
                exclude_self: b(11)?,
                threshold: i(12)?,
                exclude: ints(g.at(13)?)?,
                specify: b(14)?,
                critical_only: b(15)?,
                hp_threshold: i(16)?,
                skill_flag: i(17)?,
                ms: i(18)?,
                linked: g.at(19)?.opt(|x| self.code(x))?,
            },
            dst: self.dst(v.at(8)?)?,
            outs: v.at(9)?.map(|o| {
                Ok(match o.at(0)?.s()? {
                    "append" => Out::Append(Append {
                        delay: o.at(1)?.d()?,
                        rate: o.at(2)?.f()?,
                        order: o.at(3)?.i()?,
                        count: o.at(4)?.u()?,
                        width: o.at(5)?.f()?,
                        depth: o.at(6)?.f()?,
                    }),
                    "charge" => Out::Charge(o.at(1)?.i()?),
                    "Revive" => Out::Revive(o.at(1)?.i()?, o.at(2)?.d()?),
                    "RecoverHp" => Out::Heal(heal(o, 1)?),
                    "buff" => Out::Buff(self.buff(o, 1)?),
                    k => return Err(format!("unsupported: listener output {k}")),
                })
            })?,
        })
    }
    fn branch(&mut self, v: &Val) -> Res<Branch> {
        let c = v.at(5)?;
        let some = !c.l()?.is_empty();
        let cond = if some { Some([c.at(0)?.i()?, c.at(1)?.i()?, c.at(2)?.i()?, c.at(3)?.i()?]) } else { None };
        Ok(Branch {
            steps: v.at(0)?.s()?.bytes().collect(),
            limit: v.at(1)?.i()?,
            code: self.code(v.at(2)?)?,
            cost: v.at(3)?.i()?,
            fallback_n: v.at(4)?.b()?,
            cond_code: self.n.code(&[cond.map_or(0, |c| c[1])], self.pol),
            cond,
            interval: if some { c.at(4)?.opt(|x| Ok(x.s()?.to_string()))? } else { None },
        })
    }
    fn plan(&mut self, v: &Val) -> Res<Plan> {
        let mode = match v.at(0)?.s()? {
            "" => Mode::None,
            "AlwaysChange" => Mode::Always,
            "OnceChange" => Mode::Once,
            m => return Err(format!("unsupported: cursor {m}")),
        };
        let mut branches = vec![self.branch(v.at(8)?)?];
        for b in v.at(9)?.l()? {
            branches.push(self.branch(b)?);
        }
        let canon = (0..branches.len()).map(|i| (0..=i).find(|&j| branches[j] == branches[i]).unwrap()).collect();
        Ok(Plan {
            mode,
            source: v.at(1)?.b()?,
            duration: v.at(2)?.d()?,
            special_duration: v.at(3)?.d()?,
            interval: v.at(4)?.opt(|x| x.d())?,
            special_interval: v.at(5)?.opt(|x| x.d())?,
            wait: v.at(6)?.d()?,
            combo: ints(v.at(7)?)?.try_into().map_err(|_| "combo".to_string())?,
            branches,
            canon,
            has_context: v.at(10)?.b()?,
            has_special: v.at(11)?.b()?,
            healer: v.at(12)?.b()?,
            context: v.at(13)?.s()?.into(),
            special: v.at(14)?.s()?.into(),
        })
    }
    fn skill(&mut self, v: &Val) -> Res<Option<Skill>> {
        if v.none() {
            return Ok(None);
        }
        let context = v.at(0)?.s()?.to_string();
        let search = if v.at(3)?.none() {
            None
        } else {
            // Op(plan.context,(plan.context,),'cast',...). Only target selection reads it.
            let q = format!("'{context}'");
            Some(Op {
                kind: "cast".into(),
                tag: Tag {
                    id: self.n.owner(&context),
                    owner: context.as_str().into(),
                    key_r: format!("({q},)").into(),
                    owner_r: q.into(),
                    once: false,
                    noncumul: false,
                },
                off: Dec::ZERO,
                cond: vec![],
                tgt: self.tgt(v.at(3)?)?,
                what: Do::Mining,
                kids: vec![],
                late: None,
                airy: false,
            })
        };
        let roots = v.at(4)?.map(|o| self.op(o))?;
        let mut checks = roots.iter().filter(|o| matches!(o.what, Do::Check(_) | Do::Fire { .. })).peekable();
        let wants = match &search {
            Some(op) => op.tgt.side == 1,
            None => checks.peek().is_some() && checks.all(|o| o.tgt.side == 1),
        };
        Ok(Some(Skill {
            wants,
            context,
            prep: v.at(1)?.d()?,
            body: v.at(2)?.d()?,
            search,
            roots,
            costs: v.at(5)?.map(|c| Ok((self.code(c.at(0)?)?, c.at(1)?.i()?)))?,
            requires_empty: v.at(6)?.b()?,
        }))
    }
}

impl Profile {
    pub fn new(ctx: &Ctx, v: &Val) -> Res<Profile> {
        let mut names = ctx.names.lock().map_err(|_| "context lock")?;
        let mut r = Rd { n: &mut names, pol: &ctx.pol };
        let s = ints(v.at(1)?)?;
        if s.len() != 11 {
            return Err("profile stats".into());
        }
        Ok(Profile {
            id: v.at(0)?.i()?,
            atk: s[0],
            defence: s[1],
            hp: s[2],
            crit: s[3],
            crit_damage: s[4],
            dodge: s[5],
            element: s[6],
            row: s[7],
            weapon: s[8],
            union: s[9],
            gauge: v.at(2)?.opt(|x| x.i())?,
            chain: v.at(3)?.map(|x| x.b())?.try_into().map_err(|_| "chain lanes".to_string())?,
            plan: r.plan(v.at(4)?)?,
            normal: v.at(5)?.map(|o| r.op(o))?,
            special: v.at(6)?.map(|o| r.op(o))?,
            skill: [r.skill(v.at(7)?.at(0)?)?, r.skill(v.at(7)?.at(1)?)?],
            nodes: v.at(8)?.map(|o| r.node(o))?,
            subs: v.at(9)?.map(|o| r.listener(o))?,
            rules: v
                .at(10)?
                .map(|x| Ok((x.at(0)?.opt(boxed)?, x.at(1)?.f()?)))?
                .try_into()
                .map_err(|_| "rules".to_string())?,
        })
    }
}

pub struct Gem {
    pub name: String,
    pub name_r: String,
    pub cost: i64,
    pub limit: usize,
    pub mana_min: Dec,
    pub code: usize,
    pub min: i64,
    pub rates: Vec<i64>,
    pub seconds: Dec,
    pub debuff: usize,
    pub duration: Dec,
    pub rank: Option<(i64, i64)>,
    pub times: Vec<Dec>,
    pub wind: bool,
    /// Share of the damage each hit carries.
    pub hits: Vec<f64>,
    /// Buff for the field members when the append group plays: time, buff, source.
    pub combo: Option<(Dec, Buff, Tag)>,
}
/// One static channel grant: owner a, receiver i.
pub struct Item {
    pub a: usize,
    pub i: usize,
    pub code: usize,
    pub v: i64,
    pub scale: Scale,
    pub cond: Vec<Test>,
    pub duration: i64,
    /// Already in force before the battle clock starts.
    pub built_in: bool,
    /// Index into Card::installs when the grant itself is random.
    pub install: Option<usize>,
}
pub struct Start {
    pub a: usize,
    pub i: usize,
    pub give: Give,
    pub key_r: Box<str>,
    pub effect: i64,
    pub period: i64,
    pub install: Option<usize>,
}
pub enum Reward {
    Stack(usize, String),
    /// buff, source, true = back row / false = staff users
    Buff(Buff, Tag, bool),
}
pub struct Wave {
    pub t: Dec,
    pub pri: i32,
    pub defeat: bool,
    pub slot: usize,
    pub serial: i64,
    pub row: String,
    pub energy: i64,
    pub killer: Option<usize>,
}
pub type Rule = (usize, Vec<i64>, Option<usize>);

pub struct Card {
    pub ctx: Arc<Ctx>,
    pub flags: Vec<Flags>,
    pub codes: Vec<i64>,
    pub nc: usize,
    pub n: usize,
    pub ids: Vec<i64>,
    pub prof: Vec<Arc<Profile>>,
    pub nf: usize,
    pub field: usize,
    pub fc: [Vec<usize>; 2],
    pub gems: [Option<Gem>; 2],
    pub gear: Vec<(i64, i64)>,
    /// owner, probability, effect, key repr
    pub installs: Vec<(usize, i64, i64, Box<str>)>,
    pub items: Vec<Item>,
    pub sources: Vec<((usize, usize), Vec<usize>)>,
    /// [member * 8 + stack index, or 7 for HP] -> positions in `sources`
    pub depends: Vec<Vec<usize>>,
    pub starts: Vec<Start>,
    /// per receiver: ActionSkillRestriction, ChainSkillRestriction, ManaCrystalLevelUp, CrestRequirementReduction
    pub rules: Vec<[Vec<Rule>; 4]>,
    pub gear_subs: Vec<(usize, Listener)>,
    pub gear_start: Vec<(usize, Listener)>,
    /// owner, from profile (else gear), index there
    pub listeners: Vec<(usize, bool, usize)>,
    pub by_owner: Vec<Vec<usize>>,
    pub by_topic: Vec<Vec<usize>>,
    pub has_chase: bool,
    pub procs: bool,
    pub damage_roll: bool,
    pub fc_charge: bool,
    pub press_at_end: bool,
    pub new_stage_on_tick: bool,
    pub wind_auto: bool,
    pub front_first: bool,
    pub assist_skills: bool,
    pub review43: bool,
    pub review43c: bool,
    pub enemy_drops: bool,
    pub seconds: Dec,
    /// First and last possible end of the fight, both `seconds` without a window.
    pub fade: Dec,
    pub limit: Dec,
    pub start_mana: Dec,
    pub time_gain: Dec,
    pub charge_tick: Dec,
    pub tick: Dec,
    pub cooldown: Dec,
    pub finish_cutin: Dec,
    pub drop_delay: Dec,
    pub damage_ratio: Dec,
    pub idle: bool,
    pub tap: bool,
    pub pair: bool,
    pub nine: bool,
    pub rank: i64,
    pub front_per_back: i64,
    /// 0 mode, 1 wait_all, 2 exclude
    pub block: u8,
    pub speed: i64,
    pub auto_period: Dec,
    pub auto_phase: Option<Dec>,
    pub first_tick: Dec,
    pub front_hits: Dec,
    pub windows: Vec<(usize, Dec, Dec)>,
    pub crests: Vec<(usize, usize, i64)>,
    pub hp: Vec<(usize, Dec)>,
    pub blue: Option<usize>,
    pub blue_owner: u32,
    pub unable: Vec<(usize, Dec, Dec)>,
    pub positioning: Vec<(usize, Dec, Dec)>,
    pub assault: Option<(Dec, Dec)>,
    pub kills: Vec<(Dec, usize, String)>,
    pub dodge: Vec<Vec<Reward>>,
    pub heal_on_full: bool,
    pub chip_charge: bool,
    pub chip: Dec,
    pub area_count: usize,
    /// One boss HP line. A half is allowed, HP never needs more than a double holds exactly.
    pub line: f64,
    pub add: i64,
    pub reappear: Dec,
    pub absorption: Dec,
    pub hellfire: i64,
    pub burn_gain: i64,
    pub resonance: i64,
    pub barrier_survives: bool,
    pub one_strong: bool,
    pub cap_special: bool,
    pub extend: bool,
    pub reactions: bool,
    pub summons: bool,
    pub patterned: bool,
    pub dynamic: bool,
    pub live: Vec<i32>,
    pub waves: Vec<Wave>,
    pub defense: i64,
    pub ep: [i64; 6],
    pub weak: Vec<bool>,
    pub boss1: bool,
    pub hold: bool,
    /// boss_adds: this wave row spawns before the start effects.
    pub early: Option<usize>,
    pub entry_cleanse: bool,
    /// party_stats.parameters: ATK with weapon, DEF and HP of every member before the strength.
    pub party: Vec<[i64; 3]>,
    /// Scenario.tab_strength, per mille.
    pub strength: i64,
    pub miasma: i64,
    /// Scheduled assault break rewards: time, mana.
    pub break_mana: Vec<(Dec, Dec)>,
    /// An attackable ore unit stands on the field, so assists mine.
    pub ore: bool,
    /// Seconds that timers run before the clock, by boss pattern ("" outside the patterns).
    /// None: longer than the reference accepts.
    pub pre_battle: Vec<(String, Option<Dec>)>,
    /// Battle seconds from a mana orb's start to its arrival, 0 = paid at once.
    pub orb_delay: Dec,
    /// 혜성: resonance gain in phase 1, phase 2 and the loop, then the pulsation of phase 1 and 2.
    pub comet: Vec<Dec>,
    /// Real enemy attacks: boss ATK in phase 1 and 2, ATK of the adds, mode bits (2 measure, 4 reach all, 8 single).
    pub incoming: Option<[i64; 4]>,
    /// Metres from the boss face, by field member.
    pub stand: Vec<f64>,
    /// Healing-weapon members follow the front row while nobody is hurt (follow.py).
    pub follow: bool,
    /// Scenario.db_fc_place holds for the action skill (20), for the force chain (30).
    pub place: [bool; 2],
    /// Where each member casts from in the pattern fights (fc_place.py), None = no place of its own.
    pub caster: Vec<Option<Caster>>,
    /// Scenario.db_boss_buffs: stat changes of the bosses and the states they lay on members.
    pub buffs: bool,
    /// Damage bonuses against marked enemies (41, slot, mask): member, code, slot, mask.
    pub filters: Vec<(usize, usize, i64, i64)>,
    /// Scenario.boss_tab: the whole fight against one boss.
    pub tab: Option<Box<Tab>>,
    pub common: Rules,
}
/// fc_place.py: metres from the boss face, box at the target instead of the caster (CENTRED), range rule of 20 and 30.
pub struct Caster {
    pub stand: f64,
    pub centred: bool,
    pub range: [Option<Range>; 2],
    /// normal_range.json: of a normal and of an enhanced attack.
    pub strike: [Option<Range>; 2],
    /// Its skill begins on the most hated enemy.
    pub hates: bool,
}
fn range(r: &Val) -> Res<Range> {
    Ok(Range { kind: r.at(0)?.i()?, low: r.at(1)?.f()?, high: r.at(2)?.f()?, far: r.at(3)?.f()?, depth: r.at(4)?.f()? })
}
/// fc_range.json: type (0 all, 1 melee, 2 range), area_xy low and high, area_max, area_depth.
pub struct Range {
    pub kind: i64,
    pub low: f64,
    pub high: f64,
    pub far: f64,
    pub depth: f64,
}

pub fn matches(p: &[Arc<Profile>], owner: usize, i: usize, dst: &Dst) -> bool {
    match dst {
        Dst::Own => i == owner,
        Dst::Friends { ex, row, element, union } => {
            let q = &p[i];
            (!ex || owner != i) && row & (1 << q.row) != 0 && element & (1 << q.element) != 0 && union & (1 << q.union) != 0
        }
        _ => false,
    }
}

impl Card {
    pub fn listener(&self, k: usize) -> &Listener {
        let (o, own, j) = self.listeners[k];
        if own {
            &self.prof[o].subs[j]
        } else {
            &self.gear_subs[j].1
        }
    }

    pub fn new(ctx: Arc<Ctx>, prof: Vec<Arc<Profile>>, v: &Val) -> Res<Card> {
        let shared = ctx.clone();
        let mut names = shared.names.lock().map_err(|_| "context lock")?;
        let mut r = Rd { n: &mut names, pol: &shared.pol };
        let ids = ints(v.at(0)?)?;
        let n = ids.len();
        if prof.len() != n || prof.iter().zip(&ids).any(|(p, i)| p.id != *i) || n > 12 {
            return Err("party profiles".into());
        }
        let idx = |v: &Val| -> Res<usize> { v.u().and_then(|x| if x < n { Ok(x) } else { Err("member index".into()) }) };
        let (nf, nb) = (v.at(1)?.at(0)?.u()?, v.at(1)?.at(1)?.u()?);
        if nf + nb > n {
            return Err("party lanes".into());
        }
        let mut gem = |k: usize| -> Res<Option<Gem>> {
            let g = v.at(4)?.at(k)?;
            if g.none() {
                return Ok(None);
            }
            Ok(Some(Gem {
                name: g.at(0)?.s()?.into(),
                name_r: g.at(1)?.s()?.into(),
                cost: g.at(2)?.i()?,
                limit: g.at(3)?.u()?,
                mana_min: g.at(4)?.d()?,
                code: r.code(g.at(5)?)?,
                min: g.at(6)?.i()?,
                rates: ints(g.at(7)?)?,
                seconds: g.at(8)?.d()?,
                debuff: r.code(g.at(9)?)?,
                duration: g.at(10)?.d()?,
                rank: g.at(11)?.opt(|x| Ok((x.at(0)?.i()?, x.at(1)?.i()?)))?,
                times: g.at(12)?.map(|x| x.d())?,
                wind: g.at(13)?.b()?,
                hits: g.at(14)?.map(|x| x.f())?,
                combo: g.at(15)?.opt(|x| {
                    let buff = Buff { code: r.code(x.at(1)?)?, v: x.at(2)?.i()?, dur: x.at(3)?.d()?, limit: x.at(4)?.i()? };
                    Ok((x.at(0)?.d()?, buff, r.tag(x.at(5)?, x.at(6)?, x.at(7)?, false, false)?))
                })?,
            }))
        };
        let gems = [gem(0)?, gem(1)?];
        let (mut installs, mut items, mut starts) = (vec![], vec![], vec![]);
        let mut rules: Vec<[Vec<Rule>; 4]> = (0..n).map(|_| Default::default()).collect();
        for a in 0..n {
            for node in &prof[a].nodes {
                let install = if node.p == 1000 {
                    None
                } else {
                    installs.push((a, node.p, node.effect, node.key_r.clone()));
                    Some(installs.len() - 1)
                };
                for i in 0..n {
                    if !matches(&prof, a, i, &node.dst) {
                        continue;
                    }
                    for g in &node.outs {
                        match g {
                            Give::Rule(k, d) => rules[i][*k].push((a, d.clone(), install)),
                            Give::Value(c, val) if *c >= NSTACK => items.push(Item {
                                a,
                                i,
                                code: *c,
                                v: *val,
                                scale: node.scale,
                                cond: node.cond.clone(),
                                duration: node.duration,
                                built_in: node.built_in,
                                install,
                            }),
                            _ => starts.push(Start {
                                a,
                                i,
                                give: g.clone(),
                                key_r: node.key_r.clone(),
                                effect: node.effect,
                                period: node.period,
                                install,
                            }),
                        }
                    }
                }
            }
        }
        for e in v.at(6)?.l()? {
            let i = idx(e.at(0)?)?;
            items.push(Item {
                a: i,
                i,
                code: r.code_t(e.at(1)?)?,
                v: e.at(2)?.i()?,
                scale: r.scale(e.at(3)?)?,
                cond: r.tests(e.at(4)?)?,
                duration: 0,
                built_in: e.at(5)?.b()?,
                install: None,
            });
        }
        let mut sources: Vec<((usize, usize), Vec<usize>)> = vec![];
        let mut depends = vec![vec![]; n * 8];
        for (k, it) in items.iter().enumerate() {
            let at = match sources.iter().position(|s| s.0 == (it.i, it.code)) {
                Some(p) => p,
                None => {
                    sources.push(((it.i, it.code), vec![]));
                    sources.len() - 1
                }
            };
            sources[at].1.push(k);
            let mut dep = |j: usize, c: usize| {
                let d: &mut Vec<usize> = &mut depends[j * 8 + c];
                if !d.contains(&at) {
                    d.push(at);
                }
            };
            if let Scale::Stack(c) = it.scale {
                if c < NSTACK {
                    dep(it.a, c);
                }
            }
            if let Scale::Hp(..) = it.scale {
                dep(it.a, 7);
            }
            for c in &it.cond {
                match c {
                    Test::HasBuff(c, _) if *c < NSTACK => dep(it.a, *c),
                    Test::HpGe(_) | Test::HpLe(_) => dep(it.a, 7),
                    Test::TargetHpGe(_) => {
                        if let Scale::Party { .. } = it.scale {
                            (0..n).for_each(|j| dep(j, 7));
                        } else {
                            dep(it.i, 7);
                        }
                    }
                    _ => {}
                }
            }
        }
        let gear_start = v.at(7)?.map(|x| Ok((idx(x.at(0)?)?, r.listener(x.at(1)?)?)))?;
        let gear_subs = v.at(8)?.map(|x| Ok((idx(x.at(0)?)?, r.listener(x.at(1)?)?)))?;
        let mut listeners = vec![];
        for (o, p) in prof.iter().enumerate() {
            listeners.extend((0..p.subs.len()).map(|j| (o, true, j)));
        }
        listeners.extend(gear_subs.iter().enumerate().map(|(j, x)| (x.0, false, j)));
        let mut by_owner = vec![vec![]; n * NTOPIC];
        let mut by_topic = vec![vec![]; NTOPIC];
        let mut seen = HashSet::new();
        for (k, &(o, own, j)) in listeners.iter().enumerate() {
            let l: &Listener = if own { &prof[o].subs[j] } else { &gear_subs[j].1 };
            if !seen.insert((o, l.tag.key_r.clone())) {
                return Err("unsupported: duplicate listener key".into());
            }
            by_owner[o * NTOPIC + l.topic as usize].push(k);
            by_topic[l.topic as usize].push(k);
        }
        let dodge = v.at(30)?.map(|m| {
            m.map(|x| {
                Ok(if x.at(0)?.s()? == "stack" {
                    Reward::Stack(r.code(x.at(1)?)?, x.at(2)?.s()?.into())
                } else {
                    Reward::Buff(
                        Buff { code: r.code(x.at(1)?)?, v: x.at(2)?.i()?, dur: Dec::int(10), limit: 0 },
                        r.tag(x.at(3)?, x.at(4)?, x.at(5)?, false, x.at(6)?.b()?)?,
                        x.at(1)?.i()? == 30,
                    )
                })
            })
        })?;
        let blue_owner = r.n.owner("initial_blue");
        let tab = v.at(57)?.opt(|x| Tab::new(x, &mut r))?.map(Box::new);
        let mut filters = vec![];
        for it in &items {
            if let [41, slot, mask] = r.n.keys[it.code][..] {
                if !filters.contains(&(it.i, it.code, slot, mask)) {
                    filters.push((it.i, it.code, slot, mask));
                }
            }
        }
        let (codes, flags) = (r.n.codes.clone(), r.n.flags.clone());
        drop(names);
        let f = |k: usize| v.at(10)?.at(k)?.b();
        let d = |k: usize| v.at(11)?.at(k)?.d();
        let span = |k: usize| v.at(k)?.map(|x| Ok((idx(x.at(0)?)?, x.at(1)?.d()?, x.at(2)?.d()?)));
        let mode = v.at(12)?.s()?;
        let opt = v.at(31)?;
        let c = v.at(32)?;
        let card = Card {
            nc: codes.len(),
            codes,
            flags,
            n,
            nf,
            field: nf + nb,
            fc: [v.at(2)?.map(idx)?, v.at(3)?.map(idx)?],
            gems,
            gear: v.at(5)?.map(|x| Ok((x.at(0)?.i()?, x.at(1)?.i()?)))?,
            installs,
            items,
            sources,
            depends,
            starts,
            rules,
            gear_subs,
            gear_start,
            listeners,
            by_owner,
            by_topic,
            has_chase: v.at(9)?.b()?,
            procs: f(0)?,
            damage_roll: f(1)?,
            fc_charge: f(2)?,
            press_at_end: f(3)?,
            new_stage_on_tick: f(4)?,
            wind_auto: f(5)?,
            front_first: f(6)?,
            assist_skills: f(7)?,
            review43: f(9)?,
            review43c: f(10)?,
            enemy_drops: f(11)?,
            seconds: d(0)?,
            fade: d(9)?,
            limit: d(10)?,
            start_mana: d(1)?,
            time_gain: d(2)?,
            charge_tick: d(3)?,
            tick: d(4)?,
            cooldown: d(5)?,
            finish_cutin: d(6)?,
            drop_delay: d(7)?,
            damage_ratio: d(8)?,
            idle: mode == "idle",
            tap: mode == "tap",
            pair: mode == "pair",
            nine: v.at(13)?.s()? == "9",
            rank: v.at(14)?.i()?,
            front_per_back: v.at(15)?.i()?,
            block: match v.at(16)?.s()? {
                "mode" => 0,
                "wait_all" => 1,
                _ => 2,
            },
            speed: v.at(17)?.i()?,
            auto_period: v.at(18)?.d()?,
            auto_phase: v.at(19)?.opt(|x| x.d())?,
            first_tick: v.at(20)?.d()?,
            front_hits: v.at(21)?.d()?,
            windows: span(22)?,
            crests: v.at(23)?.map(|x| {
                let c = if x.at(1)?.i()? == BASE[PASSION] { PASSION } else { IMPACT };
                Ok((idx(x.at(0)?)?, c, x.at(2)?.i()?))
            })?,
            hp: v.at(24)?.map(|x| Ok((idx(x.at(0)?)?, x.at(1)?.d()?)))?,
            blue: v.at(25)?.opt(idx)?,
            blue_owner,
            unable: span(26)?,
            positioning: span(27)?,
            assault: v.at(28)?.opt(|x| Ok((x.at(0)?.d()?, x.at(1)?.d()?)))?,
            kills: v.at(29)?.map(|x| Ok((x.at(0)?.d()?, idx(x.at(1)?)?, x.at(2)?.s()?.to_string())))?,
            dodge,
            heal_on_full: opt.at(0)?.b()?,
            chip_charge: opt.at(1)?.b()?,
            chip: opt.at(2)?.d()?,
            area_count: opt.at(3)?.u()?,
            line: c.at(0)?.f()?,
            add: c.at(1)?.i()?,
            reappear: c.at(2)?.d()?,
            absorption: c.at(3)?.d()?,
            hellfire: c.at(4)?.i()?,
            burn_gain: c.at(5)?.i()?,
            resonance: c.at(6)?.i()?,
            barrier_survives: c.at(7)?.b()?,
            one_strong: c.at(8)?.b()?,
            cap_special: c.at(9)?.b()?,
            extend: c.at(10)?.b()?,
            reactions: c.at(11)?.b()?,
            summons: c.at(12)?.b()?,
            patterned: v.at(33)?.b()?,
            dynamic: v.at(34)?.b()?,
            live: v.at(35)?.map(|x| Ok(x.i()? as i32))?,
            waves: v.at(36)?.map(|x| {
                Ok(Wave {
                    t: x.at(0)?.d()?,
                    pri: x.at(1)?.i()? as i32,
                    defeat: x.at(2)?.b()?,
                    slot: x.at(3)?.u()?,
                    serial: x.at(4)?.i()?,
                    row: x.at(5)?.s()?.into(),
                    energy: x.at(6)?.i()?,
                    killer: x.at(7)?.opt(idx)?,
                })
            })?,
            defense: v.at(37)?.i()?,
            ep: six(v.at(38)?)?,
            weak: v.at(39)?.map(|x| x.b())?,
            boss1: v.at(40)?.b()?,
            hold: v.at(41)?.b()?,
            early: v.at(42)?.opt(|x| x.u())?,
            entry_cleanse: v.at(43)?.b()?,
            strength: v.at(44)?.at(0)?.i()?,
            party: v.at(44)?.at(1)?.map(|x| Ok([x.at(0)?.i()?, x.at(1)?.i()?, x.at(2)?.i()?]))?,
            miasma: v.at(45)?.i()?,
            break_mana: v.at(46)?.map(|x| Ok((x.at(0)?.d()?, x.at(1)?.d()?)))?,
            ore: v.at(47)?.b()?,
            pre_battle: v.at(48)?.map(|x| Ok((x.at(0)?.s()?.to_string(), x.at(1)?.opt(|t| t.d())?)))?,
            orb_delay: v.at(49)?.d()?,
            comet: v.at(50)?.map(|x| x.d())?,
            incoming: v.at(51)?.opt(|x| ints(x)?.try_into().map_err(|_| "enemy ATK".to_string()))?,
            stand: v.at(52)?.map(|x| x.f())?,
            follow: v.at(53)?.b()?,
            place: [v.at(54)?.at(0)?.b()?, v.at(54)?.at(1)?.b()?],
            caster: v.at(55)?.map(|x| {
                x.opt(|x| {
                    Ok(Caster { stand: x.at(0)?.f()?, centred: x.at(1)?.b()?, range: [x.at(2)?.opt(range)?, x.at(3)?.opt(range)?],
                        strike: [x.at(4)?.opt(range)?, x.at(5)?.opt(range)?], hates: x.at(6)?.b()? })
                })
            })?,
            buffs: v.at(56)?.b()?,
            filters,
            tab,
            common: Rules::new(v.at(58)?)?,
            ids,
            prof,
            ctx,
        };
        if card.gems[1].is_none() || card.gear.len() != n || card.party.len() != n || card.comet.len() != 5 || card.stand.len() != card.field || card.dodge.len() != n || card.caster.len() != n || ![0, n].contains(&card.common.bond.len()) {
            return Err("card shape".into());
        }
        Ok(card)
    }
}
