//! One battle. Function names follow the Python reference (module noted at each section) so a changed
//! rule can be found on both sides. Member = index in Party.ids, enemy = slot, both packed in `Id`.
use crate::data::*;
use crate::dec::Dec;
use crate::num::{divmod, hypot, unit, word};
use std::cell::{Cell, RefCell};
use std::cmp::Ordering;
use std::collections::{BinaryHeap, HashMap, HashSet};
use std::fmt::{self, Display};
use std::rc::Rc;

/// >= 0 enemy slot, < 0 party member -(index+1).
pub type Id = i16;
fn mid(i: usize) -> Id {
    -(i as Id) - 1
}
fn member(j: Id) -> Option<usize> {
    (j < 0).then(|| (-j - 1) as usize)
}

#[derive(Clone, Copy)]
pub struct Ids {
    n: usize,
    v: [Id; 60],
}
impl Ids {
    fn new() -> Ids {
        Ids { n: 0, v: [0; 60] }
    }
    fn push(&mut self, j: Id) {
        assert!(self.n < 60, "unsupported: more than 60 targets");
        self.v[self.n] = j;
        self.n += 1;
    }
    fn one(j: Id) -> Ids {
        let mut a = Ids::new();
        a.push(j);
        a
    }
    fn cut(mut self, n: usize) -> Ids {
        self.n = self.n.min(n);
        self
    }
    fn keep(&self, mut f: impl FnMut(Id) -> bool) -> Ids {
        let mut a = Ids::new();
        for &j in self.iter() {
            if f(j) {
                a.push(j);
            }
        }
        a
    }
    /// Stable sort, like sorted(ids, key=...).
    fn by<K>(&self, mut key: impl FnMut(Id) -> K, mut cmp: impl FnMut(&K, &K) -> Ordering) -> Ids {
        if self.n < 2 {
            return *self;
        }
        let mut a: Vec<(K, Id)> = self.iter().map(|&j| (key(j), j)).collect();
        a.sort_by(|x, y| cmp(&x.0, &y.0));
        let mut out = Ids::new();
        a.iter().for_each(|x| out.push(x.1));
        out
    }
}
impl std::ops::Deref for Ids {
    type Target = [Id];
    fn deref(&self) -> &[Id] {
        &self.v[..self.n]
    }
}
fn fcmp(a: &f64, b: &f64) -> Ordering {
    a.partial_cmp(b).expect("NaN key")
}
fn fcmp2(a: &(f64, f64), b: &(f64, f64)) -> Ordering {
    fcmp(&a.0, &b.0).then_with(|| fcmp(&a.1, &b.1))
}

// ---- text of keys --------------------------------------------------------------------------------

pub trait W {
    fn w(&self, s: &mut String);
}
impl W for i64 {
    fn w(&self, s: &mut String) {
        let mut b = [0u8; 20];
        let mut k = 20;
        let mut v = self.unsigned_abs();
        loop {
            k -= 1;
            b[k] = b'0' + (v % 10) as u8;
            v /= 10;
            if v == 0 {
                break;
            }
        }
        if *self < 0 {
            s.push('-');
        }
        s.push_str(std::str::from_utf8(&b[k..]).unwrap());
    }
}
impl W for &str {
    fn w(&self, s: &mut String) {
        s.push_str(self);
    }
}
const LANE: [&str; 3] = ["'front'", "'back'", "''"];

#[derive(Clone, Copy, PartialEq)]
enum Who {
    M(usize),
    Lane(u8),
    None,
}

/// A draw event, printed only when a draw needs it. The text equals Python's repr of the same tuple.
enum Ev<'a> {
    Text(&'a str),
    /// (attempt, parent, owner) or (mode, lane, attempt, parent, owner)
    Clip(&'a Cast, &'a str),
    /// (i, kind, lane, attempt[, code, cost])
    Skill(i64, u8, u8, i64, Option<(i64, i64)>),
    /// (topic, i, event, cause)
    Token(Topic, Who, &'a Ev<'a>, Who),
    /// (source, event, i, code)
    Recv(&'a str, &'a Ev<'a>, i64, i64),
    /// (event, enemy key)
    Hit(&'a Ev<'a>, &'a str),
    /// (i, event, j)
    Rec(i64, &'a Ev<'a>, i64),
    /// ('death', victim, event)
    Death(&'a str, Option<&'a Ev<'a>>),
    /// ('name', i, n)
    Named(&'static str, i64, i64),
    /// (i, 'path', attempt)
    Path(i64, &'static str, i64),
    /// (key, event, enemy key)
    Gear(&'a str, &'a str, &'a str),
    /// (serial, shot)
    Shot(&'a str, i64),
    /// ('start', key) / ('start', i, key)
    Start(Option<i64>, &'a str),
}

pub struct Sim<'c> {
    c: &'c Card,
    /// Card.party at the strength of this fight, rounded down.
    party: Vec<[i64; 3]>,
    pat: Option<&'c Pattern>,
    kind: u8,
    hold_adds: bool,
    seed: i64,
    open: String,
    buf: String,
    now: Dec,
    nowf: f64,
    now_id: u32,
    end: Dec,
    q: BinaryHeap<It>,
    slab: Vec<Option<E<'c>>>,
    free: Vec<u32>,
    seq: u32,
    local: Option<BinaryHeap<It>>,
    /// The next credit_clip is a burn or a tick of code 701: no barrier.
    scorching: bool,
    anim: Dec,
    // channels
    nc: usize,
    base: Vec<i64>,
    vals: Vec<i64>,
    temp: Vec<i64>,
    on: Vec<bool>,
    inst: Vec<bool>,
    m: Vec<Mem<'c>>,
    // enemies
    foes: Vec<Option<Foe>>,
    order: Vec<Id>,
    live: Ids,
    live_ver: u32,
    adds: Vec<(Id, i64)>,
    boss_in: bool,
    /// Battle time at which ability and equipment timers start, zero or negative.
    timer_origin: Dec,
    /// far_adds: right edge of the battle area, None until it was looked at.
    edge_x: Option<f64>,
    /// Assault entry: queued by the last hit of line two, then done.
    entry_queued: bool,
    entered: bool,
    uid: u32,
    // SP46
    phase: u8,
    faith: usize,
    hellfire: i64,
    resonance: i64,
    satiety: i64,
    waiting: bool,
    held_kind: u8,
    summon_no: Vec<((u8, u8, i64), i64)>,
    // space
    origin: (f64, f64),
    motion: u8,
    move_start: f64,
    pose_gen: u32,
    pose_at: (u32, u32),
    pose_v: (f64, f64, bool),
    boss_pt: (u32, (f64, f64)),
    cand_at: (u32, u32, u32),
    cand: Ids,
    // skills
    mana: Dec,
    auto: bool,
    auto_pause: Dec,
    cooldown: Dec,
    second: bool,
    front_due: i64,
    poll: Dec,
    tick_auto: bool,
    press_no: [i64; 2],
    grant: i64,
    spawn_no: Vec<((usize, u32), i64)>,
    wave_no: Vec<i64>,
    once: usize,
    // listeners
    active: Vec<bool>,
    used: Vec<i64>,
    progress: Vec<i64>,
    // results
    boss: Score,
    total: Score,
    recv: Vec<i64>,
    points: Vec<i64>,
    coeff: Vec<f64>,
    seen: HashSet<String>,
    presses: Vec<(i64, Vec<i64>)>,
    layers: Vec<(Dec, Dec)>,
    // enemy attacks
    raid: Option<&'c Raid>,
    /// Only note what the attacks would take.
    measure: bool,
    acts: Vec<i64>,
    idle: Dec,
    normal_end: Dec,
    ice: i64,
    punished: Vec<usize>,
    /// Target of the running gospel action, None before the first one.
    marked: Option<Option<usize>>,
    taken: Vec<(usize, String, Tally)>,
    /// (action, or -1 - uid of an add; serial) -> members rolled, members that dodged.
    rolled: HashMap<(i64, i64), (u16, u16)>,
    /// incoming.member_hits: the attacks reach members. Without it the action list only drives the boss's own changes.
    member_hits: bool,
    /// Share that the absorbed adds take from the hits on the body.
    reduction: f64,
    /// Hardened shells: end and, in the boss tab, the enemies (slot, uid) that lived at the cast.
    shells: Vec<(Dec, Option<Vec<(Id, u32)>>)>,
    /// Satiety and when its count began.
    sat: i64,
    sat_since: Dec,
    blizzard: bool,
    /// Revelation of 복음: healing and the damage of its attacks change.
    peace: bool,
    /// Chains whose members lose a gospel level at the end.
    chains: Vec<(Rc<str>, Vec<usize>)>,
    foe_db: &'c HashMap<i64, crate::data::Foe>,
    raiders: &'c HashMap<i64, Raider>,
    soul: i64,
    tab: Option<&'c Tab>,
    t: Stage,
    pub trace: Option<Box<(Vec<String>, Vec<String>)>>,
}

/// boss_tab.BossTab: state of a whole boss fight. Untouched on the main cards.
#[derive(Default)]
struct Stage {
    /// Battle-time spans at the slow rate of a frozen boss. Empty: boss time is battle time.
    slow: Vec<(Dec, Dec)>,
    /// The running step can be slowed, its end in boss time.
    pace: (bool, Dec),
    /// Walks of this stage: start in boss time, seconds, speed.
    walks: Vec<(f64, f64, f64)>,
    asleep: bool,
    sleep_over: bool,
    break_queued: bool,
    dealt: i64,
    /// Minions at 0 HP while a chain runs: slot, key, who emptied them, text of the death event.
    dying: Vec<(Id, Rc<str>, Option<usize>, Rc<str>)>,
    /// Damage of the chain beyond the end of line 1. None: the line stands.
    over: Option<f64>,
    absorbed: i64,
    barrier: i64,
    barrier_from: Dec,
    barriers: Vec<(Dec, Option<Dec>)>,
    star_up: (Dec, i64),
    eaten: i64,
    guards: Vec<(usize, i64, Dec)>,
    clear_limit: i64,
    /// List, loop, step that follows a pause of the list.
    place: (usize, bool, usize),
    picks: [i64; 2],
    /// By action: how often charm or loss was asked, less one.
    jams: Vec<(usize, i64)>,
    drawn: [i64; 3],
    entry: Option<Dec>,
    broken: Option<Dec>,
    failed: Option<Dec>,
    won: Option<Dec>,
    lost: Option<Dec>,
    fallen: Vec<(usize, Dec, u8)>,
}

/// What the enemies left on one member (incoming.py, status_effects.Landing).
#[derive(Default)]
struct Hurt {
    hunger: i64,
    hunger_token: i64,
    /// Hunger losses so far.
    hungers: i64,
    gospel: i64,
    /// End of the halved DEF.
    down: Dec,
    burn_token: i64,
    /// Actions since the blizzard.
    acts: i64,
    /// By ailment: 1 burn, 4 paralysis.
    until: [Dec; 7],
    acc: [i64; 7],
    /// Bits of the ailments that hold now.
    ail: u8,
    /// End of 星憧.
    starred: Dec,
    /// End of the running stop by paralysis.
    stopped: Dec,
}

#[derive(Clone, Copy, Default)]
struct Stats {
    atk: i64,
    defence: i64,
    hp: i64,
    crit: i64,
    crit_damage: i64,
    dodge: i64,
    eff: i64,
}

struct Cur {
    count: i64,
    pending: Option<usize>,
    active: usize,
    remaining: i64,
    decay: i64,
    summoned: bool,
}

struct Mem<'c> {
    gauge: Dec,
    hp: Dec,
    here: bool,
    stacks: [i64; NSTACK],
    st: Option<Stats>,
    busy: Dec,
    action_until: Dec,
    /// End of the own motion that no hit harms (Scenario.cast_safe).
    immune: Dec,
    /// By uid of an enemy that struck it: threat and when (member_hate).
    grudge: Vec<(u32, f64, f64)>,
    /// When its ready skill looks for an enemy again (newborn).
    waiting: Dec,
    /// Where it stands after a walk: metres from the face of the boss, z (hate_first).
    spot: Option<(f64, f64)>,
    /// hate_walk: on its way, no new walk before, on its way back to the line, walks so far.
    walking: bool,
    rest: f64,
    going_back: bool,
    walks: i64,
    /// Where it stands during its running action skill, until when.
    away: Option<((f64, f64), Dec)>,
    /// The kind of the action it is in and its end, and the end of its chain motion on the clock of the chain.
    doing: Option<(u8, Dec)>,
    chain_until: Option<Dec>,
    tail: Dec,
    due: Option<Dec>,
    normal_due: Option<Dec>,
    epoch: u32,
    latest: u8,
    invincible: Dec,
    /// follow.Follow: seconds between two looks for a hurt ally (healing weapon in the field), counted from `from`.
    every: Option<Dec>,
    from: Dec,
    follower: bool,
    waiter: bool,
    cur: Cur,
    servant: Option<Rc<Serial<'c>>>,
    timed: Vec<Timed>,
    attempt: [i64; 2],
    emit: [i64; 2],
    skill: Vec<((u8, u8), i64)>,
    cost: Vec<(usize, i64)>,
    raid: Hurt,
}

/// db_engine.score: mean of the running total over the end window. Damage at t counts in every end at or after t.
#[derive(Default)]
struct Score {
    sum: i64,
    late: Option<Dec>,
    at_length: i64,
}
impl Score {
    fn add(&mut self, value: i64, now: Dec, c: &Card) {
        if now.le(c.fade) {
            self.sum += value;
        } else {
            let v = Dec::int(value).mul(c.limit.sub(now));
            self.late = Some(self.late.unwrap_or(Dec::ZERO).add(v));
        }
        if now.le(c.seconds) {
            self.at_length += value;
        }
    }
    fn close(&self, c: &Card) -> (i64, i64) {
        let late = self.late.map_or(0, |v| v.div(c.limit.sub(c.fade)).round());
        (self.sum + late, self.at_length)
    }
}
/// incoming.taken: hits, share of max HP, biggest share, dodged, absorbed.
#[derive(Default)]
struct Tally(i64, f64, f64, i64, i64);

struct Serial<'c> {
    uid: u32,
    text: Rc<str>,
    spec: &'c SummonSpec,
    end: Dec,
    /// flight, servants: where the cannon or the statue stands, None = not known.
    site: Option<(f64, f64)>,
    /// Where the plant stands, None = not known.
    place: Option<(f64, f64)>,
}

#[derive(Clone, Copy, PartialEq)]
enum Src {
    Plain,
    Cap(i64),
    Grant(i64),
}
#[derive(Clone, Copy, PartialEq)]
struct TKey {
    j: usize,
    code: usize,
    actor: usize,
    own: u32,
    src: Src,
}
struct Timed {
    k: TKey,
    v: i64,
    end: Dec,
    once: bool,
}

struct Deb {
    code: usize,
    v: i64,
    end: Dec,
    token: u32,
    /// buff_policy.HIGHER: live grants give their maximum instead of their sum.
    higher: bool,
}
struct Span {
    void: bool,
    v: i64,
    start: Dec,
    end: Dec,
    ruin: bool,
}
struct Foe {
    uid: u32,
    key: Rc<str>,
    ep: [i64; 6],
    acc: [i64; 7],
    flags: u8,
    until: [Dec; 7],
    any_until: bool,
    fire: i64,
    /// DEF before every change.
    base: i64,
    /// Faith buff: end, per mille on ATK and DEF.
    blessed: (Dec, i64),
    /// Damage cuts of the boss itself, by code.
    mods: Vec<(usize, i64)>,
    debs: Vec<Deb>,
    spans: Vec<Span>,
    hp: f64,
    hp_max: f64,
    body: Body,
    enemy: i64,
    /// Row of AddRow::nums.
    grade: usize,
    /// One of the group of the start.
    intro: bool,
    /// Was within 10 m of the boss once (near_once).
    entered: bool,
    /// Has not begun an action of its own yet (newborn, last_two).
    fresh: bool,
    loc: (f64, f64, f64),
    /// Place and time of the last look for a member, and where it goes from there.
    aim: Option<[f64; 6]>,
    /// Way of a healer to its own side or of a harpy on the ground: from (x, z), since when, to which x, speed.
    stroll: Option<[f64; 5]>,
    /// Until when the move timer of a healer runs, and how often it was started.
    rest: Dec,
    rests: i64,
    /// Start of the first attack of a harpy (aerial).
    flight: Option<f64>,
    /// Burns laid on it, draws for the end of a petrification, and what it wanted to do in the last one: number, end of its pause for a heal.
    scorch: i64,
    crumbles: i64,
    holds: i64,
    petrified: Option<(i64, Option<Dec>)>,
    /// Threat of each front and back member and when it was counted. Empty = none.
    heat: Vec<(f64, f64)>,
    /// The member its running attack is for.
    struck: Option<usize>,
    /// Attacks started, for the keys of an add's draws, and repeats in a row.
    acts: i64,
    repeats: i64,
    /// Attacks it began while charmed.
    jams: i64,
    pt: (u32, (f64, f64)),
}

/// burn.py: the next second of a burn on enemy n.
struct Scorch {
    n: Id,
    uid: u32,
    token: i64,
    value: i64,
    actor: usize,
    event: String,
    k: i64,
}
/// Place of an action in Air::reach by the mode of a skill cast.
fn action_of(mode: u8) -> usize {
    match mode {
        20 => 2,
        30 => 3,
        _ => 0,
    }
}
struct Done {
    pending: Cell<i64>,
    finished: Cell<bool>,
    consumed: RefCell<Vec<TKey>>,
}
pub struct Cast {
    actor: usize,
    attempt: i64,
    special: bool,
    critical: bool,
    targets: RefCell<Vec<(Id, u32)>>,
    hits: RefCell<Vec<(Id, u32)>>,
    /// repr of the flattened parent tuple, "()" for a root cast
    parent: Rc<str>,
    point: Option<(f64, f64)>,
    /// (x, z) of the caster (fc_place.py). None = estimated from the nearest enemy.
    place: Cell<Option<(f64, f64)>>,
    epoch: u32,
    mode: u8,
    lane: u8,
    /// STACKS, then code 170
    snapshot: [i64; NSTACK + 1],
    spent: Vec<(usize, i64, bool)>,
    /// Members of the chain, for costs that are paid when the projectile is made.
    roster: Rc<[usize]>,
    /// cut_first: the enemies that the action could begin on (fc_place.startable). None = not asked.
    started: Option<Rc<[(Id, u32)]>>,
    done: Rc<Done>,
    /// flight: the enemies that the box of the projectile meets in this frame (sweep).
    only: Option<Rc<[(Id, u32)]>>,
    /// servants: where the statue stands.
    stand: Option<(f64, f64)>,
}
/// Frame, place of the box and whom it meets there for the first time.
type Meets = Vec<(i64, (f64, f64), Vec<Id>)>;
impl Cast {
    /// repr of the parent tuple one level further down.
    fn below(&self, owner: &str, token: &str) -> Rc<str> {
        if self.parent.len() == 2 {
            format!("({owner}, {token})").into()
        } else {
            format!("{}, {owner}, {token})", &self.parent[..self.parent.len() - 1]).into()
        }
    }
    fn plain(actor: usize) -> Cast {
        Cast {
            actor,
            attempt: 0,
            special: false,
            critical: false,
            targets: RefCell::default(),
            hits: RefCell::default(),
            parent: "()".into(),
            point: None,
            place: Cell::new(None),
            epoch: 0,
            mode: 0,
            lane: 2,
            snapshot: [0; NSTACK + 1],
            spent: vec![],
            roster: Rc::from([]),
            started: None,
            only: None,
            stand: None,
            done: Rc::new(Done { pending: Cell::new(0), finished: Cell::new(false), consumed: RefCell::default() }),
        }
    }
}

struct DotTick<'c> {
    actor: usize,
    op: &'c Op,
    ev: Rc<str>,
    j: Id,
    uid: u32,
    token: u32,
    end: Dec,
    value: i64,
    period: Dec,
}
/// summons.MUZZLE: metres from the cannon to its muzzle.
const MUZZLE: f64 = 0.9;
struct Cannon<'c> {
    i: usize,
    serial: Rc<Serial<'c>>,
    shot: i64,
    pos: (f64, f64),
    dest: (f64, f64),
    start: Dec,
    arrival: Dec,
    tick: i64,
    seen: Vec<u32>,
}

/// SP46 callbacks guarded by the phase token.
enum P {
    Summon(i64, u8, Option<i64>, Option<Dec>),
    /// Open key, kind, enemies, grade.
    Create(Rc<str>, u8, Vec<i64>, usize),
    Predation,
    Hide(u8),
    Wait(i64),
    Burn,
    Resume,
    Appeal(bool),
    FaithCheck,
    ScanFaith,
    ApplyFaith(i64),
    AngelSkill,
    AngelLoop,
    Resonate(i64),
    Pulsation,
    Meteor(bool),
    CometLoop,
    Absorb,
    Gospel,
    Bless(bool, usize),
    Step(bool, usize),
    Blow(usize, i64, usize),
    // boss_tab.py
    Row(usize, bool, usize),
    Feed(i64),
    Raise,
    Lower,
    Through,
    CountBurning,
    Drink(i64),
    Kindle(i64),
    Dread,
    Sinner,
    Fanatic,
    Boast,
    Stardust,
    Cure,
    Grace,
    NoFlock,
    Doze,
    MayWake,
}
const DIRECT: u8 = 0;
const SKILL: u8 = 1;
const WITHDRAWAL: u8 = 2;
const NIGHTMARE: u8 = 3;
const SUMMON_KIND: [&str; 4] = ["direct", "skill", "withdrawal", "nightmare"];
/// The group of the start, made once and never requested.
const INTRO: u8 = 4;
/// Index in Rules::safe.
const SKILL_SAFE: usize = 0;
const DOT_SAFE: usize = 1;
const STATE_SAFE: usize = 2;
const SOUL: i64 = 220460402;

enum E<'c> {
    Phase(u8, P),
    Begin(u8),
    Check,
    Entry,
    Break(usize),
    Orb(Dec, i64, &'c str),
    Sync(usize),
    Assault(bool),
    Expire(usize),
    Pay(usize, i64),
    Normal(usize, bool),
    Field(usize, Dec),
    Clip(Rc<Cast>, &'c Op),
    NormalEnd(Rc<Cast>, bool),
    Land(Rc<Cast>, &'c Op),
    Clear(TKey, Dec),
    SkillEnd(Rc<Cast>),
    Mana,
    Personal(usize, Dec),
    Ready(usize),
    Choose,
    Launch(usize, u8, Rc<[usize]>),
    Frozen(usize),
    Strike(&'c Gem, i64, Rc<str>, i64),
    Wind(Rc<str>, i64),
    WindCombo(&'c Gem, Rc<str>),
    CrystalBuff(&'c Gem, Rc<str>, usize),
    Dot(Box<DotTick<'c>>),
    ServantEnd(usize, u32),
    ServantHit(usize, Rc<Serial<'c>>, i64),
    ServantFire(usize, Rc<Serial<'c>>, (f64, f64), i64),
    Cannon(Box<Cannon<'c>>),
    Front(i64),
    Due(usize, i64),
    Kill(usize),
    Spawn(usize),
    Defeat(usize),
    Drop(i64),
    Chase(usize, u32, &'c str, Rc<str>, &'c Append),
    Lost,
    AddAct(Id, u32),
    /// With the metres that it has walked to somebody hurt.
    FirstHeal(Id, u32, f64),
    LandFlight(Id, u32, usize),
    Stir(Id, u32, i64),
    Scorch(Box<Scorch>),
    StatueStart(usize, Rc<Serial<'c>>, i64),
    StatueClip(Rc<Serial<'c>>, Rc<Cast>, &'c Op, i64),
    Mend(Id, u32, Dec),
    MendLand(Id, u32, i64),
    AddBlow(Id, u32, i64, usize),
    Hunger(usize, i64),
    Burning(usize, i64, i64),
    Freeze(usize, i64),
    Recovered(usize, usize, Dec),
    // boss_tab.py
    Statue(i64),
    Aim,
    AimOne(Id, u32),
    Near(Id, u32),
    Edge,
    /// Member, its epoch, target and the key of that.
    MoveOff(usize, u32, Id, Rc<str>),
    Trap(i64),
    EndCut(usize),
    Broken,
    Whole,
    Won,
    BreakOrb(Dec),
}

struct It {
    f: f64,
    p: i32,
    n: u32,
    k: u32,
    t: Dec,
}
impl Ord for It {
    fn cmp(&self, o: &It) -> Ordering {
        // Reversed: BinaryHeap pops the largest.
        let d = o.f - self.f;
        let c = if d.abs() > 1e-7 { d.partial_cmp(&0.0).unwrap() } else { o.t.cmp(self.t) };
        c.then_with(|| o.p.cmp(&self.p)).then_with(|| o.n.cmp(&self.n))
    }
}
impl PartialOrd for It {
    fn partial_cmp(&self, o: &It) -> Option<Ordering> {
        Some(self.cmp(o))
    }
}
impl PartialEq for It {
    fn eq(&self, o: &It) -> bool {
        self.cmp(o) == Ordering::Equal
    }
}
impl Eq for It {}

/// Float in the trace: exact bits.
struct F(f64);
impl Display for F {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        write!(f, "f{:016x}", self.0.to_bits())
    }
}
impl Display for Dec {
    fn fmt(&self, f: &mut fmt::Formatter) -> fmt::Result {
        f.write_str(&self.text())
    }
}
macro_rules! ev {
    ($s:expr, $kind:expr, $actor:expr, $($f:tt)*) => {
        if $s.trace.is_some() {
            let line = format!("{}|{}|{}|{}", $s.now, $kind, $actor, format_args!($($f)*));
            $s.trace.as_mut().unwrap().0.push(line);
        }
    };
}
macro_rules! note {
    ($s:expr, $kind:expr, $($f:tt)*) => {
        if $s.trace.is_some() {
            let line = format!("{}|{}|{}", $s.now, $kind, format_args!($($f)*));
            $s.trace.as_mut().unwrap().1.push(line);
        }
    };
}

/// Who gets the mana of an orb that no member made.
const CLOCK: i64 = -1;
const P_SYNC: i32 = -8;
const P_ASSAULT: i32 = -4;
const P_END: i32 = -2;
const P_PHASE: i32 = 0;
/// .55 and .56 in Python
const P_EDGE: i32 = 1;
const P_NEAR: i32 = 2;
/// .6 in Python, between .5 and 1
const P_MOVE: i32 = 3;
const P_CLOCK: i32 = 4;
const P_AUTO: i32 = 8;
const P_READY: i32 = 10;
const P_NORMAL: i32 = 12;
const P_CLIP: i32 = 16;
const P_FINISH: i32 = 20;
const P_LATE: i32 = 396;
const P_ENTRY: i32 = 404;

/// Priority .4 of the reference.
const P_CUT: i32 = -1;

const NEVER: u32 = u32::MAX;
const ICE: u8 = 0;
const GIA: u8 = 1;
const ANGEL: u8 = 2;
const PURGATORY: u8 = 3;
const COMET: u8 = 4;
const GOSPEL: u8 = 5;
/// Per mille of max HP by faith level, HitRecoverSkillClip of Appeal001A and Appeal001B.
const BLESS: [i64; 6] = [50, 100, 160, 230, 310, 400];

// incoming.py, boss_buffs.py: numbers that stand in the rules themselves.
/// Boss HP loss that removes one ice layer.
const ICE_HP: i64 = 500;
/// Pause before a repeated attack of an add.
const REPEAT_WAIT: Dec = Dec::new(5, -1);
/// A landing box reaches this far past a member's position.
const MEMBER_HALF: f64 = 0.5;
const MARTYR_KILL: i64 = 99_999_999;
/// Freeze, stone, paralysis: no dodge.
const HELPLESS: u8 = 1 << 2 | 1 << 3 | 1 << 4;
const FREEZE: usize = 2;
/// self.phase after line 2.
const ASSAULT: u8 = 3;
const LAST: u8 = 4;
/// Giver of what a boss takes from a member's stats, in the keys of timed buffs.
const BOSS: usize = usize::MAX - 1;

pub struct Outcome {
    /// Weighted over the end window, and the plain sum up to the length of the fight.
    pub boss: (i64, i64),
    pub total: (i64, i64),
    pub recv: Vec<i64>,
    pub points: Vec<i64>,
    pub coeff: Vec<f64>,
    pub presses: Vec<(i64, Vec<i64>)>,
    pub overlap: f64,
    pub tab: Option<Box<TabResult>>,
    pub trace: Option<Box<(Vec<String>, Vec<String>)>>,
}

/// boss_tab.finish. Times in battle seconds.
pub struct TabResult {
    pub won: Option<f64>,
    pub entry: Option<f64>,
    pub broken: Option<f64>,
    pub failed: Option<f64>,
    pub lost: Option<f64>,
    pub stage: i64,
    pub dealt: i64,
    /// Start of the barrier, seconds until it broke.
    pub barriers: Vec<(f64, Option<f64>)>,
    pub fallen: Vec<(i64, f64, i64)>,
    pub down: Vec<i64>,
}

/// combat.damage. `element`: factor left by the target's element resistance.
#[allow(clippy::too_many_arguments)]
fn damage(atk: i64, defense: i64, coef: f64, crit: f64, weak: f64, bucket: f64, content: f64, element: f64) -> i64 {
    (atk.max(1) as f64 / (defense.max(1) as f64).sqrt() * coef * crit * weak * bucket.max(0.0) * content.max(0.0) * element).floor() as i64
}
/// Python 3.12 sum() of floats: compensated.
fn fsum(v: impl IntoIterator<Item = f64>) -> f64 {
    let mut v = v.into_iter();
    let (mut sum, mut c) = (v.next().unwrap_or(0.0), 0.0);
    for x in v {
        let t = sum + x;
        c += if sum.abs() >= x.abs() { (sum - t) + x } else { (x - t) + sum };
        sum = t;
    }
    if c != 0.0 && c.is_finite() { sum + c } else { sum }
}
/// combat.damage on a member. A halved DEF stays a float.
fn enemy_damage(atk: i64, defense: f64, rate: i64, bucket: f64, content: f64) -> i64 {
    (atk.max(1) as f64 / defense.max(1.0).sqrt() * (rate as f64 / 1000.0) * bucket.max(0.0) * content.max(0.0)).floor() as i64
}
fn weak_factor_of(weak: bool, bonus: i64) -> f64 {
    if weak { 1.1 + bonus as f64 / 1000.0 } else { 1.0 }
}
/// crystal.crystal_damage
/// Giver of a crystal's buff in the keys of timed buffs.
const CRYSTAL: usize = usize::MAX;

fn crystal_damage(atk: i64, defense: i64, coef: f64, roll: f64) -> i64 {
    (atk.max(1) as f64 / (defense.max(1) as f64).sqrt() * coef * roll).floor() as i64
}
fn fdiv(a: i64, b: i64) -> i64 {
    a.div_euclid(b)
}
/// spatial.intersects
fn intersects(h: &[f64; 4], origin: (f64, f64), p: (f64, f64), size: (f64, f64)) -> bool {
    let [mode, dx, width, depth] = *h;
    mode == 2.0
        || ((p.0 - origin.0 - dx).abs() <= (width + size.0) / 2.0 + 1e-8
            && (mode == 1.0 || (p.1 - origin.1).abs() <= (depth + size.1) / 2.0 + 1e-8))
}

impl Foe {
    /// status_effects.Landing
    fn active(&self, k: usize, t: Dec) -> bool {
        self.until[k].gt(t)
    }
    fn debuffed(&self, t: Dec) -> bool {
        self.debs.iter().any(|d| t.lt(d.end))
    }
    fn total(&self, code: usize, t: Dec) -> i64 {
        let live = self.debs.iter().filter(|d| d.code == code && t.lt(d.end));
        let own = self.mods.iter().find(|m| m.0 == code).map_or(0, |m| m.1);
        own + live.fold(0, |a, d| if d.higher { a.max(d.v) } else { a + d.v })
    }
    fn rejection(&self, t: Dec) -> i64 {
        (self.total(ix(200), t) - self.total(ix(201), t) + 50 * self.fire.min(10)).clamp(0, 1000)
    }
    /// crystal.Enemy.at -> raw defence, void per mille. `up`: per mille that the enemy adds itself.
    fn at(&self, up: i64, t: Dec) -> (i64, i64) {
        let (mut down, mut void) = (0, 0);
        for s in &self.spans {
            if s.start.le(t) && t.lt(s.end) {
                if s.void {
                    void = void.max(s.v);
                } else {
                    down += s.v;
                }
            }
        }
        (fdiv(self.base * (1000 + up - down), 1000).max(0), void)
    }
    /// crystal.Enemy.add (void_policy = 'higher')
    fn add(&mut self, void: bool, v: i64, start: Dec, end: Dec, ruin: bool) -> bool {
        assert!(v >= 0 && start.le(end), "debuff span");
        if void {
            for s in self.spans.iter_mut().filter(|s| s.void) {
                if s.start.le(start) && start.lt(s.end) {
                    if s.v > v || s.v == v && s.end.ge(end) {
                        return false;
                    }
                    s.end = start;
                }
            }
        }
        self.spans.push(Span { void, v, start, end, ruin });
        true
    }
    fn cleanse(&mut self, t: Dec) {
        for s in &mut self.spans {
            if s.end.gt(t) {
                s.end = t;
            }
        }
        self.debs.clear();
    }
}

impl<'a> W for Ev<'a> {
    fn w(&self, s: &mut String) {
        match self {
            Ev::Text(t) => s.push_str(t),
            Ev::Clip(x, owner) => {
                s.push('(');
                if x.mode != 0 {
                    (x.mode as i64).w(s);
                    s.push_str(", ");
                    s.push_str(LANE[x.lane as usize]);
                    s.push_str(", ");
                }
                x.attempt.w(s);
                s.push_str(", ");
                s.push_str(&x.parent);
                s.push_str(", ");
                s.push_str(owner);
                s.push(')');
            }
            Ev::Skill(i, kind, lane, n, cost) => {
                s.push('(');
                i.w(s);
                s.push_str(", ");
                (*kind as i64).w(s);
                s.push_str(", ");
                s.push_str(LANE[*lane as usize]);
                s.push_str(", ");
                n.w(s);
                if let Some((k, v)) = cost {
                    s.push_str(", ");
                    k.w(s);
                    s.push_str(", ");
                    v.w(s);
                }
                s.push(')');
            }
            Ev::Token(..) => unreachable!("token needs the party"),
            _ => self.rest(s),
        }
    }
}
impl Ev<'_> {
    fn rest(&self, s: &mut String) {
        match self {
            Ev::Named(a, i, n) => {
                s.push_str("('");
                s.push_str(a);
                s.push_str("', ");
                i.w(s);
                s.push_str(", ");
                n.w(s);
                s.push(')');
            }
            Ev::Path(i, a, n) => {
                s.push('(');
                i.w(s);
                s.push_str(", '");
                s.push_str(a);
                s.push_str("', ");
                n.w(s);
                s.push(')');
            }
            Ev::Gear(k, e, t) => {
                for (a, b) in [("(", k), (", ", e), (", ", t)] {
                    s.push_str(a);
                    s.push_str(b);
                }
                s.push(')');
            }
            Ev::Shot(t, n) => {
                s.push('(');
                s.push_str(t);
                s.push_str(", ");
                n.w(s);
                s.push(')');
            }
            Ev::Start(i, k) => {
                s.push_str("('start', ");
                if let Some(i) = i {
                    i.w(s);
                    s.push_str(", ");
                }
                s.push_str(k);
                s.push(')');
            }
            _ => unreachable!(),
        }
    }
    /// Full writer: member numbers come from the card.
    fn put(&self, c: &Card, s: &mut String) {
        match self {
            Ev::Token(topic, who, e, cause) => {
                s.push_str("('");
                s.push_str(topic.name());
                s.push_str("', ");
                who.put(c, s);
                s.push_str(", ");
                e.put(c, s);
                s.push_str(", ");
                cause.put(c, s);
                s.push(')');
            }
            Ev::Recv(src, e, i, k) => {
                s.push('(');
                s.push_str(src);
                s.push_str(", ");
                e.put(c, s);
                s.push_str(", ");
                i.w(s);
                s.push_str(", ");
                k.w(s);
                s.push(')');
            }
            Ev::Hit(e, key) => {
                s.push('(');
                e.put(c, s);
                s.push_str(", ");
                s.push_str(key);
                s.push(')');
            }
            Ev::Rec(i, e, j) => {
                s.push('(');
                i.w(s);
                s.push_str(", ");
                e.put(c, s);
                s.push_str(", ");
                j.w(s);
                s.push(')');
            }
            Ev::Death(key, e) => {
                s.push_str("('death', ");
                s.push_str(key);
                s.push_str(", ");
                match e {
                    Some(e) => e.put(c, s),
                    None => s.push_str("None"),
                }
                s.push(')');
            }
            _ => self.w(s),
        }
    }
    fn text(&self, c: &Card) -> Rc<str> {
        if let Ev::Text(t) = self {
            return (*t).into();
        }
        let mut s = String::with_capacity(160);
        self.put(c, &mut s);
        s.into()
    }
}
impl Who {
    fn put(&self, c: &Card, s: &mut String) {
        match self {
            Who::M(i) => c.ids[*i].w(s),
            Who::Lane(l) => s.push_str(LANE[*l as usize]),
            Who::None => s.push_str("None"),
        }
    }
    fn text(&self, c: &Card) -> String {
        let mut s = String::new();
        self.put(c, &mut s);
        s
    }
}

/// Value of a notification: an integer, or a Decimal HP / damage.
#[derive(Clone, Copy)]
enum Num {
    I(i64),
    D(Dec),
}
impl Num {
    fn lt(self, v: i64) -> bool {
        match self {
            Num::I(x) => x < v,
            Num::D(x) => x.lt(Dec::int(v)),
        }
    }
    fn gt(self, v: i64) -> bool {
        match self {
            Num::I(x) => x > v,
            Num::D(x) => x.gt(Dec::int(v)),
        }
    }
    fn int(self) -> i64 {
        match self {
            Num::I(x) => x,
            Num::D(_) => panic!("integer notification expected"),
        }
    }
}

/// Optional arguments of notify_db.
struct Note<'a> {
    recipient: Option<usize>,
    value: Num,
    origin: Option<usize>,
    code: Option<usize>,
    effect: Option<i64>,
    amount: i64,
    roster: &'a [usize],
    link: Option<usize>,
    critical: bool,
}
impl Default for Note<'_> {
    fn default() -> Self {
        Note {
            recipient: None,
            value: Num::I(0),
            origin: None,
            code: None,
            effect: None,
            amount: 0,
            roster: &[],
            link: None,
            critical: false,
        }
    }
}

const RECEIVE: [Topic; 5] = [
    Topic::ReceiveBuff,
    Topic::ReceiveBuffAlly,
    Topic::ReceiveBuffOtherAlly,
    Topic::ReceiveBuffFromOtherAlly,
    Topic::ReceiveBuffExceptAbility,
];
const CANNON_SRC: &str = "'1300014/ctx0/3104'";
const D10: Dec = Dec::int(10);
const D1000: Dec = Dec::int(1000);

impl<'c> Sim<'c> {
    // ---- setup (db_engine.Simulation.__init__ / run) -------------------------------------------

    pub fn new(c: &'c Card, pattern: Option<usize>, hold: bool, seed: i64, trace: bool, strength: i64) -> Sim<'c> {
        assert!(strength == 0 || strength > 0 && c.tab.is_some(), "unsupported: strength without the boss tab");
        let strength = if strength == 0 { c.strength } else { strength };
        assert!(c.patterned == pattern.is_some(), "card and pattern");
        let tab = c.tab.as_deref();
        assert!(tab.is_none_or(|t| pattern == Some(t.index)), "unsupported: a card of the boss tab on another boss");
        let pat = pattern.map(|p| tab.map_or(&c.ctx.patterns[p], |t| &t.pattern));
        let kind = pat.map_or(9, |p| match p.name.as_str() {
            "빙하" => ICE,
            "기아" => GIA,
            "천사" => ANGEL,
            "연옥" => PURGATORY,
            "혜성" => COMET,
            "복음" => GOSPEL,
            n => panic!("unsupported: pattern {n}"),
        });
        let n = c.n;
        let mem = |i: usize| Mem {
            gauge: Dec::ZERO,
            hp: D1000,
            here: true,
            stacks: [0; NSTACK],
            st: None,
            busy: Dec::ZERO,
            action_until: Dec::ZERO,
            immune: Dec::ZERO,
            grudge: vec![],
            waiting: Dec::ZERO,
            spot: None,
            walking: false,
            rest: 0.0,
            going_back: false,
            walks: 0,
            away: None,
            doing: None,
            chain_until: None,
            tail: Dec::ZERO,
            due: None,
            normal_due: None,
            epoch: 0,
            latest: 0,
            invincible: Dec::ZERO,
            every: None,
            from: Dec::ZERO,
            follower: false,
            waiter: false,
            cur: Cur { count: 1, pending: None, active: 0, remaining: c.prof[i].plan.combo[1], decay: 0, summoned: false },
            servant: None,
            timed: vec![],
            attempt: [0; 2],
            emit: [0; 2],
            skill: vec![],
            cost: vec![],
            raid: Hurt::default(),
        };
        let mut s = Sim {
            c,
            party: c.party.iter().map(|x| x.map(|v| fdiv(v * strength, 1000))).collect(),
            pat,
            kind,
            hold_adds: hold,
            seed,
            open: format!("({seed}, ('dbfx.v1', "),
            buf: String::with_capacity(512),
            now: Dec::ZERO,
            nowf: 0.0,
            now_id: 0,
            end: c.limit,
            q: BinaryHeap::with_capacity(256),
            slab: Vec::with_capacity(256),
            free: vec![],
            seq: 0,
            local: None,
            scorching: false,
            anim: Dec::ZERO,
            nc: c.nc,
            base: vec![0; n * c.nc],
            vals: vec![0; n * c.nc],
            temp: vec![0; n * c.nc],
            on: vec![true; c.items.len()],
            inst: vec![true; c.installs.len()],
            m: (0..n).map(mem).collect(),
            foes: vec![],
            order: vec![],
            live: Ids::new(),
            live_ver: 0,
            adds: vec![],
            boss_in: true,
            entry_queued: false,
            entered: false,
            uid: 0,
            phase: 0,
            faith: tab.map_or(0, |t| t.faith),
            hellfire: 0,
            // Its second resonance level starts with 10 stacks.
            resonance: if c.resonance == 0 && pat.is_some_and(|p| p.name == "혜성") { 10 } else { c.resonance },
            satiety: 0,
            waiting: false,
            held_kind: NEVER as u8,
            summon_no: vec![],
            origin: (6.5, 1.5),
            motion: 0,
            move_start: 0.0,
            pose_gen: 0,
            pose_at: (NEVER, 0),
            pose_v: (0.0, 0.0, false),
            boss_pt: (NEVER, (0.0, 0.0)),
            cand_at: (NEVER, 0, 0),
            cand: Ids::new(),
            mana: c.start_mana,
            edge_x: None,
            timer_origin: {
                let name = pat.map_or("", |p| p.name.as_str());
                Dec::ZERO.sub(c.pre_battle.iter().find(|x| x.0 == name).expect("pre-battle time").1.expect("unsupported: pre-battle time above 30 s"))
            },
            auto: false,
            auto_pause: Dec::ZERO,
            cooldown: Dec::ZERO,
            second: false,
            front_due: 0,
            poll: Dec::ZERO,
            tick_auto: false,
            press_no: [0; 2],
            grant: 0,
            spawn_no: vec![],
            wave_no: vec![0; c.waves.iter().map(|w| w.slot + 1).max().unwrap_or(0)],
            once: 0,
            active: vec![false; c.listeners.len()],
            used: vec![0; c.listeners.len()],
            progress: vec![0; c.listeners.len()],
            boss: Score::default(),
            total: Score::default(),
            recv: vec![0; n * n],
            points: vec![0; n],
            coeff: vec![0.0; n],
            seen: HashSet::new(),
            presses: vec![],
            layers: vec![],
            raid: None,
            measure: c.incoming.is_some_and(|x| x[3] & 2 != 0),
            acts: vec![],
            idle: Dec::ZERO,
            normal_end: Dec::ZERO,
            ice: 0,
            punished: vec![],
            marked: None,
            taken: vec![],
            rolled: HashMap::new(),
            member_hits: false,
            reduction: 0.0,
            shells: vec![],
            sat: 0,
            sat_since: Dec::ZERO,
            blizzard: false,
            peace: false,
            chains: vec![],
            foe_db: tab.map_or(&c.ctx.foes, |t| &t.foes),
            raiders: tab.map_or(&c.ctx.raiders, |t| &t.raiders),
            soul: tab.map_or(SOUL, |t| t.soul),
            tab,
            t: Stage::default(),
            trace: trace.then(Default::default),
        };
        for i in 0..if c.follow { c.field } else { 0 } {
            if c.prof[i].plan.healer {
                let x = s.priority(c.ids[i], "'follow'", &Ev::Text("'interval'"), c.ids[i], "select");
                s.m[i].every = Some(Dec::int(800 + (401.0 * x) as i64).divi(1000));
            }
        }
        s.member_hits = c.incoming.is_some();
        // Measuring changes nothing in the fight, so only a trace runs it. The boss's own changes always count.
        // Attacks that only measure change nothing, unless the members look at who strikes or acts.
        let aim = &c.common.aim;
        let watched = aim.newborn || aim.last_two || aim.hate.is_some() || aim.add_heal.is_some() || aim.near_once || aim.aerial.is_some();
        if c.buffs || c.incoming.is_some() && (!s.measure || trace || watched) {
            let raid = pat.expect("pattern").raid.as_ref().expect("unsupported: no enemy attack table");
            s.acts = vec![0; raid.acts.len()];
            s.raid = Some(raid);
        }
        for k in 0..c.installs.len() {
            let (a, p, effect, key) = &c.installs[k];
            s.inst[k] = s.chance(c.ids[*a], *effect, key, &Ev::Text("('install', 0)"), "ability", c.ids[*a], *p);
        }
        for (k, it) in c.items.iter().enumerate() {
            s.on[k] = it.install.is_none_or(|x| s.inst[x]);
        }
        s.refresh();
        // Enemies
        if let Some(p) = pat {
            let body = s.foe_db[&p.instance].body;
            s.put_foe(0, format!("('{}', 'body')", p.name).into(), p.ep, c.line, body, p.instance);
            s.live = Ids::one(0);
            s.body_defense();
        } else {
            for (k, w) in c.waves.iter().enumerate() {
                if c.early == Some(k) {
                    s.spawn(k);
                } else {
                    s.at(w.t, w.pri, if w.defeat { E::Defeat(k) } else { E::Spawn(k) });
                }
            }
            for &j in &c.live {
                let key = if j == 0 { "(None, 'body')".to_string() } else { format!("('synthetic', {j})") };
                s.put_foe(j as Id, key.into(), c.ep, c.line, Body { b: [1.0, 1.0, 0.0], attack: [0.0; 5] }, 0);
                s.live.push(j as Id);
            }
            s.boss_in = false;
        }
        // init_state
        for &(i, v) in &c.hp {
            s.set_hp(i, v, Dec::int(1));
        }
        for &(i, code, k) in &c.crests {
            if k != 0 && !s.m[i].hp.is_zero() {
                s.change(i, code, k);
            }
        }
        let mut cuts: Vec<(i64, usize, Dec)> = vec![];
        for &(i, a, b) in &c.windows {
            for t in [a, b] {
                if !cuts.iter().any(|x| x.1 == i && x.2.eq(t)) {
                    cuts.push((c.ids[i], i, t));
                }
            }
        }
        cuts.sort_by(|x, y| x.0.cmp(&y.0).then_with(|| x.2.cmp(y.2)));
        for (_, i, t) in cuts {
            if t.is_zero() {
                s.m[i].here = false;
            } else {
                s.at(t, P_SYNC, E::Sync(i));
            }
        }
        s.refresh();
        if let Some((a, b)) = c.assault {
            s.at(a, P_ASSAULT, E::Assault(true));
            s.at(b, P_ASSAULT, E::Assault(false));
        }
        for i in 0..n {
            s.cursor_reset(i);
        }
        if let Some(i) = c.blue {
            let k = TKey { j: i, code: ix(170), actor: i, own: c.blue_owner, src: Src::Plain };
            s.put_timed(k, 1, Dec::ZERO, false);
        }
        s
    }

    /// db_engine.before_battle: scene entry to 6:00. Only timers, their effects and running buffs move.
    fn before_battle(&mut self) {
        let c = self.c;
        let on = self.on.clone();
        for (k, it) in c.items.iter().enumerate() {
            self.on[k] &= it.built_in;
        }
        self.refresh();
        self.set_now(self.timer_origin);
        for k in 0..c.starts.len() {
            if c.starts[k].period != 0 && c.starts[k].install.is_none_or(|x| self.inst[x]) {
                self.periodic(k, 1);
            }
        }
        self.start_timers();
        while self.q.peek().is_some_and(|top| top.t.c < 0) {
            let it = self.q.pop().unwrap();
            self.set_now(it.t);
            let e = self.take(it.k);
            self.exec(e);
        }
        self.set_now(Dec::ZERO);
        self.on = on;
        self.refresh();
        // Nobody can lose HP before 0, so this healing protects nothing.
        self.recv.fill(0);
        self.points.fill(0);
        self.coeff.fill(0.0);
    }
    fn set_now(&mut self, t: Dec) {
        if !t.eq(self.now) {
            self.now_id += 1;
            self.nowf = t.f64();
            self.now = t;
        }
    }

    pub fn run(mut self) -> Outcome {
        let c = self.c;
        if !self.timer_origin.is_zero() {
            self.before_battle();
        }
        if self.pat.is_some() {
            if self.kind == PURGATORY {
                self.set_fire(c.hellfire);
            }
            self.at(Dec::ZERO, P_PHASE, E::Begin(1));
        }
        for (k, it) in c.items.iter().enumerate() {
            if self.on[k] && it.duration != 0 {
                self.at(Dec::int(it.duration).divi(1000), P_END, E::Expire(k));
            }
        }
        for (k, x) in c.starts.iter().enumerate() {
            if x.install.is_none_or(|x| self.inst[x]) {
                if x.period != 0 {
                    if self.timer_origin.is_zero() {
                        self.periodic(k, 1);
                    }
                } else {
                    self.start_effect(k);
                }
            }
        }
        self.start_listeners();
        for (i, l) in &c.gear_start {
            if self.present(*i) {
                for j in 0..c.n {
                    if self.present(j) && matches(&c.prof, *i, j, &l.dst) {
                        for o in &l.outs {
                            self.apply_subscription(*i, l, mid(j), o, 1, &Ev::Start(Some(c.ids[*i]), &l.tag.key_r));
                        }
                    }
                }
            }
        }
        self.begin_actions();
        self.begin_skills();
        while let Some(top) = self.q.peek() {
            if top.t.gt(self.end) {
                break;
            }
            let it = self.q.pop().unwrap();
            self.set_now(it.t);
            let e = self.take(it.k);
            self.exec(e);
        }
        let overlap = self.overlap();
        self.taken_notes();
        let tab = self.tab.map(|_| Box::new(self.tab_result()));
        Outcome {
            boss: self.boss.close(c),
            total: self.total.close(c),
            recv: self.recv,
            points: self.points,
            coeff: self.coeff,
            presses: self.presses,
            overlap,
            tab,
            trace: self.trace,
        }
    }

    fn take(&mut self, k: u32) -> E<'c> {
        self.free.push(k);
        self.slab[k as usize].take().expect("queue slot")
    }
    fn item(&mut self, t: Dec, p: i32, e: E<'c>) -> It {
        let k = match self.free.pop() {
            Some(k) => {
                self.slab[k as usize] = Some(e);
                k
            }
            None => {
                self.slab.push(Some(e));
                self.slab.len() as u32 - 1
            }
        };
        self.seq += 1;
        It { f: t.approx(), p, n: self.seq, k, t }
    }
    fn at(&mut self, t: Dec, p: i32, e: E<'c>) {
        let it = self.item(t, p, e);
        self.q.push(it);
    }
    /// skill_runtime.queue_clip
    fn queue_clip(&mut self, delay: Dec, e: E<'c>) {
        assert!(delay.c >= 0, "negative offset");
        if self.local.is_none() {
            self.at(self.now.add(delay), P_CLIP, e);
        } else {
            let it = self.item(self.anim.add(delay), 0, e);
            self.local.as_mut().unwrap().push(it);
        }
    }

    fn exec(&mut self, e: E<'c>) {
        match e {
            E::Phase(phase, p) => {
                if self.phase == phase {
                    self.pattern_call(p)
                }
            }
            E::Begin(p) => self.begin(p),
            E::Check => self.check_clear(true),
            E::Entry => self.enter_line_three(),
            E::Orb(v, CLOCK, src) => self.mana_delta(v, "clock", src),
            E::Orb(v, who, src) => self.mana_delta(v, who, src),
            E::Break(k) => self.mana_delta(self.c.break_mana[k].1, "clock", "assault_break"),
            E::Sync(i) => self.sync_presence(i),
            E::Assault(enter) => self.phase_flags(if enter { 28 } else { 0 }, enter),
            E::Expire(k) => {
                self.on[k] = false;
                self.refresh();
            }
            E::Pay(k, n) => {
                self.start_effect(k);
                self.periodic(k, n + 1);
            }
            E::Normal(i, assist) => self.start_normal(i, assist),
            E::Field(i, t) => {
                if self.m[i].normal_due.is_some_and(|d| d.eq(t)) {
                    self.m[i].normal_due = None;
                    self.start_normal(i, false);
                }
            }
            E::Clip(x, op) => self.dispatch_clip(&x, op),
            E::NormalEnd(x, assist) => self.finish_normal(&x, assist),
            E::Land(x, op) => self.receive_projectile(&x, op),
            E::Clear(k, end) => self.clear_clip(k, end),
            E::SkillEnd(x) => self.finish_skill(&x),
            E::Mana => self.mana_tick(),
            E::Personal(i, t) => {
                if self.m[i].due.is_some_and(|d| d.eq(t)) {
                    if self.present(i) {
                        self.charge(i, self.c.time_gain, "time");
                    }
                    self.set_tick(i, t.add(self.c.charge_tick));
                }
            }
            E::Ready(i) => self.ready_skill(i),
            E::Choose => self.choose_chain(),
            E::Launch(i, lane, ids) => self.launch(i, 30, lane, &ids),
            E::Frozen(i) => {
                if self.present(i) {
                    self.charge(i, self.c.time_gain, "fc_time");
                }
            }
            E::Strike(gem, rank, key, n) => self.crystal_strike(gem, rank, &key, n),
            E::Wind(key, atk) => self.wind_append(&key, atk),
            E::WindCombo(gem, key) => self.wind_combo(gem, &key),
            E::CrystalBuff(gem, key, count) => self.crystal_buff(gem, &key, count),
            E::Dot(d) => self.dot(d),
            E::ServantEnd(i, uid) => self.end_servant(i, Some(uid)),
            E::ServantHit(i, s, shot) => self.servant_attack(i, s, shot),
            E::StatueStart(i, s, shot) => self.statue_start(i, s, shot),
            E::StatueClip(s, x, op, shot) => self.statue_clip(s, x, op, shot),
            E::Stir(n, uid, token) => self.stir(n, uid, token),
            E::Scorch(x) => self.scorch_tick(x),
            E::ServantFire(i, s, pos, shot) => self.servant_fire(i, s, pos, shot),
            E::Cannon(x) => self.cannon_tick(x),
            E::Front(n) => self.front_trial(n),
            E::Due(k, n) => {
                let (o, ..) = self.c.listeners[k];
                let key = format!("({}, {n})", self.c.listener(k).tag.key_r);
                self.notify(Topic::Duration, Who::M(o), &Ev::Text(&key), Note { link: Some(k), ..Note::default() });
                self.schedule_duration(k, n + 1);
            }
            E::Kill(k) => {
                let (_, i, num) = &self.c.kills[k];
                self.kill_notice(Some(*i), &Ev::Text(&format!("('explicit', {num})")));
            }
            E::Spawn(k) => self.spawn(k),
            E::Defeat(k) => self.defeat(k),
            E::Drop(energy) => self.mana_delta(Dec::int(energy).divi(1000), "clock", "enemy_drop"),
            E::Chase(i, epoch, key, ev, a) => self.chase(i, epoch, key, &ev, a),
            E::Lost => self.check_defeat(),
            E::AddAct(n, uid) => self.add_attack(n, uid),
            E::FirstHeal(n, uid, walked) => self.first_heal(n, uid, walked),
            E::Mend(n, uid, ready) => self.add_mend(n, uid, ready),
            E::LandFlight(n, uid, part) => self.land_flight(n, uid, part),
            E::MendLand(n, uid, serial) => self.mend_land(n, uid, serial),
            E::AddBlow(n, uid, serial, k) => self.add_land(n, uid, serial, k),
            E::Hunger(i, token) => self.hunger_tick(i, token),
            E::Burning(i, token, left) => self.burn_tick(i, token, left),
            E::Freeze(i, n) => self.freeze_cost(i, n),
            E::Recovered(i, k, end) => {
                if self.m[i].raid.until[k].eq(end) {
                    self.m[i].raid.ail &= !(1 << k);
                }
            }
            E::Statue(n) => self.statue(n),
            E::Aim => self.aim(),
            E::AimOne(n, uid) => self.aim_one(n, uid),
            E::Near(n, uid) => self.near_look(n, uid),
            E::Edge => self.mark_edge(),
            E::MoveOff(i, epoch, j, key) => self.move_off(i, epoch, j, &key),
            E::Trap(n) => self.trap(n),
            E::EndCut(code) => self.end_cut(code),
            E::Broken => self.break_assault(),
            // After the hits of the same instant.
            E::Whole => {
                if self.phase == ASSAULT && !self.t.break_queued {
                    self.t.failed = Some(self.now);
                    note!(self, "assault_failed", "");
                    self.q.clear();
                }
            }
            E::Won => {
                self.t.won = Some(self.now);
                note!(self, "won", "");
                self.q.clear();
            }
            E::BreakOrb(v) => self.mana_delta(v, "clock", "assault_break"),
        }
    }

    // ---- draws (draws.py, status_effects.Streams) ----------------------------------------------

    fn draw(&mut self, f: impl FnOnce(&Card, &mut String)) -> f64 {
        let mut b = std::mem::take(&mut self.buf);
        b.clear();
        b.push_str(&self.open);
        f(self.c, &mut b);
        b.push_str("), 0)");
        let x = unit(word(b.as_bytes()));
        self.buf = b;
        x
    }
    /// The threshold draw is stateless, so certain outcomes skip the hash.
    #[allow(clippy::too_many_arguments)]
    fn chance(&mut self, actor: impl W, effect: impl W, src: &str, ev: &Ev, purpose: &str, target: impl W, threshold: i64) -> bool {
        let scale = if purpose == "target" { 100 } else { 1000 };
        if threshold <= 0 {
            return false;
        }
        if threshold >= scale {
            return true;
        }
        let x = self.draw(|c, s| {
            actor.w(s);
            s.push_str(", ");
            effect.w(s);
            s.push_str(", ");
            s.push_str(src);
            s.push_str(", ");
            ev.put(c, s);
            s.push_str(", '");
            s.push_str(purpose);
            s.push_str("', ");
            target.w(s);
        });
        ((x * scale as f64) as i64) < threshold
    }
    fn priority(&mut self, actor: impl W, src: &str, ev: &Ev, target: impl W, purpose: &str) -> f64 {
        self.draw(|c, s| {
            actor.w(s);
            s.push_str(", ");
            s.push_str(src);
            s.push_str(", ");
            ev.put(c, s);
            s.push_str(", '");
            s.push_str(purpose);
            s.push_str("', ");
            target.w(s);
        })
    }
    fn roll(&mut self, actor: impl W, src: &str, ev: &Ev, target: &str, purpose: &str) -> f64 {
        if self.c.damage_roll {
            0.95 + 0.1 * self.priority(actor, src, ev, target, purpose)
        } else {
            1.0
        }
    }
    /// Streams.crit. `path` is the text of the path element.
    fn crit(&self, i: usize, path: &str, attempt: i64, p: i64) -> bool {
        if p <= 0 {
            return false;
        }
        if p >= 999 {
            return true;
        }
        let key = format!("('crit/{}/{}', ({path},), {attempt})", self.seed, self.c.ids[i]);
        (unit(word(key.as_bytes())) * 1000.0) as i64 <= p
    }

    // ---- channels (effect_ir.Channels) ---------------------------------------------------------

    fn v(&self, i: usize, code: usize) -> i64 {
        self.vals[i * self.nc + code]
    }
    fn stk(&self, i: usize, code: usize) -> i64 {
        if code < NSTACK {
            self.m[i].stacks[code]
        } else {
            0
        }
    }
    fn present(&self, i: usize) -> bool {
        self.m[i].here && !self.c.windows.iter().any(|w| w.0 == i && w.1.le(self.now) && self.now.lt(w.2))
    }
    fn test(&self, a: usize, i: usize, t: &Test) -> bool {
        match *t {
            Test::HasBuff(k, n) => self.stk(a, k) >= n,
            Test::HpLe(v) => self.m[a].hp.le(Dec::int(v)),
            Test::HpGe(v) => self.m[a].hp.ge(Dec::int(v)),
            Test::TargetHpGe(v) => self.m[i].hp.ge(Dec::int(v)),
            Test::Element(v) => v & (1 << self.c.prof[i].element) != 0,
            Test::Row(v) => v & (1 << self.c.prof[i].row) != 0,
        }
    }
    fn factor(&self, it: &Item) -> i64 {
        if !self.m[it.a].here || !self.m[it.i].here {
            return 0;
        }
        if let Scale::Party { include, limited, cap } = it.scale {
            let count = if it.cond.is_empty() {
                self.m.iter().filter(|m| m.here).count() as i64 - i64::from(!include)
            } else {
                (0..self.c.n)
                    .filter(|&j| self.m[j].here && (include || it.a != j) && it.cond.iter().all(|t| self.test(it.a, j, t)))
                    .count() as i64
            };
            return if limited { count.min(cap) } else { count };
        }
        if !it.cond.iter().all(|t| self.test(it.a, it.i, t)) {
            return 0;
        }
        match it.scale {
            Scale::Stack(k) => self.stk(it.a, k),
            Scale::Hp(lo, hi, a, b) if self.c.common.foes.hp_link => {
                (a + (self.m[it.a].hp.f64().max(lo).min(hi) - lo) / (hi - lo) * (b - a) + 1e-6).floor() as i64
            }
            Scale::Hp(..) => 0,
            _ => 1,
        }
    }
    fn source(&mut self, k: usize) {
        let c = self.c;
        let ((i, code), items) = &c.sources[k];
        let mut value = 0;
        for &x in items {
            if self.on[x] {
                let v = c.items[x].v * self.factor(&c.items[x]);
                value = if c.flags[*code].higher { value.max(v) } else { value + v };
            }
        }
        self.base[i * self.nc + code] = value;
        self.merge(*i, *code);
    }
    fn refresh(&mut self) {
        for k in 0..self.c.sources.len() {
            self.source(k);
        }
        self.m.iter_mut().for_each(|m| m.st = None);
    }
    fn merge(&mut self, i: usize, code: usize) {
        let k = i * self.nc + code;
        let (t, b) = (self.temp[k], self.base[k]);
        self.vals[k] = if self.c.flags[code].higher { t.max(b) } else { t + b };
        self.m[i].st = None;
    }
    fn set_temp(&mut self, i: usize, code: usize, v: i64) {
        self.temp[i * self.nc + code] = v;
        self.merge(i, code);
    }
    /// channel = stack index, or 7 for HP
    fn invalidate(&mut self, i: usize, channel: usize) {
        for &k in &self.c.depends[i * 8 + channel] {
            self.source(k);
        }
    }
    fn set_hp(&mut self, i: usize, hp: Dec, maximum: Dec) {
        assert!(hp.c >= 0 && hp.le(maximum) && maximum.c > 0, "HP");
        self.m[i].hp = hp.muli(1000).div(maximum);
        let alive = !hp.is_zero();
        if alive != self.m[i].here {
            self.m[i].here = alive;
            self.refresh();
        } else {
            self.invalidate(i, 7);
        }
    }
    fn change(&mut self, i: usize, k: usize, amount: i64) -> bool {
        assert!(k < NSTACK, "stack code");
        let two = k < 2;
        if two && self.m[i].stacks[1 - k] != 0 {
            return false;
        }
        let count = self.m[i].stacks[k] + amount;
        assert!(count >= 0, "negative stack");
        self.m[i].stacks[k] = if two { count.min(20) } else { count };
        self.m[i].st = None;
        self.invalidate(i, k);
        true
    }
    fn stats(&mut self, i: usize) -> Stats {
        if let Some(s) = self.m[i].st {
            return s;
        }
        let (p, own) = (&self.c.prof[i], &self.party[i]);
        let b = |k: usize| self.vals[i * self.nc + k];
        let d = fdiv(own[1] * (1000 + b(ix(20)) - b(ix(21))), 1000);
        let st = &self.m[i].stacks;
        let crest = self.c.common.crest;
        let s = Stats {
            atk: fdiv(own[0] * (1000 + b(ix(10)) - b(ix(11)) + b(ix(14)) + crest * st[IMPACT]), 1000) + fdiv(d * b(ix(160)), 1000),
            defence: d,
            hp: fdiv(own[2] * (1000 + b(ix(80)) - b(ix(81))), 1000).max(1),
            crit: p.crit + b(ix(30)) - b(ix(31)) + crest * st[PASSION] + self.c.common.bond.get(i).map_or(0, |b| b.0),
            crit_damage: p.crit_damage + b(ix(32)) - b(ix(33)),
            dodge: p.dodge + b(ix(70)),
            eff: b(ix(120)) - b(ix(121)) + 10 * (st[PASSION] + st[IMPACT]).min(20),
        };
        self.m[i].st = Some(s);
        s
    }
    /// clip_dispatch.attack_stat
    fn attack_stat(&mut self, i: usize) -> i64 {
        self.stats(i).atk
    }

    // ---- start effects (db_engine) -------------------------------------------------------------

    fn start_effect(&mut self, k: usize) {
        let c = self.c;
        let x = &c.starts[k];
        let i = x.i;
        if !self.m[i].here || !self.m[x.a].here {
            return;
        }
        match &x.give {
            Give::Mana(v) => {
                let v = self.gear_mana(i, *v);
                self.mana_orb(v, c.ids[x.a], &x.key_r);
            }
            Give::Charge(v) => {
                let Some(g) = c.prof[i].gauge else { return };
                let base = Dec::int(fdiv(g * v, 1000));
                let eff = self.stats(i).eff;
                let value = self.bonded(i, base.muli(1000 + eff).divi(1000));
                self.m[i].gauge = self.m[i].gauge.add(value);
            }
            Give::Value(code, v) => {
                assert!(*code < NSTACK, "start channel");
                self.stack(i, *code, *v, &x.key_r, &Ev::Start(None, &x.key_r), x.a, Some(x.effect));
            }
            Give::Rule(..) => unreachable!(),
        }
    }
    fn periodic(&mut self, k: usize, n: i64) {
        let frames = n * self.c.starts[k].period * 60 / 1000 + 1;
        self.at(self.timer_origin.add(Dec::int(frames).divi(60)), P_CLOCK, E::Pay(k, n));
    }
    /// gear_runtime.gear_mana
    fn gear_mana(&self, i: usize, v: Dec) -> Dec {
        match self.v(i, ix(190)) {
            0 => v,
            b => v.muli(1000 + b.max(0)).divi(1000),
        }
    }

    // ---- presence (db_contract.StateEvents) ----------------------------------------------------

    fn sync_presence(&mut self, i: usize) {
        let alive =
            !self.m[i].hp.is_zero() && !self.c.windows.iter().any(|w| w.0 == i && w.1.le(self.now) && self.now.lt(w.2));
        if alive != self.m[i].here {
            self.m[i].here = alive;
            self.refresh();
            if alive {
                self.cursor_choose(i);
            } else {
                self.m[i].epoch += 1;
                self.m[i].busy = self.now;
                self.leave(i);
                self.wake_followers();
            }
        }
    }
    /// The second HP line is gone: assault entry, once per battle, after everything else at that instant.
    fn enter_line_three(&mut self) {
        if self.entered {
            return;
        }
        self.entered = true;
        self.t.entry = Some(self.now);
        let (now, line, cleanse) = (self.now, self.c.line, self.c.entry_cleanse);
        let f = self.foe_mut(0);
        f.hp = line;
        if cleanse {
            f.cleanse(now);
        }
        note!(self, "assault_entry", "{}", cleanse as u8);
        if let Some(tab) = self.tab {
            self.enter_assault(tab);
        }
    }
    fn phase_flags(&mut self, flags: u8, cleanse: bool) {
        let now = self.now;
        let f = self.foes[0].as_mut().expect("boss body");
        f.flags = flags;
        if cleanse {
            f.cleanse(now);
        }
        note!(self, "landing_flags", "{flags}|{}", cleanse as u8);
    }

    // ---- enemies -------------------------------------------------------------------------------

    fn put_foe(&mut self, j: Id, key: Rc<str>, ep: [i64; 6], hp: f64, body: Body, enemy: i64) {
        self.uid += 1;
        let k = j as usize;
        while self.foes.len() <= k {
            self.foes.push(None);
        }
        self.foes[k] = Some(Foe {
            uid: self.uid,
            key,
            ep,
            acc: [0; 7],
            flags: 0,
            until: [Dec::ZERO; 7],
            any_until: false,
            fire: 0,
            base: self.c.defense,
            blessed: (Dec::ZERO, 0),
            mods: vec![],
            debs: vec![],
            spans: vec![],
            hp,
            hp_max: hp,
            body,
            enemy,
            grade: 0,
            intro: false,
            entered: false,
            fresh: false,
            loc: (0.0, 0.0, 0.0),
            aim: None,
            stroll: None,
            rest: Dec::ZERO,
            rests: 0,
            flight: None,
            scorch: 0,
            crumbles: 0,
            holds: 0,
            petrified: None,
            heat: vec![],
            struck: None,
            acts: 0,
            repeats: 0,
            jams: 0,
            pt: (NEVER, (0.0, 0.0)),
        });
        if self.pat.is_none() {
            self.order.push(j);
        }
    }
    fn foe(&self, j: Id) -> &Foe {
        self.foes[j as usize].as_ref().expect("enemy slot")
    }
    fn foe_mut(&mut self, j: Id) -> &mut Foe {
        self.foes[j as usize].as_mut().expect("enemy slot")
    }
    fn key(&self, j: Id) -> Rc<str> {
        self.foe(j).key.clone()
    }
    fn set_live(&mut self, live: Ids) {
        self.live = live;
        self.live_ver += 1;
    }
    /// Landing.status -> applied / resisted / no_effect
    #[allow(clippy::too_many_arguments)]
    fn status(&mut self, j: Id, k: i64, base: i64, dur: Dec, i: usize, src: &str, ev: &Ev) -> &'static str {
        assert!(dur.c > 0, "duration");
        let t = self.now;
        let until = t.add(dur);
        let e = self.foe(j);
        assert!(k == 101 || (1..7).contains(&k), "status");
        let s = if k == 101 { 1 } else { k as usize };
        if e.flags & 4 != 0 || k != 101 && e.until[s].gt(until) {
            return "no_effect";
        }
        // STATUS_BASE + 1..4
        const UP: [[usize; 4]; 7] = [
            [0; 4],
            [ix(1011), ix(1012), ix(1013), ix(1014)],
            [ix(1021), ix(1022), ix(1023), ix(1024)],
            [ix(1041), ix(1042), ix(1043), ix(1044)],
            [ix(1031), ix(1032), ix(1033), ix(1034)],
            [ix(1051), ix(1052), ix(1053), ix(1054)],
            [ix(1061), ix(1062), ix(1063), ix(1064)],
        ];
        let c = UP[s];
        let own = if i == BOSS { 0 } else { self.v(i, ix(1001)) - self.v(i, ix(1002)) + self.v(i, c[0]) - self.v(i, c[1]) };
        let a = (base + own).max(0);
        let r = (e.ep[s - 1] + e.acc[s] + e.total(ix(1003), t) - e.total(ix(1004), t) + e.total(c[2], t) - e.total(c[3], t)).max(0);
        let p = (a - r).clamp(0, 1000);
        let key = self.key(j);
        let ok = match i {
            BOSS => self.chance("'facility'", k, src, ev, "status", &*key, p),
            _ => self.chance(self.c.ids[i], k, src, ev, "status", &*key, p),
        };
        if !ok {
            return "resisted";
        }
        if k != 101 {
            let e = self.foe_mut(j);
            e.until[s] = until;
            e.any_until = true;
            e.acc[s] += 200;
        }
        if s == FREEZE && j == 0 && self.tab.is_some() {
            self.retime();
        }
        "applied"
    }
    /// Landing.debuff. Returns the result and the token of the new entry.
    #[allow(clippy::too_many_arguments)]
    fn debuff(&mut self, j: Id, code: usize, v: i64, dur: Dec, actor: impl W, src: &str, ev: &Ev, ruin: bool) -> (&'static str, u32) {
        let c = self.c;
        let strategy = c.flags[code].strategy;
        assert!(strategy != 0 && dur.c > 0, "debuff");
        let t = self.now;
        // An enemy takes no debuff before the battle starts (Enemy.resist_until = 0).
        if t.c < 0 || self.foe(j).flags & 29 == 29 {
            return ("no_effect", 0);
        }
        let p = self.foe(j).rejection(t);
        if p > 0 {
            let key = self.key(j);
            if self.chance(actor, c.codes[code], src, ev, "debuff", &*key, p) {
                return ("resisted", 0);
            }
        }
        let end = t.add(dur);
        self.uid += 1;
        let token = self.uid;
        let keep = !c.patterned;
        let e = self.foe_mut(j);
        if !keep {
            e.spans.retain(|s| s.end.gt(t));
        }
        if (code == ix(21) || code == ix(51)) && !e.add(code == ix(51), v, t, end, ruin) {
            return ("no_effect", 0);
        }
        e.debs.retain(|d| d.end.ge(t) && (strategy == 1 || d.code != code));
        e.debs.push(Deb { code, v, end, token, higher: c.flags[code].higher });
        ("applied", token)
    }
    /// crystal.Enemy.averages()['overlap_seconds'] of the first surviving enemy. Generic stage only.
    fn overlap(&mut self) -> f64 {
        if self.pat.is_some() {
            return 0.0;
        }
        // Every enemy is dead: the reference has no enemies[0] either. -1 tells the caller.
        let Some(&first) = self.order.first() else { return -1.0 };
        self.layers = self.foe(first).spans.iter().filter(|s| s.ruin).map(|s| (s.start, s.end)).collect();
        let end = self.end;
        let mut cuts = vec![Dec::ZERO, end];
        for s in &self.foe(first).spans {
            for t in [s.start, s.end] {
                if t.c > 0 && t.lt(end) {
                    cuts.push(t);
                }
            }
        }
        cuts.sort_by(|a, b| a.cmp(*b));
        cuts.dedup_by(|a, b| a.eq(*b));
        let mut sum = 0.0;
        for w in cuts.windows(2) {
            let n = self.layers.iter().filter(|s| s.0.le(w[0]) && w[0].lt(s.1)).count();
            sum += w[1].sub(w[0]).f64() * if n >= 2 { 1.0 } else { 0.0 };
        }
        sum
    }
    /// db_engine.spawn / defeat
    fn spawn(&mut self, k: usize) {
        let w = &self.c.waves[k];
        let n = self.wave_no.get_mut(w.slot).expect("wave slot");
        let key = format!("('wave', {}, {n}, {})", w.slot, w.row);
        *n += 1;
        let c = self.c;
        self.put_foe(w.slot as Id, key.into(), c.ep, c.line, Body { b: [1.0, 1.0, 0.0], attack: [0.0; 5] }, 0);
        let mut live = self.live;
        live.push(w.slot as Id);
        let m = live.n;
        live.v[..m].sort();
        self.set_live(live);
        ev!(self, "spawn", w.slot, "{}|{:?}", w.serial, &*self.live);
    }
    fn defeat(&mut self, k: usize) {
        let w = &self.c.waves[k];
        let j = w.slot as Id;
        let key = self.key(j);
        self.set_live(self.live.keep(|x| x != j));
        self.foes[w.slot] = None;
        self.order.retain(|&x| x != j);
        ev!(self, "death", w.slot, "{}|{:?}", w.serial, &*self.live);
        self.kill_notice(w.killer, &Ev::Text(&format!("('death', {key})")));
        if self.c.enemy_drops && w.energy != 0 {
            self.at(self.now.add(self.c.drop_delay), P_CLOCK, E::Drop(w.energy));
        }
    }
    fn remove_add(&mut self, n: Id, kill: bool) {
        let energy = match (kill, self.tab, self.main()) {
            (true, Some(t), _) => t.adds[&self.foe(n).enemy].drop,
            (true, _, Some(Main { drop: Some(d), .. })) => d[&self.foe(n).enemy],
            _ => 0,
        };
        self.cand_at.0 = NEVER;
        self.adds.retain(|a| a.0 != n);
        self.foes[n as usize] = None;
        self.set_live(self.live.keep(|j| j != n));
        if kill {
            self.check_clear(false);
        }
        if energy != 0 {
            self.mana_orb(Dec::int(energy).divi(1000), CLOCK, "enemy_drop");
        }
    }
    fn credit_clip(&mut self, n: Id, value: i64, actor: Option<usize>, ev: Option<&Ev>) {
        // Damage over time passes the barrier: this call only, not what follows from it.
        let past = std::mem::take(&mut self.scorching);
        if n != 0 && self.pat.is_none() {
            self.total.add(value, self.now, self.c);
            return;
        }
        let late = self.late();
        if n != 0 && late != Late::Off && self.local.is_some() && value as f64 >= self.foe(n).hp {
            // late_death.py: it stays a target like any other until the chain ends
            let e = self.foe_mut(n);
            let left = std::mem::take(&mut e.hp);
            let key = e.key.clone();
            self.total.add(left as i64, self.now, self.c);
            if self.t.dying.iter().all(|d| d.0 != n) {
                let cause = Ev::Death(&key, ev).text(self.c);
                self.t.dying.push((n, key, actor, cause));
            }
            return;
        }
        let mut value = value;
        if n == 0 && self.tab.is_some() {
            if self.t.barrier != 0 && !past {
                let used = value.min(self.t.barrier);
                self.t.barrier -= used;
                value -= used;
                if self.t.barrier == 0 {
                    self.break_barrier();
                }
                if value <= 0 {
                    return;
                }
            }
            self.t.dealt += value.min((self.foe(0).hp as i64).max(0));
        }
        if n == 0 && self.ice != 0 {
            self.ice = (self.ice - value.div_euclid(ICE_HP)).max(0);
        }
        let e = self.foe_mut(n);
        let credited = if n != 0 { value.min(e.hp as i64) } else { value };
        e.hp -= value as f64;
        let left = e.hp;
        self.total.add(credited, self.now, self.c);
        if value > 0 {
            self.crumble(n);
        }
        if n != 0 {
            if left <= 0.0 {
                let victim = self.key(n);
                self.fell(n, actor, &Ev::Death(&victim, ev));
            }
        } else {
            self.boss.add(value, self.now, self.c);
            self.body_lines();
        }
    }
    /// A minion without HP goes, and those who wait for it hear of it.
    fn fell(&mut self, n: Id, actor: Option<usize>, cause: &Ev) {
        self.remove_add(n, true);
        if let Some(i) = actor {
            self.notify(Topic::DestroyEnemy, Who::M(i), cause, Note::default());
        }
        self.notify(Topic::DeadEnemy, actor.map_or(Who::None, Who::M), cause, Note::default());
    }
    /// What an emptied HP line of the boss starts.
    fn body_lines(&mut self) {
        let left = self.foe(0).hp;
        if self.phase >= ASSAULT {
            if left <= 0.0 {
                self.foe_mut(0).hp = 1.0;
                if !self.t.break_queued {
                    self.t.break_queued = true;
                    self.at(self.now, P_ENTRY, if self.phase == ASSAULT { E::Broken } else { E::Won });
                }
            }
            return;
        }
        let line = self.phase;
        let waits = matches!(self.late(), Late::Carry | Late::Full);
        if line == 1 && left <= 0.0 && (waits || self.tab.is_some()) {
            self.foe_mut(0).hp = 0.0; // every line has its own HP: what is left of the hit is gone
            if waits && self.local.is_some() {
                self.t.over = Some(self.t.over.unwrap_or(0.0) - left);
                return;
            }
        }
        if line == 1 && left <= 0.0 {
            self.foe_mut(0).hp += self.c.line;
            self.phase = 2;
            self.at(self.now, P_PHASE, E::Begin(2));
        }
        if self.foe(0).hp <= 0.0 {
            if self.phase == 2 && !self.entry_queued {
                self.entry_queued = true;
                self.at(self.now, P_ENTRY, E::Entry);
            }
            // The assault body has its own pool, whose size is not modelled.
            self.foe_mut(0).hp = if self.entered { self.c.line } else { 1.0 };
        }
        if self.phase != line {
            self.body_defense();
        }
    }
    /// LateDeath.settle: the chain is over, what it emptied falls now.
    fn settle(&mut self) {
        for (n, key, actor, cause) in std::mem::take(&mut self.t.dying) {
            // a death before may have removed it already
            if self.adds.iter().any(|a| a.0 == n) && self.key(n) == key {
                self.fell(n, actor, &Ev::Text(&cause));
            }
        }
        if let Some(over) = self.t.over.take() {
            self.body_lines();
            if self.late() == Late::Carry && over != 0.0 {
                let e = self.foe_mut(0);
                let had = e.hp;
                e.hp -= over;
                if self.tab.is_some() {
                    self.t.dealt += over.min(had) as i64;
                }
                self.body_lines();
            }
        }
    }

    // ---- SP46 (sp46.Patterns, spatial.Spatial, db_contract) -------------------------------------

    fn later(&mut self, delay: Dec, p: P) {
        let t = if self.t.slow.is_empty() { self.now.add(delay) } else { self.battle_at(self.boss_now().add(delay)) };
        self.at(t, P_PHASE, E::Phase(self.phase, p));
    }
    fn begin(&mut self, phase: u8) {
        self.t.barrier = 0;
        let group = self.start_group();
        if phase == 1 && !group.is_empty() {
            let roster: Vec<i64> = group.iter().map(|x| x.0).collect();
            let key = format!("('{}', 0, 'intro', 0, 0", self.pat.expect("pattern").name);
            self.create(&key, INTRO, &roster, 0);
        }
        self.begin_pattern(phase);
        if self.raid.is_some() {
            self.start_script();
            self.step(false, 0);
        }
        self.rebase();
    }
    fn start_script(&mut self) {
        (self.idle, self.normal_end) = (Dec::ZERO, self.boss_now());
    }
    /// The walk of a phase counts in boss time.
    fn rebase(&mut self) {
        if !self.t.slow.is_empty() {
            self.move_start = self.boss_now().f64();
            self.pose_gen += 1;
        }
    }
    fn begin_pattern(&mut self, phase: u8) {
        self.origin = self.point(0);
        self.motion = if phase == 2 && (self.kind == GIA || self.kind == PURGATORY) { 0 } else { phase };
        self.move_start = self.nowf;
        self.pose_gen += 1;
        self.phase = phase;
        note!(self, "phase", "");
        if !self.c.summons {
            return;
        }
        let d = |c: i64, e: i32| Dec::new(c, e);
        let first = phase == 1;
        match self.kind {
            ICE if first => self.later(d(5323, -2), P::Summon(1, DIRECT, None, None)),
            ICE => {
                self.summon(2, DIRECT, None, None);
                self.later(d(3208, -2), P::Summon(3, DIRECT, None, None));
            }
            GIA if first => {
                self.later(d(1783, -2), P::Predation);
                self.later(d(349, -1), P::Summon(1, DIRECT, None, None));
            }
            GIA => {
                self.summon(2, DIRECT, None, None);
                self.later(d(8, 0), P::Hide(WITHDRAWAL));
            }
            PURGATORY if first => {
                self.later(d(64, -1), P::Burn);
                self.later(d(372, -1), P::Burn);
                self.later(d(622, -1), P::Summon(1, SKILL, Some(6), Some(d(575, -2))));
                if let Some((_, starts)) = self.main().and_then(|m| m.heart.as_ref()) {
                    starts.iter().for_each(|t| self.later(*t, P::CountBurning));
                }
            }
            PURGATORY => self.later(d(7, 0), P::Hide(NIGHTMARE)),
            ANGEL if first => {
                self.pattern_call(P::AngelSkill);
                self.later(d(15, 0), P::Appeal(true));
                self.later(d(27, 0), P::FaithCheck);
                self.later(d(3833, -2), P::Summon(4, DIRECT, None, None));
                self.later(d(6073, -2), P::Summon(2, DIRECT, None, None));
                self.later(d(6573, -2), P::Appeal(true));
                self.later(d(7573, -2), P::Summon(4, DIRECT, None, None));
                self.later(d(8593, -2), P::AngelLoop);
            }
            ANGEL => {
                self.summon(3, DIRECT, None, None);
                self.later(d(5, 0), P::Appeal(true));
                self.later(d(20, 0), P::AngelSkill);
                self.later(d(4267, -2), P::Summon(4, DIRECT, None, None));
                self.later(d(4267, -2), P::Appeal(false));
                self.later(d(5667, -2), P::FaithCheck);
                self.later(d(73, 0), P::AngelLoop);
            }
            COMET if first => {
                self.pattern_call(P::Meteor(false));
                self.later(self.c.comet[0], P::Resonate(10));
                self.later(self.c.comet[3], P::Pulsation);
                self.later(d(4459, -2), P::Meteor(true));
                self.schedule_comet(d(6676, -2));
            }
            COMET => {
                self.later(self.c.comet[1], P::Resonate(10));
                self.later(self.c.comet[4], P::Pulsation);
                self.later(d(3709, -2), P::CometLoop);
            }
            GOSPEL if first => {
                if self.trace.is_some() || self.c.buffs {
                    let word = |s: &str| word(format!("('combat/{}', ('boss', 'revelation', 0, '{s}'), 0)", self.seed).as_bytes());
                    let (a, b) = (word("PeaceMind"), word("Critical"));
                    self.peace = (b, "Critical") >= (a, "PeaceMind");
                    note!(self, "revelation", "{}", if self.peace { "PeaceMind" } else { "Critical" });
                }
                self.later(d(5376, -2), P::Gospel);
            }
            _ => self.summon(2, DIRECT, Some(12), None),
        }
    }
    fn pattern_call(&mut self, p: P) {
        let c = self.c;
        let d = |c: i64, e: i32| Dec::new(c, e);
        if matches!(p, P::Blow(..) | P::Bless(..) | P::Dread | P::Sinner | P::Fanatic | P::Grace | P::Cure | P::Boast | P::Stardust) && self.jam().is_some() && self.numb(0) {
            return; // a frame of a motion of a petrified or paralysed boss
        }
        match p {
            P::Summon(cmd, kind, r, delay) => self.summon(cmd, kind, r, delay),
            P::Create(key, kind, roster, grade) => self.create(&key, kind, &roster, grade),
            P::Predation => {
                if c.reactions {
                    if c.buffs {
                        self.feed(3 + self.adds.len() as i64);
                    }
                    self.satiety += 3 + self.adds.len() as i64;
                    note!(self, "predation", "{}|{}", self.adds.len(), self.satiety);
                    for (n, _) in self.adds.clone() {
                        self.remove_add(n, false);
                    }
                }
            }
            P::Hide(kind) => self.hide(kind),
            P::Wait(timeout) => {
                let timeout = if self.phase < ASSAULT { timeout } else { self.t.clear_limit };
                self.waiting = true;
                note!(self, "wait", "{}|{timeout}", self.eligible_adds().len());
                self.at(self.now.addi(timeout), P_LATE, E::Check);
                self.check_clear(false);
            }
            // boss_tab: what burns our mana gives the hellfire instead.
            P::Burn if self.heart().is_some() => {}
            P::Burn => {
                self.set_fire(self.hellfire + c.burn_gain);
                note!(self, "burn", "{}", self.hellfire);
            }
            P::Resume => self.resume_boss(),
            P::Appeal(a) => {
                if c.reactions && !self.live.is_empty() {
                    self.later(d(5, 0), P::Bless(a, self.level_of_faith()));
                }
            }
            P::Bless(a, level) => self.bless(a, level),
            P::Step(looped, n) => self.step(looped, n),
            P::Blow(a, serial, n) => self.blow(a, serial, n),
            P::FaithCheck => self.faith_check(),
            P::ScanFaith => self.scan_faith(),
            P::ApplyFaith(count) => {
                if c.reactions {
                    self.faith = count.min(5) as usize;
                }
                note!(self, "faith", "{count}|{}", self.level_of_faith());
            }
            P::AngelSkill => self.summon(1, SKILL, Some(c.ctx.faith[self.level_of_faith()]), Some(d(713, -2))),
            P::AngelLoop => {
                if self.phase == 1 {
                    self.faith_check();
                    self.later(d(1133, -2), P::Summon(3, DIRECT, None, None));
                    self.later(d(2553, -2), P::AngelLoop);
                } else {
                    self.summon(4, DIRECT, None, None);
                    if c.extend {
                        self.later(d(184, -1), P::AngelLoop);
                    }
                }
            }
            P::Resonate(delta) => self.resonate(delta),
            P::Pulsation if self.tab.is_some_and(|t| t.barrier.is_some()) => {}
            P::Pulsation => self.pulsation(),
            P::Meteor(shower) => {
                let level = (self.resonance / 10).min(5) as usize;
                let (n, t) = if shower { (c.ctx.shower[level], d(262, -2)) } else { (c.ctx.meteor[level], d(30033, -4)) };
                self.summon(1, SKILL, Some(n), Some(t));
            }
            P::CometLoop => {
                self.pattern_call(P::Meteor(self.phase == 2));
                if self.phase == 1 {
                    self.schedule_comet(d(2217, -2));
                } else if c.extend {
                    self.later(c.comet[2], P::Resonate(10));
                    self.schedule_comet(d(315, -1));
                }
            }
            P::Absorb => {
                let all: Vec<Id> = self.adds.iter().map(|a| a.0).filter(|&n| self.foe(n).hp > 0.0).collect();
                self.t.eaten = all.len() as i64;
                note!(self, "comet_absorb", "{}", all.len());
                for n in all {
                    self.remove_add(n, false);
                }
            }
            P::Gospel => {
                self.summon(1, SKILL, Some(12), Some(d(46667, -4)));
                self.later(d(5778, -2), P::Gospel);
            }
            P::Row(list, looped, n) => self.row(list, looped, n),
            P::Feed(n) => self.feed(n),
            P::CountBurning => {
                let x = self.heart().expect("heart");
                let n = self.fires().len() as i64;
                self.later(x.absorb.sub(x.count), P::Drink(x.base + n));
            }
            // BurnHeart: our mana stops one stack of hellfire per whole mana and is gone.
            P::Drink(planned) => {
                let taken = Dec::int(planned).min(self.mana);
                self.mana = self.mana.sub(taken);
                ev!(self, "mana", "clock", "{}|burnheart", Dec::ZERO.sub(taken));
                self.later(self.heart().expect("heart").delay, P::Kindle(planned - taken.floor()));
            }
            P::Kindle(n) => {
                self.set_fire(self.hellfire + n);
                note!(self, "burn", "{}|{n}", self.hellfire);
            }
            p => self.gimmick(p, self.tab.expect("boss tab")),
        }
    }
    fn pulsation(&mut self) {
        self.resonate(if self.c.barrier_survives { 50 } else { fdiv(self.resonance, 2) - self.resonance });
    }
    fn schedule_comet(&mut self, delay: Dec) {
        if self.c.review43 {
            let rest = if self.phase == 1 { 6 } else { 4 };
            self.later(delay.sub(Dec::new(66667, -4)).addi(-rest), P::Absorb);
        }
        self.later(delay, P::CometLoop);
    }
    fn resonate(&mut self, delta: i64) {
        self.resonance = (self.resonance + delta).clamp(0, 50);
        note!(self, "resonance", "{}", self.resonance);
    }
    fn faith_check(&mut self) {
        if self.c.review43 {
            self.later(Dec::new(56, -1), P::ScanFaith);
        } else {
            self.scan_faith();
        }
    }
    fn scan_faith(&mut self) {
        let count = self.adds.iter().filter(|a| !self.foe(a.0).active(5, self.now)).count() as i64;
        if self.c.review43 {
            note!(self, "faith_scan", "{count}");
            self.later(Dec::int(4), P::ApplyFaith(count));
        } else {
            self.pattern_call(P::ApplyFaith(count));
        }
    }
    /// Appeal001A: 1 + faith adds with the lowest HP ratio, Appeal001B: all. Never the boss.
    fn bless(&mut self, a: bool, level: usize) {
        let mut ids: Vec<(f64, Id)> = self.live.iter().filter(|&&n| n != 0).map(|&n| (self.foe(n).hp / self.foe(n).hp_max, n)).collect();
        ids.sort_by(|x, y| fcmp(&x.0, &y.0));
        ids.truncate(if a { 1 + level } else { usize::MAX });
        if a && self.c.buffs {
            ids.iter().for_each(|x| self.raise(x.1, level));
        }
        for &(_, n) in &ids {
            self.heal_enemy(n, BLESS[level]);
        }
    }
    /// The stat part of Appeal001A.
    fn raise(&mut self, n: Id, level: usize) {
        let (up, seconds) = self.c.ctx.blessing[level];
        self.foe_mut(n).blessed = (self.now.addi(seconds), up);
    }
    fn heal_enemy(&mut self, n: Id, rate: i64) {
        let e = self.foe_mut(n);
        let old = e.hp;
        e.hp = e.hp_max.min(e.hp + divmod(e.hp_max * rate as f64, 1000.0).0);
        let gain = e.hp - old;
        if n == 0 && self.tab.is_some() {
            self.t.dealt -= gain as i64;
        }
    }
    fn set_fire(&mut self, stacks: i64) {
        self.hellfire = stacks.min(10);
        if self.c.reactions {
            let h = self.hellfire;
            let e = self.foe_mut(0);
            e.fire = h;
        }
    }
    fn eligible_adds(&self) -> Vec<Id> {
        self.adds.iter().filter(|a| self.held_kind == WITHDRAWAL || a.1 == self.soul).map(|a| a.0).collect()
    }
    fn hide(&mut self, kind: u8) {
        self.held_kind = kind;
        let c = self.c;
        if c.reactions {
            let mut live = Ids::new();
            self.adds.iter().for_each(|a| live.push(a.0));
            self.set_live(live);
            assert!(self.boss_in, "boss already away");
            self.boss_in = false;
            note!(self, if kind == WITHDRAWAL { "withdraw" } else { "immune" }, "");
        }
        if kind == WITHDRAWAL {
            self.summon(2, kind, None, Some(Dec::new(51333, -4)));
            self.later(Dec::new(781, -2), P::Wait(15));
        } else {
            self.summon(4, kind, Some(self.hellfire + 2), Some(Dec::new(23, -1)));
            self.set_fire(0);
            self.later(Dec::new(35667, -4), P::Wait(20));
        }
        if c.reactions {
            self.phase_flags(29, false);
        }
    }
    fn check_clear(&mut self, expired: bool) {
        if self.t.asleep {
            if self.t.sleep_over && self.adds.is_empty() {
                self.wake();
            }
            return;
        }
        if !self.waiting {
            return;
        }
        let left = self.eligible_adds();
        if !left.is_empty() && !expired {
            return;
        }
        self.waiting = false;
        let hunger = self.held_kind == WITHDRAWAL;
        note!(self, if hunger { "reappear" } else { "absorb" }, "{}", left.len());
        if !hunger && self.c.reactions {
            self.set_fire(left.len() as i64);
            if !left.is_empty() && self.c.buffs {
                match self.tab {
                    // The cut is a HigherValue buff: a smaller second one changes nothing.
                    Some(tab) => {
                        self.t.absorbed = self.t.absorbed.max(left.len() as i64);
                        self.reduction = (self.t.absorbed * tab.absorb_taken) as f64 / 1000.0;
                    }
                    None => self.reduction = 0.025 * left.len() as f64,
                }
            }
            for n in left {
                self.remove_add(n, false);
            }
        }
        self.later(if hunger { self.c.reappear } else { self.c.absorption }, P::Resume);
    }
    fn resume_boss(&mut self) {
        self.move_start = self.nowf;
        self.motion = 2;
        self.pose_gen += 1;
        let hunger = self.held_kind == WITHDRAWAL;
        if self.c.reactions {
            self.boss_in = true;
            let mut live = self.live;
            live.push(0);
            self.set_live(live);
            note!(self, if hunger { "return" } else { "vulnerable" }, "");
        }
        if hunger {
            self.later(Dec::new(55, -1), P::Predation);
            self.later(Dec::new(907, -2), P::Summon(3, DIRECT, None, None));
        }
        self.held_kind = NEVER as u8;
        if self.c.reactions {
            self.phase_flags(0, false);
        }
        if self.phase >= ASSAULT {
            self.go_on();
        } else if let Some(raid) = self.raid {
            let first = &raid.scripts[self.phase as usize - 1].0;
            self.step(false, first.iter().position(|s| matches!(s, Step::Hide)).expect("hidden step") + 1);
        }
        self.rebase();
    }
    fn summon(&mut self, cmd: i64, kind: u8, r: Option<i64>, delay: Option<Dec>) {
        let pat = self.pat.expect("pattern");
        let roster = &pat.commands.iter().find(|c| c.0 == cmd).expect("summon command").1;
        let r = r.unwrap_or(roster.len() as i64);
        let room = 12 - self.adds.len() as i64;
        let mut n = match kind {
            DIRECT => r.min(room).max(0),
            SKILL => r.min(room).max(1),
            _ => r,
        };
        if self.c.cap_special && kind >= WITHDRAWAL {
            n = n.min(room.max(0));
        }
        let id = (self.phase, kind, cmd);
        let at = match self.summon_no.iter().position(|x| x.0 == id) {
            Some(k) => k,
            None => {
                self.summon_no.push((id, 0));
                self.summon_no.len() - 1
            }
        };
        let index = self.summon_no[at].1;
        self.summon_no[at].1 += 1;
        // Open tuple: create() appends the position.
        let key = format!("('{}', {}, '{}', {cmd}, {index}", pat.name, self.phase, SUMMON_KIND[kind as usize]);
        note!(self, "request", "{key})|{r}|{n}");
        let roster = roster[..roster.len().min(n as usize)].to_vec();
        // The level of the boss counts when the skill starts, not when the minions appear.
        let growth = self.tab.and_then(|t| t.growth).filter(|g| kind == SKILL && cmd == g.cmd);
        let grade = growth.map_or(0, |g| {
            let level = if g.resonance { fdiv(self.resonance, 10) } else { self.level_of_faith() as i64 };
            1 + (level as usize).min(g.levels - 1)
        });
        match delay {
            Some(t) => self.later(t, P::Create(key.into(), kind, roster, grade)),
            None => self.create(&key, kind, &roster, grade),
        }
    }
    fn create(&mut self, key: &str, kind: u8, roster: &[i64], grade: usize) {
        let c = self.c;
        let pat = self.pat.expect("pattern");
        for (j, &enemy) in roster.iter().enumerate() {
            let n = (1..).find(|n| !self.adds.iter().any(|a| a.0 == *n)).unwrap();
            self.adds.push((n, enemy));
            let mut hp = c.add;
            if c.one_strong {
                hp += if j == 0 { hp / 2 * (roster.len() as i64 - 1) } else { -(hp / 2) };
            }
            let body = self.foe_db.get(&enemy).unwrap_or_else(|| panic!("unsupported: enemy {enemy}")).body;
            self.put_foe(n, format!("{key}, {j})").into(), pat.ep_add, hp as f64, body, enemy);
            let (x, z) = if kind == INTRO {
                self.start_group()[j].1
            } else {
                let (x, z) = self.point(0);
                let (dx, dz) = if kind != DIRECT {
                    c.ctx.summon[j]
                } else {
                    let (x, z) = c.ctx.set[j];
                    (x + if self.kind == GIA || self.kind == ANGEL { 10.0 } else { 0.0 } + if c.review43c { 3.0 } else { 0.0 }, z)
                };
                (x + dx, z + dz)
            };
            let t = self.nowf;
            self.foe_mut(n).loc = (x, z, t);
            self.foe_mut(n).intro = kind == INTRO;
            if let Some(tab) = self.tab {
                let row = &tab.adds[&enemy];
                let own = row.nums[grade];
                let e = self.foe_mut(n);
                (e.base, e.ep, e.grade) = (own.defense, row.ep, grade);
                (e.hp, e.hp_max) = (own.hp as f64, own.hp as f64);
            }
        }
        let mut live = Ids::new();
        self.adds.iter().for_each(|a| live.push(a.0));
        if self.boss_in {
            live.push(0);
        }
        self.set_live(live);
        note!(self, "spawn", "{key})|{}", roster.len());
        if self.raid.is_some() && self.member_hits {
            let k = self.adds.len() - roster.len();
            for (n, enemy) in self.adds[k..].to_vec() {
                let (row, uid) = (self.raiders.get(&enemy), self.foe(n).uid);
                if c.common.aim.near_once {
                    self.near_look(n, uid);
                }
                let mends = c.common.aim.add_heal.is_some() && row.is_some_and(|r| r.mend.is_some());
                let wait = row.map_or(Dec::new(21, -1), |r| r.interval);
                if (c.common.aim.newborn || c.common.aim.last_two) && enemy != self.soul {
                    self.foe_mut(n).fresh = true;
                    if row.is_none_or(|r| r.hits.is_empty()) && !mends {
                        self.at(self.now.add(wait), P_AUTO, E::FirstHeal(n, uid, 0.0));
                    }
                }
                if mends {
                    self.at(self.now, P_AUTO, E::Mend(n, uid, self.now.add(wait)));
                }
                self.add_walk(n, enemy);
            }
        }
    }

    /// spatial.pose / point / face / candidates / ranked
    fn pose(&mut self) -> (f64, f64, bool) {
        if self.pose_at == (self.now_id, self.pose_gen) {
            return self.pose_v;
        }
        let now = if self.t.slow.is_empty() { self.nowf } else { self.boss_now().f64() };
        if self.phase >= ASSAULT {
            let moved: Vec<(f64, bool)> =
                self.t.walks.iter().map(|&(a, d, speed)| (speed * d.min((now - a).max(0.0)), a <= now && now < a + d)).collect();
            self.pose_at = (self.now_id, self.pose_gen);
            self.pose_v = (self.origin.0 - fsum(moved.iter().map(|m| m.0)), self.origin.1, moved.iter().any(|m| m.1));
            return self.pose_v;
        }
        let t = now - self.move_start;
        let (mut dist, mut moving) = (0.0, false);
        if self.motion != 0 && t >= 0.0 {
            let m = &self.pat.expect("pattern").moves[self.motion as usize - 1];
            for &(a, d) in &m.first {
                dist += (t - a).max(0.0).min(d);
                moving |= a <= t && t < a + d;
            }
            if t >= m.start {
                let (loops, u) = divmod(t - m.start, m.period);
                for &(a, d) in &m.repeat {
                    dist += loops * d + (u - a).max(0.0).min(d);
                    moving |= a <= u && u < a + d;
                }
            }
            dist *= m.speed;
        }
        self.pose_at = (self.now_id, self.pose_gen);
        self.pose_v = (self.origin.0 - dist, self.origin.1, moving);
        self.pose_v
    }
    fn point(&mut self, n: Id) -> (f64, f64) {
        if self.pat.is_none() {
            return (3.0 + 1.5 * n as f64, 0.0);
        }
        if n == 0 {
            if self.boss_pt.0 != self.now_id {
                let p = self.pose();
                self.boss_pt = (self.now_id, (p.0, p.1));
            }
            return self.boss_pt.1;
        }
        let e = self.foe(n);
        if e.pt.0 == self.now_id {
            return e.pt.1;
        }
        let (x, z, t) = e.loc;
        let p = if self.hold_adds && !(e.intro && self.main().is_some()) || e.enemy == self.soul {
            (x, z)
        } else if let Some([x, z, t, goal, speed]) = e.stroll {
            let way = (goal - x).abs().min((self.nowf - t).max(0.0) * speed);
            (x + if goal > x { way } else { -way }, z)
        } else if self.walk().is_some() {
            let (aim, own) = (e.aim, self.foe_db[&e.enemy].speed);
            // Not aimed yet: straight ahead, for less than half a second.
            let [x, z, t, gx, gz, speed] = match aim {
                Some(a) => a,
                None => [x, z, t + self.rises(n), x.min(self.face(0).0), z, own],
            };
            let length = hypot(x - gx, z - gz);
            let k = ((self.nowf - t).max(0.0) * speed / if length != 0.0 { length } else { 1.0 }).min(1.0);
            (x + (gx - x) * k, z + (gz - z) * k)
        } else {
            let (width, [typ, reach, depth, low, high]) = (e.body.b[2], e.body.attack);
            let (speed, stays) = (self.foe_db[&e.enemy].speed, self.stays(n));
            let bx = self.pose().0;
            let (far, c_far) = (self.far_shot(n), self.c.common.aim.far);
            let stop = if typ == 1.0 {
                (if reach != 0.0 { reach } else { high }) * 0.8
            } else {
                low.max(high * 0.8)
            };
            let goal = bx - 5.5 + width / 2.0 + stop;
            let (mut x, mut spent) = (x, (self.nowf - t - self.rises(n)).max(0.0));
            let into = self.outside(n, Some(x));
            let walks_in = spent < into;
            if walks_in {
                x -= c_far.map_or(0.0, |f| f.into) * spent;
            } else if into > 0.0 {
                (x, spent) = (self.edge(), spent - into);
            }
            let length = match far {
                _ if walks_in || stays => 0.0,
                Some(shot) => x - self.shot_goal(shot, x, bx - 5.5 + width / 2.0),
                None => (x - goal).max(0.0),
            };
            let dz = if walks_in || stays { 0.0 } else { (z.abs() - depth / 2.0).max(0.0) };
            let far = hypot(length, dz);
            let ratio = (spent * speed / if far != 0.0 { far } else { 1.0 }).max(0.0).min(1.0);
            (x - length * ratio, z - (if z > 0.0 { dz } else { -dz }) * ratio)
        };
        let id = self.now_id;
        self.foe_mut(n).pt = (id, p);
        p
    }
    /// far_adds: (nearest, farthest, free part) of a minion that shoots, None for all others.
    fn far_shot(&self, n: Id) -> Option<(f64, f64, f64)> {
        let Far { double, free, .. } = self.c.common.aim.far?;
        let [typ, _, _, low, high] = self.foe(n).body.attack;
        let (low, high) = (double * low, double * high);
        (typ == 2.0).then_some((low, high, free * (high - low)))
    }
    /// Where on the x axis it goes. front = edge of its target. Too near: back, but not past the edge of the battle area.
    fn shot_goal(&mut self, (low, high, free): (f64, f64, f64), x: f64, front: f64) -> f64 {
        if x > front + high - free {
            front + high - free
        } else if x >= front + low + free {
            x
        } else {
            (front + low + free).min(x.max(self.edge()))
        }
    }
    /// The boss is looked at every two seconds.
    fn mark_edge(&mut self) {
        let far = self.c.common.aim.far.expect("far_adds");
        self.edge_x = Some(self.pose().0 + self.c.common.aim.edge);
        self.at(self.now.add(far.every), P_EDGE, E::Edge);
    }
    fn edge(&mut self) -> f64 {
        self.edge_x.unwrap_or_else(|| self.pose().0 + self.c.common.aim.edge)
    }
    /// Seconds until minion n is inside the battle area, 0 when it is. x: another place than its own now.
    fn outside(&mut self, n: Id, x: Option<f64>) -> f64 {
        let Some(far) = self.c.common.aim.far else { return 0.0 };
        let e = self.foe(n);
        if e.enemy == self.soul {
            return 0.0;
        }
        let holds = self.hold_adds && !(e.intro && self.main().is_some());
        let rise = if x.is_none() { self.rising(n) } else { 0.0 };
        let left = if holds { 0.0 } else { x.unwrap_or_else(|| self.point(n).0) - self.edge() };
        rise + if left > 1e-6 { left / far.into } else { 0.0 }
    }
    /// spatial.rises: seconds a harpy rises after its birth, before it does anything else.
    fn rises(&self, n: Id) -> f64 {
        let e = self.foe(n);
        self.c.common.aim.far.filter(|_| e.enemy != self.soul && self.foe_db[&e.enemy].flies).map_or(0.0, |f| f.rise)
    }
    /// Seconds of the rise that are left.
    fn rising(&self, n: Id) -> f64 {
        let rises = self.rises(n);
        if rises == 0.0 { 0.0 } else { (self.foe(n).loc.2 + rises - self.nowf).max(0.0) }
    }
    /// aerial: the first attack of a harpy begins.
    fn start_flight(&mut self, n: Id, uid: u32) {
        let c = self.c;
        let Some(air) = &c.common.aim.aerial else { return };
        if n != 0 && self.foe_db[&self.foe(n).enemy].flies && self.foe(n).flight.is_none() {
            self.foe_mut(n).flight = Some(self.nowf);
            self.at(self.now.add(air.parts[3]), P_AUTO, E::LandFlight(n, uid, 0));
        }
    }
    /// Seconds since its first attack within a round, None before.
    fn flight(&self, n: Id, air: &Air) -> Option<f64> {
        self.foe(n).flight.map(|t| (self.nowf - t + 1e-9) % (air.fly + 2.0 * air.sink + air.ground))
    }
    /// Seconds until a harpy may attack again, 0 while it flies.
    fn resting(&self, n: Id) -> f64 {
        let Some(air) = &self.c.common.aim.aerial else { return 0.0 };
        match self.flight(n, air) {
            Some(spent) if spent >= air.fly => air.fly + 2.0 * air.sink + air.ground - spent,
            _ => 0.0,
        }
    }
    /// Only actions with _isAerialHit reach it now.
    fn in_the_air(&self, n: Id) -> bool {
        let Some(air) = &self.c.common.aim.aerial else { return false };
        if n <= 0 || !self.foe_db[&self.foe(n).enemy].flies || self.numb(n) {
            return false;
        }
        match self.flight(n, air) {
            None => self.rises(n) == 0.0 || self.nowf - self.foe(n).loc.2 >= air.rise_low,
            Some(spent) => !(air.fly + air.high <= spent && spent <= air.fly + 2.0 * air.sink + air.ground - air.high),
        }
    }
    /// 0 it sinks, 1 it rests and comes nearer, 2 it rises, 3 it flies again.
    fn land_flight(&mut self, n: Id, uid: u32, part: usize) {
        if self.foes.get(n as usize).is_none_or(|e| e.as_ref().is_none_or(|e| e.uid != uid)) {
            return;
        }
        let c = self.c;
        let (x, z) = self.point(n);
        let now = self.nowf;
        self.foe_mut(n).stroll = Some([x, z, now, x, 1.0]);
        let speed = self.foe_db[&self.foe(n).enemy].speed;
        let front = if self.walk().is_some() {
            let mut best: Option<f64> = None;
            for i in 0..c.field {
                if self.present(i) {
                    let a = self.standing_at(i).0;
                    best = Some(best.map_or(a, |b| b.max(a)));
                }
            }
            best
        } else {
            Some(self.pose().0 - 6.0)
        };
        if let (1, Some(front), false) = (part, front, self.hold_adds) {
            if x > front + 4.0 {
                self.foe_mut(n).stroll = Some([x, z, now, front + 3.0, 0.7 * speed]);
            }
        }
        if part == 3 {
            if self.walk().is_some() {
                let e = self.foe_mut(n);
                (e.stroll, e.aim) = (None, Some([x, z, now, x, z, speed]));
                self.aim_one(n, uid);
            } else {
                let front = self.pose().0 - 5.5 + self.foe(n).body.b[2] / 2.0;
                let goal = match self.far_shot(n) {
                    Some(shot) if !self.hold_adds => self.shot_goal(shot, x, front),
                    _ => x,
                };
                self.foe_mut(n).stroll = Some([x, z, now, goal, speed]);
            }
        }
        let parts = c.common.aim.aerial.as_ref().expect("aerial").parts;
        self.at(self.now.add(parts[part]), P_AUTO, E::LandFlight(n, uid, (part + 1) % 4));
    }
    /// Whether an action of member i (0 normal, 1 enhanced, 2 skill, 3 chain) reaches enemy n.
    fn reaches_up(&self, i: usize, action: usize, n: Id) -> bool {
        self.c.common.aim.aerial.as_ref().is_none_or(|a| a.act[i][action]) || !self.in_the_air(n)
    }
    /// spatial.reachable: what member i can choose of ids.
    fn reachable(&self, ids: Ids, i: usize, action: usize) -> Ids {
        self.grounded(ids, |a| a.act[i][action])
    }
    /// The same for a skill or chain with a search of its own.
    fn searched(&self, ids: Ids, i: usize, action: usize) -> Ids {
        self.grounded(ids, |a| a.search[i][action])
    }
    fn grounded(&self, ids: Ids, all: impl Fn(&Air) -> bool) -> Ids {
        let Some(air) = self.c.common.aim.aerial.as_ref().filter(|a| self.pat.is_some() && !all(a)) else { return ids };
        ids.keep(|n| member(n).map_or_else(|| !self.in_the_air(n), |i| !air.flies[i]))
    }
    /// spatial.struck_by: a hit check asks the action that the member is in at that moment, none = it reaches everybody.
    fn struck_by(&self, ids: Ids, i: usize) -> Ids {
        let doing = if self.local.is_some() {
            self.m[i].chain_until.filter(|&t| self.anim.le(t)).map(|_| 3)
        } else {
            self.m[i].doing.filter(|a| self.now.le(a.1)).map(|a| usize::from(a.0))
        };
        doing.map_or(ids, |k| self.grounded(ids, |a| a.act[i][k]))
    }
    /// skill_runtime.nobody: the skill of i finds nobody that it can choose, so it does not start.
    fn nobody(&mut self, i: usize) -> bool {
        let c = self.c;
        let (skill, aim) = (c.prof[i].skill[0].as_ref().unwrap(), &c.common.aim);
        if skill.wants && !(aim.search_all && skill.search.is_some()) {
            if !aim.newborn {
                return false;
            }
            let ids = self.candidates();
            return self.searched(ids, i, 2).is_empty();
        }
        let Some(op) = &skill.search else { return false };
        let on = match op.tgt.side {
            1 => aim.search_all,
            2 => aim.aerial.is_some(),
            _ => false,
        };
        on && self.choose_targets(&Cast { mode: 20, ..Cast::plain(i) }, op, &Ev::Text("()")).is_empty()
    }
    /// The normal attack of minion n can choose and hit member i.
    fn can_strike(&self, n: Id, i: usize) -> bool {
        self.c.common.aim.aerial.as_ref().is_none_or(|a| !a.flies[i]) || self.foe_db[&self.foe(n).enemy].strikes
    }
    /// No attack of the boss of 연옥 reaches a flying member.
    fn boss_reaches(&self, i: usize) -> bool {
        self.kind != PURGATORY || self.c.common.aim.aerial.as_ref().is_none_or(|a| !a.flies[i])
    }
    fn stays(&self, n: Id) -> bool {
        self.c.common.aim.far.is_some() && self.foe_db[&self.foe(n).enemy].stays
    }
    /// When it asks again: as soon as it is inside. None = it is.
    fn wait_outside(&mut self, n: Id) -> Option<Dec> {
        let into = self.outside(n, None);
        if into == 0.0 {
            return None;
        }
        if self.foe(n).stroll.is_some() {
            let (x, z) = self.point(n);
            if self.outside(n, Some(x)) != 0.0 {
                // The edge has moved past the place where it stands.
                let speed = self.c.common.aim.far.expect("far_adds").into;
                self.foe_mut(n).stroll = Some([x, z, self.nowf, self.edge(), speed]);
            }
        }
        Some(self.now.add(Self::thousandths(into + 0.0011)))
    }
    fn face(&mut self, n: Id) -> (f64, f64) {
        let (x, z) = self.point(n);
        (x - self.foe(n).body.b[2] / 2.0, z)
    }
    fn size(&self, n: Id) -> (f64, f64) {
        let b = &self.foe(n).body.b;
        (b[0], b[1])
    }
    /// What an action can choose. Generic stage: everything alive.
    fn candidates(&mut self) -> Ids {
        let ids = self.near();
        self.grown(ids)
    }
    /// Without the minions that have not begun an action of their own.
    fn grown(&self, ids: Ids) -> Ids {
        if self.c.common.aim.newborn { ids.keep(|n| !self.foe(n).fresh) } else { ids }
    }
    /// What one hit check can find: the two newest of the new minions are left out.
    fn hittable(&self, ids: Ids) -> Ids {
        if !self.c.common.aim.last_two || self.pat.is_none() {
            return ids;
        }
        let mut new = self.adds.iter().rev().map(|a| a.0).filter(|&n| self.foe(n).fresh);
        let out = [new.next(), new.next()];
        ids.keep(|n| !out.contains(&Some(n)))
    }
    /// The enemies that a hit check of a clip looks through before its box.
    fn in_reach_of_hits(&mut self) -> Ids {
        let aim = &self.c.common.aim;
        let ids = if aim.near_once && self.pat.is_some() { self.live } else { self.near() };
        self.hittable(ids)
    }
    /// A minion begins its first own action: from now on it can be chosen.
    fn first_deed(&mut self, n: Id) {
        self.foe_mut(n).fresh = false;
    }
    /// A minion without an attack heals: as soon as somebody on its side near it is hurt. It walks to the one farther away.
    /// The boss counts even where nobody can hit it.
    fn first_heal(&mut self, n: Id, uid: u32, walked: f64) {
        if self.foes.get(n as usize).is_none_or(|e| e.as_ref().is_none_or(|e| e.uid != uid)) {
            return;
        }
        if let Some(t) = self.wait_outside(n) {
            return self.at(t, P_AUTO, E::FirstHeal(n, uid, 0.0));
        }
        let x = self.point(n).0;
        let ids: Vec<Id> = self.adds.iter().map(|a| a.0).chain([0]).filter(|&j| j != n && self.foe(j).hp < self.foe(j).hp_max).collect();
        let gaps: Vec<f64> = ids.iter().map(|&j| (self.point(j).0 - x).abs() - self.foe(j).body.b[2] / 2.0).collect();
        let enemy = self.foe(n).enemy;
        if !self.raiders.get(&enemy).is_some_and(|r| r.heals) || gaps.iter().any(|&g| g <= self.c.common.aim.heal_reach + walked) {
            self.first_deed(n);
        } else {
            let far = if gaps.is_empty() { 0.0 } else { walked + self.foe_db[&enemy].speed * 0.5 };
            self.at(self.now.add(Dec::new(5, -1)), P_AUTO, E::FirstHeal(n, uid, far));
        }
    }
    /// The one of its side with the lowest share of HP. begins: a heal begins.
    fn most_hurt(&self, begins: Option<Id>) -> Option<Id> {
        let near = self.c.common.aim.near_once;
        let mut best: Option<(f64, Id)> = None;
        for j in std::iter::once(0).chain(self.adds.iter().map(|a| a.0)) {
            let e = self.foe(j);
            let share = e.hp / e.hp_max;
            // Where the heal begins a boss that is away counts. Nothing lands on it.
            if e.hp >= e.hp_max || !(j == 0 && begins.is_some() || self.live.contains(&j) && e.flags & 1 == 0) {
                continue;
            }
            if begins.is_some_and(|n| near && j != 0 && j != n && !e.entered) {
                continue;
            }
            if best.is_none_or(|b| share < b.0) {
                best = Some((share, j));
            }
        }
        best.map(|b| b.1)
    }
    /// Metres that healer n has to walk before it can begin, None when nobody is hurt. It is always in range of itself.
    /// incoming.heal_look: the lowest one, whether the heal can begin, metres to walk (+ to the right).
    fn heal_look(&mut self, n: Id) -> (Option<Id>, bool, f64) {
        let Some(j) = self.most_hurt(Some(n)).filter(|&j| j != n) else { return (self.most_hurt(Some(n)), false, 0.0) };
        let (double, part) = self.c.common.aim.add_heal.expect("add_heal");
        let [_, _, _, low, high] = self.foe(n).body.attack;
        let free = part * (high - low);
        let (low, high) = (double * low + free, double * high - free);
        let (x, width) = (self.point(n).0, self.foe(j).body.b[2]);
        let gap = x - self.point(j).0 - width / 2.0;
        let begins = low - width - 1e-6 <= gap && gap <= high + 1e-6;
        let need = if self.hold_adds {
            0.0
        } else if gap > high + 1e-6 {
            high - gap
        } else if gap < low - 1e-6 {
            (low - gap).min((self.edge() - x).max(0.0))
        } else {
            0.0
        };
        (Some(j), begins, need)
    }
    /// add_heal: the normal attack of a healing minion begins.
    fn add_mend(&mut self, n: Id, uid: u32, ready: Dec) {
        let Some(row) = self.attacker(n, uid) else { return };
        if let Some(jam) = self.jam() {
            if self.numb(n) {
                return self.hold_still(n, uid, Some(ready));
            }
            if self.foe(n).active(5, self.now) && !self.foe(n).active(6, self.now) && self.outside(n, None) == 0.0 && ready.le(self.now) && self.heal_look(n).1 && self.charmed(n, jam.charm) {
                return self.at(self.now.add(row.interval), P_AUTO, E::Mend(n, uid, ready));
            }
        }
        if let Some(t) = self.wait_outside(n) {
            return self.at(t, P_AUTO, E::Mend(n, uid, ready));
        }
        let going = self.foe(n).stroll.is_some_and(|s| s[0] != s[3]);
        let rest = self.foe(n).rest;
        if rest.gt(self.now) && !going {
            return self.at(rest, P_AUTO, E::Mend(n, uid, ready));
        }
        let (j, begins, need) = self.heal_look(n);
        let (x, z) = self.point(n);
        let now = self.nowf;
        if begins && ready.le(self.now) {
            self.foe_mut(n).stroll = Some([x, z, now, x, 1.0]);
            self.first_deed(n);
            let (land, length) = row.mend.expect("a healing minion");
            let serial = self.foe(n).acts;
            self.foe_mut(n).acts += 1;
            self.at(self.now.add(land), P_AUTO, E::MendLand(n, uid, serial));
            let end = self.now.add(length);
            let wait = self.next_wait(n, row, serial);
            let wait = self.frozen_wait(n, wait, length);
            return self.at(end, P_AUTO, E::Mend(n, uid, end.add(wait)));
        }
        let look = Dec::new(1, -1); // the shortest time to the next look
        if need.abs() > 1e-6 {
            // It looks again every half second while it walks, on arrival, and when the pause is over.
            let speed = self.foe_db[&self.foe(n).enemy].speed;
            let goal = if need > 0.0 { (x + need + 0.001).min(x.max(self.edge())) } else { x + need - 0.001 };
            self.foe_mut(n).stroll = Some([x, z, now, goal, speed]);
            let mut wait = Dec::new(5, -1).min(look.max(Self::thousandths(need.abs() / speed + 0.001)));
            if begins {
                wait = wait.min(ready.sub(self.now));
            }
            return self.at(self.now.add(wait), P_AUTO, E::Mend(n, uid, ready));
        }
        self.foe_mut(n).stroll = Some([x, z, now, x, 1.0]);
        if j == Some(n) {
            return self.at(self.now.add(look), P_AUTO, E::Mend(n, uid, ready));
        }
        let text = format!("({}, {})", self.key(n), self.foe(n).rests);
        let u = self.priority("'add'", "'heal_rest'", &Ev::Text(&text), 0, "select");
        let until = self.now.add(Self::thousandths(1.1 * (0.8 + 0.4 * u)));
        let e = self.foe_mut(n);
        (e.rest, e.rests) = (until, e.rests + 1);
        self.at(until, P_AUTO, E::Mend(n, uid, ready));
    }
    fn mend_land(&mut self, n: Id, uid: u32, serial: i64) {
        let Some(row) = self.attacker(n, uid) else { return };
        if self.jam().is_some() && self.numb(n) {
            return;
        }
        let Some(j) = self.most_hurt(None).filter(|&j| self.foe(j).total(ix(64), self.now) == 0) else { return };
        let text = format!("('add', {}, {serial}, 'heal')", self.key(n));
        let ev = Ev::Text(&text);
        let (mut force, crit, crit_damage, _) = self.add_nums(n, row);
        if self.tab.is_none() {
            force = row.attack; // the ATK of the card is made for those that strike
        }
        let e = self.foe(n);
        let give = (1000 + e.total(ix(112), self.now) - e.total(ix(113), self.now)).max(0) as f64 / 1000.0;
        let up = self.enemy_up(n) - if self.c.common.foes.weaken { 0 } else { e.total(ix(11), self.now) } + e.total(ix(110), self.now) - e.total(ix(111), self.now);
        let crit = if self.priority("'add'", "'heal_crit'", &ev, 0, "select") * 1000.0 < crit as f64 { crit_damage as f64 / 1000.0 } else { 1.0 };
        let base = fdiv(force * (1000 + up).max(0), 1000).max(1) as f64;
        let value = (base * 0.4 * crit * give * (0.95 + 0.1 * self.priority("'add'", "'heal'", &ev, 0, "select"))).floor();
        let e = self.foe_mut(j);
        let old = e.hp;
        e.hp = e.hp_max.min(e.hp + value);
        let gain = e.hp - old;
        if j == 0 && self.tab.is_some() {
            self.t.dealt -= gain as i64;
        }
        note!(self, "add_heal", "{j}|{value}");
    }
    /// Charm: half of its actions do not happen.
    fn charmed(&mut self, n: Id, p: i64) -> bool {
        let (key, k) = (self.key(n), self.foe(n).jams);
        self.foe_mut(n).jams += 1;
        self.chance("'add'", "'jam'", &key, &Ev::Text(&k.to_string()), "jam", 0, p)
    }
    /// Pattern: near the boss face.
    fn near(&mut self) -> Ids {
        if self.pat.is_none() || self.adds.is_empty() {
            return self.live;
        }
        let stamp = (self.now_id, self.live_ver, self.pose_gen);
        if self.cand_at != stamp {
            let (x, z) = self.face(0);
            let live = self.live;
            let once = self.c.common.aim.near_once;
            self.cand = live.keep(|n| {
                n == 0 || if once {
                    self.foe(n).entered
                } else {
                    let p = self.point(n);
                    hypot(p.0 - x, p.1 - z) <= 10.0
                }
            });
            self.cand_at = stamp;
        }
        self.cand
    }
    /// near_once: once inside the 10 m, always a target. The game asks in every frame, this looks again after the time of the way.
    fn near_look(&mut self, n: Id, uid: u32) {
        if self.foes.get(n as usize).is_none_or(|e| e.as_ref().is_none_or(|e| e.uid != uid)) {
            return;
        }
        let (x, z) = self.face(0);
        let p = self.point(n);
        let far = hypot(p.0 - x, p.1 - z) - 10.0;
        if far <= 0.0 {
            self.foe_mut(n).entered = true;
            self.cand_at.0 = NEVER;
        } else {
            let wait = Self::thousandths((far / self.c.common.aim.near_speed).max(0.1));
            self.at(self.now.add(wait), P_NEAR, E::Near(n, uid));
        }
    }
    fn lane(&self, i: usize) -> f64 {
        if i < self.c.field {
            self.c.ctx.set[i].1 * self.c.common.side
        } else {
            0.0
        }
    }
    fn ranked(&mut self, ids: Ids, order: Order, i: usize) -> Ids {
        if ids.len() < 2 {
            return ids;
        }
        let z = self.lane(i);
        let moving = self.pose().2;
        let push = |j: Id| if j == 0 && moving { 500.0 } else { 0.0 };
        let aim = &self.c.common.aim;
        let place = if order == Order::Hate && (aim.hate.is_some() || aim.sniper || aim.flyer.is_some()) { self.spot(i) } else { None };
        let sniper = place.is_some() && aim.sniper && self.v(i, ix(603)) > 0;
        let flies = place.is_some() && aim.flyer.as_ref().is_some_and(|f| f[i]);
        let base = if order == Order::Distance { self.face(0).0 - 1.5 } else { 0.0 };
        ids.by(
            |n| {
                let (x, y) = self.point(n);
                let e = self.foe(n);
                // HateComponent.CalculateHate: what struck it stays in its mind. Both parts are whole numbers.
                let hate = match place {
                    Some((a, b)) => {
                        let (dx, dz) = ((x - a).abs(), (y - b).abs());
                        let mut far = (5.0 * dx + 7.5 * dz).trunc();
                        if sniper {
                            far = -(7.5 * dx + 5.0 * dz).trunc();
                        } else if flies {
                            far = -far;
                        }
                        if flies && n != 0 && self.foe_db[&e.enemy].flies {
                            far -= (15.0 * dx + 10.0 * dz).trunc(); // AerialTargetDistanceHateEffect
                        }
                        far - (self.grudge(i, e.uid).floor() + push(n))
                    }
                    None => 5.0 * x + 7.5 * (y - z).abs() - push(n),
                };
                let (hp, max) = (e.hp, e.hp_max);
                match order {
                    Order::HighHp => (-hp, hate),
                    Order::LowHp => (hp, hate),
                    Order::HighRatio => (-hp / max, hate),
                    Order::LowRatio => (hp / max, hate),
                    Order::Attack => (-self.foe_db[&e.enemy].attack, hate),
                    Order::Distance => (hypot(x - base, y - z), 0.0),
                    Order::Far => (-x, 0.0),
                    Order::Near => (x, 0.0),
                    _ => (hate, x - e.body.b[2] / 2.0),
                }
            },
            fcmp2,
        )
    }

    // ---- action cursor (action_plan.Cursor) ----------------------------------------------------

    fn cursor_reset(&mut self, i: usize) {
        let cap = self.c.prof[i].plan.combo[1];
        let c = &mut self.m[i].cur;
        c.count = 1;
        c.pending = None;
        c.active = 0;
        c.remaining = cap;
        c.decay = 0;
        self.cursor_choose(i);
    }
    fn reset_combo(&mut self, i: usize) {
        self.m[i].cur.remaining = self.c.prof[i].plan.combo[1];
        self.m[i].cur.decay = 0;
    }
    fn cursor_choose(&mut self, i: usize) {
        let p = &self.c.prof[i].plan;
        if p.mode != Mode::Always {
            return;
        }
        for (k, b) in p.branches.iter().enumerate().skip(1) {
            let [kind, _, amount, threshold] = b.cond.expect("branch condition");
            let held = match self.stk(i, b.cond_code) {
                0 => self.v(i, b.cond_code),
                n => n,
            };
            let ok = match kind {
                0 => true,
                1 => held != 0 && held >= amount,
                2 => self.m[i].hp.le(Dec::int(threshold)),
                _ => self.m[i].cur.summoned,
            };
            if ok {
                let c = &mut self.m[i].cur;
                if p.canon[k] != p.canon[c.active] {
                    c.active = k;
                    c.count = 1;
                }
                break;
            }
        }
    }
    fn cursor_notify(&mut self, i: usize, kind: i64) {
        let p = &self.c.prof[i].plan;
        if p.mode == Mode::Once {
            for (k, b) in p.branches.iter().enumerate().skip(1) {
                if b.cond.expect("branch condition")[0] == kind {
                    self.m[i].cur.pending = Some(k);
                }
            }
        }
    }
    /// 'S', 'N' or None
    /// peek: the next attack is an enhanced one if its price can be paid.
    fn cursor_special(&self, i: usize) -> bool {
        let b = &self.c.prof[i].plan.branches[self.m[i].cur.active];
        b.steps.get(self.m[i].cur.count as usize - 1).is_some_and(|s| *s != b'N')
    }
    fn cursor_take(&mut self, i: usize) -> Option<bool> {
        let b = &self.c.prof[i].plan.branches[self.m[i].cur.active];
        if !self.cursor_special(i) {
            return Some(false);
        }
        if b.cost != 0 {
            let at = match self.m[i].cost.iter().position(|x| x.0 == b.code) {
                Some(k) => k,
                None => {
                    self.m[i].cost.push((b.code, 0));
                    self.m[i].cost.len() - 1
                }
            };
            let n = self.m[i].cost[at].1;
            self.m[i].cost[at].1 += 1;
            if !self.consume(i, b.code, b.cost, &[], &Ev::Named("normal", self.c.ids[i], n)) {
                return b.fallback_n.then_some(false);
            }
        }
        Some(true)
    }
    fn cursor_combo(&mut self, i: usize, attempt: i64) -> bool {
        let [base, _, decay] = self.c.prof[i].plan.combo;
        let p = (base + self.v(i, ix(90)) - self.v(i, ix(91)) - self.m[i].cur.decay).clamp(0, 1000);
        let id = self.c.ids[i];
        if self.c.procs && self.m[i].cur.remaining != 0 && p > 0 {
            let (mut src, mut at) = (String::from("('combo', "), String::new());
            id.w(&mut src);
            src.push(')');
            attempt.w(&mut at);
            if self.chance(id, "'combo'", &src, &Ev::Text(&at), "combo", id, p) {
                self.m[i].cur.remaining -= 1;
                self.m[i].cur.decay += decay;
                self.cursor_notify(i, 4);
                return true;
            }
        }
        self.reset_combo(i);
        false
    }
    fn cursor_finish(&mut self, i: usize, advance: bool) {
        let p = &self.c.prof[i].plan;
        if !p.source {
            return;
        }
        let c = &mut self.m[i].cur;
        c.count += i64::from(advance);
        let b = &p.branches[c.active];
        if c.count < b.limit {
            return;
        }
        if c.count > b.steps.len() as i64 {
            c.count = 1;
            self.cursor_notify(i, 0);
        }
        let c = &mut self.m[i].cur;
        if p.mode == Mode::Always {
            self.cursor_choose(i);
        } else if let Some(k) = c.pending.take() {
            c.active = k;
            c.count = 1;
        } else if advance && p.canon[c.active] != 0 {
            c.active = 0;
            c.count = 1;
        }
    }

    // ---- enemy attacks (boss_buffs.BossScript, incoming.Incoming) ------------------------------
    // Three layers: when (`step`, `normals`, `act`, `add_*`), whom (`group`), what it does (`boss_hit`, `enemy_hit`, `hurt`).

    // ---- jam.py ---------------------------------------------------------------------------------

    fn jam(&self) -> Option<&'c Jam> {
        self.tab.and_then(|t| t.jam.as_ref())
    }
    /// Petrified or paralysed.
    fn numb(&self, n: Id) -> bool {
        let e = self.foe(n);
        e.active(3, self.now) || e.active(4, self.now)
    }
    /// Level of 천사 now: 2 lower while it is charmed. `faith` is what the last check counted.
    fn level_of_faith(&self) -> usize {
        if self.kind == ANGEL && self.jam().is_some() && self.foe(0).active(5, self.now) {
            self.faith.saturating_sub(2)
        } else {
            self.faith
        }
    }
    /// Asked once, when a skill of the boss starts. It does not happen if this is true.
    fn jammed(&mut self, a: usize) -> bool {
        let (Some(jam), Some(raid)) = (self.jam(), self.raid) else { return false };
        let act = &raid.acts[a];
        let (charmed, lost) = (self.foe(0).active(5, self.now), self.foe(0).active(6, self.now));
        if !(charmed || lost) || !jam.skills.contains(&act.name) {
            return false;
        }
        let k = match self.t.jams.iter_mut().find(|x| x.0 == a) {
            Some(x) => {
                x.1 += 1;
                x.1
            }
            None => {
                self.t.jams.push((a, 0));
                0
            }
        };
        if !lost {
            let u = self.priority(raid.name_r.as_str(), "'enemy_jam'", &Ev::Text(&format!("({}, {k})", act.name_r)), 0, "select");
            if u * 1000.0 >= jam.charm as f64 {
                return false;
            }
        }
        note!(self, "jam", "{}", act.name);
        true
    }
    /// What the fixed times of sp46 have later comes earlier by the length of a skill that did not happen.
    fn skip(&mut self, length: Dec) {
        let (start, phase) = (self.boss_now(), self.phase);
        let soon = start.add(Dec::new(5, -2));
        let due = self.q.iter().filter(|it| matches!(self.slab[it.k as usize], Some(E::Phase(ph, P::AngelLoop)) if ph == phase));
        let due: Vec<u32> = due.filter(|it| self.boss_at(it.t).le(soon)).map(|it| it.k).collect();
        for k in due {
            // it has to set its next round first
            self.q.retain(|it| it.k != k);
            if let E::Phase(_, p) = self.take(k) {
                self.pattern_call(p);
            }
        }
        let mine = |e: &E| matches!(e, E::Phase(ph, P::Summon(..) | P::Hide(_) | P::Appeal(_) | P::FaithCheck | P::Burn | P::AngelLoop) if *ph == phase);
        self.move_events(mine, |s, _, t| {
            let at = s.boss_at(t);
            if at.gt(soon) { s.battle_at(start.max(at.sub(length))) } else { t }
        });
    }

    /// run_script: one row of the boss's action list. The phase token drops it when the phase changes.
    fn step(&mut self, mut looped: bool, mut n: usize) {
        let s = &self.raid.expect("raid").scripts[self.phase as usize - 1];
        let step = loop {
            if n == if looped { s.1.len() } else { s.0.len() } {
                (looped, n) = (true, 0);
            }
            let step = if looped { s.1[n] } else { s.0[n] };
            match step {
                Step::Skill(a, t) if self.jammed(a) => self.skip(t),
                _ => break step,
            }
            n += 1;
        };
        if self.tab.is_some() {
            match step {
                Step::Wait(t) | Step::Pause(t) => self.set_pace(true, t),
                Step::Skill(_, t) => self.set_pace(false, t),
                Step::Hide => self.set_pace(false, Dec::ZERO),
            }
        }
        let span = match step {
            Step::Hide => return, // resume_boss goes on
            Step::Skill(a, span) => {
                self.act(a, self.now);
                span
            }
            Step::Wait(span) => {
                self.normals(span);
                span
            }
            Step::Pause(span) => span,
        };
        self.later(span, P::Step(looped, n + 1));
    }
    /// The normal timer only runs while the boss waits and restarts when the motion ends.
    fn normals(&mut self, span: Dec) {
        if !self.member_hits {
            return;
        }
        let Some(tab) = self.tab else { return self.normals_every(span, self.raid.expect("raid").interval[self.phase as usize - 1]) };
        let level = self.level(tab);
        let every = if self.kind == GIA && tab.satiety_interval != 0 {
            let x = level.every * (1000 - tab.satiety_interval * self.satiety_now()).max(0) as f64 / 1000.0;
            Dec::parse(&format!("{x:?}")).expect("interval")
        } else {
            level.every_text
        };
        // The end of the last motion is kept in boss time, the loop counts from now.
        let shift = self.boss_now().sub(self.now);
        self.normal_end = self.normal_end.sub(shift);
        self.normals_every(span, every);
        self.normal_end = self.normal_end.add(shift);
    }
    fn normals_every(&mut self, span: Dec, every: Dec) {
        let raid = self.raid.expect("raid");
        let (mut cur, end) = (self.now, self.now.add(span));
        loop {
            if self.normal_end.gt(cur) {
                (cur, self.idle) = (self.normal_end, Dec::ZERO);
            }
            if cur.ge(end) {
                return;
            }
            let due = cur.add(every).sub(self.idle);
            if due.gt(end) {
                self.idle = self.idle.add(end.sub(cur));
                return;
            }
            self.act(raid.normal, due);
            self.normal_end = due.add(raid.acts[raid.normal].length);
            (self.idle, cur) = (Dec::ZERO, due);
        }
    }
    fn act(&mut self, a: usize, start: Dec) {
        let act = &self.raid.expect("raid").acts[a];
        if act.known {
            let serial = self.acts[a];
            self.acts[a] += 1;
            for (n, h) in act.hits.iter().enumerate() {
                if h.aim != Aim::Counted && (self.member_hits || matches!(h.aim, Aim::Ice | Aim::Own) || h.satiety != 0) {
                    self.later(start.add(h.t).sub(self.now), P::Blow(a, serial, n));
                }
            }
        }
        if let (Some(tab), Some(part)) = (self.tab, act.part) {
            self.act_part(tab, part, start.sub(self.now));
        }
    }
    fn blow(&mut self, a: usize, serial: i64, n: usize) {
        let act = &self.raid.expect("raid").acts[a];
        let h = &act.hits[n];
        let open = format!("('enemy', {}, {serial}, {n}", act.name_r);
        match h.aim {
            Aim::Ice => {
                self.ice += match self.tab {
                    Some(tab) if self.kind == ICE && n == 0 && act.name == "Skill001A" => tab.breath_ice,
                    _ => h.n,
                }
            }
            Aim::Own => {
                let live = self.tab.filter(|_| self.kind == COMET).map(|_| self.live.iter().map(|&n| (n, self.foe(n).uid)).collect());
                self.shells.push((self.now.addi(30), live));
            }
            _ if !self.member_hits => {}
            Aim::Blizzard => self.blizzard |= self.c.buffs,
            Aim::Martyr if self.c.buffs => self.martyr(&open),
            Aim::Martyr => {}
            Aim::Heal if self.measure => {}
            Aim::Heal => self.heal_side(h),
            _ => self.boss_hit(act, h, (a as i64, serial), &format!("('enemy', {}, {serial})", act.name_r), &open, n),
        }
        if h.satiety != 0 && self.c.buffs {
            self.feed(h.satiety);
        }
    }

    /// Field members hit, in order, with the projectile's number where the event carries it.
    /// `whole`: repr of the action's event without the hit number, `open`: of the hit's event without its last bracket.
    fn group(&mut self, h: &Blow, whole: &str, open: &str, n: usize) -> Vec<(usize, Option<usize>)> {
        let c = self.c;
        let modes = c.incoming.expect("enemy ATK")[3];
        let ids: Vec<usize> = (0..c.field).filter(|&i| self.present(i) && self.boss_reaches(i)).collect();
        let name = self.raid.expect("raid").name_r.as_str();
        let resonance = if h.res { (self.resonance / 10).min(5) } else { 0 };
        let faith = if h.faith.is_some() { self.level_of_faith() as i64 } else { 0 };
        let count = (h.n + resonance + faith) as usize;
        let picked = match h.aim {
            Aim::All => ids.clone(),
            Aim::Box => ids.iter().copied().filter(|&i| modes & 4 != 0 || i < c.nf || c.stand[i] - 0.5 <= h.reach).collect(),
            Aim::Front1 => {
                let mut v = ids.clone();
                v.sort_by(|a, b| self.nearer(*a, *b));
                v.truncate(1);
                v
            }
            Aim::Nearest => {
                if h.k == 0 {
                    let mut v = ids.clone();
                    v.sort_by(|a, b| self.nearer(*a, *b));
                    v.truncate(4);
                    self.punished = if v.is_empty() { vec![] } else { (0..4).map(|k| v[k % v.len()]).collect() };
                }
                self.punished.get(h.k).copied().filter(|i| ids.contains(i)).into_iter().collect()
            }
            Aim::HpHigh => {
                let mut v = ids.clone();
                let seat = c.common.by_seat;
                v.sort_by(|a, b| self.m[*b].hp.cmp(self.m[*a].hp).then_with(|| if seat { a.cmp(b) } else { self.nearer(*a, *b) }));
                // One projectile each, its landing box has no target limit.
                let mut out = vec![];
                for (k, &x) in v.iter().take(count).enumerate() {
                    for &i in &ids {
                        if self.close(i, x, h) {
                            out.push((i, Some(k)));
                        }
                    }
                }
                return out;
            }
            Aim::RandomFront => {
                let front = ids.iter().copied().filter(|&i| i < c.nf).collect();
                self.drawn(front, name, &format!("{open})"), count)
            }
            // 복음 looks for a target per hit, the others once per action.
            Aim::Random if self.kind == GOSPEL => self.drawn(ids.clone(), name, &format!("{open})"), count),
            Aim::Random => self.drawn(ids.clone(), name, whole, count),
            Aim::GospelMin => {
                let mut v = vec![];
                for &i in &ids {
                    let draw = self.priority(name, "'enemy_target'", &Ev::Text(whole), c.ids[i], "select");
                    v.push((self.m[i].raid.gospel, draw, i));
                }
                v.sort_by(|a, b| a.0.cmp(&b.0).then_with(|| fcmp(&a.1, &b.1)));
                let first = v.first().map(|x| x.2);
                if n == 0 {
                    self.marked = Some(first);
                }
                self.marked.unwrap_or(first).filter(|i| ids.contains(i)).into_iter().collect()
            }
            _ => panic!("enemy target rule {:?}", h.aim),
        };
        let hit: Vec<usize> = match (h.splash, picked.first()) {
            (Some(_), Some(&x)) => ids.into_iter().filter(|&i| self.close(i, x, h)).collect(),
            _ => picked,
        };
        hit.into_iter().map(|i| (i, None)).collect()
    }
    /// Front row first, then the shorter standing distance, the lane, the character number.
    fn nearer(&self, a: usize, b: usize) -> Ordering {
        let c = self.c;
        let row = (a >= c.nf).cmp(&(b >= c.nf)).then_with(|| fcmp(&c.stand[a], &c.stand[b]));
        row.then_with(|| fcmp(&self.lane(a), &self.lane(b))).then_with(|| c.ids[a].cmp(&c.ids[b]))
    }
    fn drawn(&mut self, ids: Vec<usize>, actor: &str, ev: &str, n: usize) -> Vec<usize> {
        let mut v = vec![];
        for i in ids {
            v.push((self.priority(actor, "'enemy_target'", &Ev::Text(ev), self.c.ids[i], "select"), i));
        }
        v.sort_by(|a, b| fcmp(&a.0, &b.0));
        v.into_iter().take(n).map(|x| x.1).collect()
    }
    /// Landing box around x, on the formation offsets.
    fn close(&self, i: usize, x: usize, h: &Blow) -> bool {
        if self.c.incoming.expect("enemy ATK")[3] & 8 != 0 {
            return i == x;
        }
        // Depth where the members stand, lane of the starting formation.
        let (set, stand) = (&self.c.ctx.set, &self.c.stand);
        let half = h.splash.expect("landing box") + MEMBER_HALF;
        (stand[i] - stand[x]).abs() <= half && (set[i].1 - set[x].1).abs() * self.c.common.side <= half
    }

    fn boss_hit(&mut self, act: &'c Act, h: &'c Blow, using: (i64, i64), whole: &str, open: &str, n: usize) {
        let (attack, crit, crit_damage) = self.boss_force();
        for (i, shot) in self.group(h, whole, open, n) {
            let text = shot.map_or_else(|| format!("{open})"), |k| format!("{open}, {k})"));
            let hungry = if self.c.buffs { h.hungry * self.m[i].raid.hunger } else { 0 };
            let rate = h.rate + h.ice * self.ice + hungry + h.faith.unwrap_or(0) * self.level_of_faith() as i64;
            if !self.enemy_hit(i, attack, rate, !act.normal, &act.name, using, whole, &Ev::Text(&text), crit, crit_damage, true) {
                continue;
            }
            if self.kind == COMET && act.normal && !self.measure {
                self.resonate(1);
            }
            if !self.c.buffs {
                continue;
            }
            if h.hunger != 0 {
                self.starve(i, h.hunger);
            }
            if h.gospel != 0 {
                let lv = &mut self.m[i].raid.gospel;
                *lv = (*lv + h.gospel).min(5);
            }
            if let Some((chance, seconds)) = h.burn {
                self.ignite(i, chance, seconds, &Ev::Text(&format!("{open})")));
            }
        }
    }
    /// ATK, crit chance and crit damage of the body now, per mille.
    fn boss_force(&self) -> (i64, i64, i64) {
        let up = self.enemy_up(0);
        if let Some(tab) = self.tab {
            // No random crit: the extra chance of satiety and absorption is paid as its mean.
            let n = self.t.absorbed;
            let extra = if self.kind == GIA { tab.satiety_crit * self.satiety_now() } else { 0 } + tab.absorb_crit * n;
            let crit_damage = tab.crit_damage + tab.absorb_crit_damage * n;
            let attack = fdiv(self.level(tab).attack * (1000 + up), 1000);
            let mean = 1.0 + extra.min(1000) as f64 / 1000.0 * (crit_damage as f64 / 1000.0 - 1.0);
            return ((attack as f64 * mean) as i64, tab.crit, crit_damage);
        }
        let raid = self.raid.expect("raid");
        let attack = fdiv(self.c.incoming.expect("enemy ATK")[usize::from(self.phase > 1)] * (1000 + up), 1000);
        let fed = if self.c.buffs && self.kind == GIA { 70 * self.satiety_now() } else { 0 };
        let more = |k: f64| if self.c.buffs { (k * self.reduction) as i64 } else { 0 };
        (attack, raid.crit + fed + more(1000.0), raid.crit_damage + more(2000.0))
    }
    /// One hit on one member. True when it connects.
    #[allow(clippy::too_many_arguments)]
    fn enemy_hit(&mut self, i: usize, attack: i64, rate: i64, skill: bool, name: &str, using: (i64, i64), whole: &str, ev: &Ev, crit: i64, crit_damage: i64, boss: bool) -> bool {
        if !self.present(i) || self.avoids(i, name, using, whole, ev) {
            return false;
        }
        if self.m[i].invincible.gt(self.now) {
            return false; // after the dodge: an invincible member still dodges
        }
        if self.safe(i, SKILL_SAFE) {
            let lands = !self.c.common.safe[STATE_SAFE]; // what the hit carries
            if lands && boss {
                self.comet_marks(i, name);
            }
            return lands;
        }
        if rate == 0 {
            if boss {
                self.comet_marks(i, name);
            }
            return true;
        }
        let id = self.c.ids[i];
        let src = format!("'{name}'");
        let st = self.stats(i);
        // A skill of a boss asks neither for 53 - 54 nor for 55 - 56.
        let mut taken = 1000 + self.v(i, ix(51)) - self.v(i, ix(52)) + if skill { 0 } else { self.v(i, ix(53)) - self.v(i, ix(54)) };
        let who = if boss { Some(0) } else { self.adds.iter().map(|a| a.0).find(|&n| self.foe(n).uid as i64 == -1 - using.0) };
        taken += who.map_or(0, |n| self.enemy_dealt(n));
        if boss {
            taken += self.v(i, ix(57)) - self.v(i, ix(58)) + 100 * self.m[i].raid.gospel - if self.peace && self.c.buffs { 500 } else { 0 };
        }
        let mut roll = if self.c.damage_roll { 0.95 + 0.1 * self.priority(src.as_str(), "'incoming'", ev, id, "damage") } else { 1.0 };
        // One roll per use of an attack, for everybody it hits.
        let dice = if self.c.common.one_crit {
            self.priority(src.as_str(), "'incoming'", &Ev::Text(whole), 0, "crit")
        } else {
            self.priority(src.as_str(), "'incoming'", ev, id, "crit")
        };
        if dice * 1000.0 < crit as f64 {
            roll *= crit_damage as f64 / 1000.0;
        }
        let defence = st.defence as f64 * if self.m[i].raid.down.gt(self.now) { 0.5 } else { 1.0 };
        let damage = enemy_damage(attack, defence, rate, taken.max(0) as f64 / 1000.0, roll);
        if let (Some(tab), GIA, true, "Skill001B") = (self.tab, self.kind, boss, name) {
            self.beta(tab, i, damage);
        }
        if let (Some((minion, normal)), false) = (self.c.common.aim.hate, skill) {
            let who = if boss { self.foe(0).uid } else { (-1 - using.0) as u32 };
            let row = (who, self.grudge(i, who) + if boss { normal } else { minion }, self.nowf);
            match self.m[i].grudge.iter_mut().find(|g| g.0 == who) {
                Some(g) => *g = row,
                None => self.m[i].grudge.push(row),
            }
        }
        self.hurt(i, damage, name, ev, true);
        if boss {
            self.comet_marks(i, name);
        }
        true
    }
    /// What is left of the threat of an enemy that struck member i: one less per second.
    fn grudge(&self, i: usize, uid: u32) -> f64 {
        self.m[i].grudge.iter().find(|g| g.0 == uid).map_or(0.0, |g| (g.1 - (self.nowf - g.2)).max(0.0))
    }
    /// What two skills of 혜성 leave on a member in the boss tab.
    fn comet_marks(&mut self, i: usize, name: &str) {
        if let (Some(tab), COMET, true) = (self.tab, self.kind, self.present(i)) {
            if let (Some((cut, seconds)), "Meteorshower") = (tab.shower, name) {
                self.lower_stat(i, ix(21), cut, Some(seconds));
            }
            if let (Some((_, seconds)), "Starvoice") = (tab.stars, name) {
                self.m[i].raid.starred = self.now.add(seconds);
            }
        }
    }
    /// One roll and one reward per use of an attack and target, kept for every hit. `whole`: event of the use.
    fn avoids(&mut self, i: usize, name: &str, using: (i64, i64), whole: &str, ev: &Ev) -> bool {
        let bit = 1u16 << i;
        let known = self.rolled.get(&using).copied().unwrap_or_default();
        if known.0 & bit != 0 {
            return known.1 & bit != 0;
        }
        let id = self.c.ids[i];
        let dodge = if self.m[i].raid.ail & HELPLESS != 0 { 0 } else { self.stats(i).dodge - self.v(i, ix(71)) };
        let out = self.chance(id, "'avoid'", &format!("'{name}'"), &Ev::Text(whole), "avoid", id, (dodge - 1).max(0));
        let row = self.rolled.entry(using).or_default();
        row.0 |= bit;
        if out {
            row.1 |= bit;
            self.note_taken(i, name, |t| t.3 += 1);
            if !self.measure {
                self.dodge_success(i, ev);
            }
        }
        out
    }
    /// The normal attack of 천사 heals the adds in its box, not the boss.
    fn heal_side(&mut self, h: &Blow) {
        let x = self.pose().0;
        for (n, _) in self.adds.clone() {
            if (self.point(n).0 - x).abs() <= (h.width + self.foe(n).body.b[2]) / 2.0 + 1e-8 {
                self.heal_enemy(n, h.heal);
            }
        }
    }
    fn hurt(&mut self, i: usize, mut damage: i64, name: &str, ev: &Ev, shield: bool) {
        if damage <= 0 || !self.present(i) || self.safe(i, if shield { SKILL_SAFE } else { DOT_SAFE }) {
            return;
        }
        let part = damage as f64 / self.stats(i).hp as f64;
        self.note_taken(i, name, |t| (t.0, t.1, t.2) = (t.0 + 1, t.1 + part, t.2.max(part)));
        if self.measure {
            return;
        }
        if shield {
            damage = self.absorb(i, damage);
        }
        if damage != 0 {
            self.lose(i, damage, name, ev, part);
        }
    }
    fn lose(&mut self, i: usize, damage: i64, name: &str, ev: &Ev, part: f64) {
        ev!(self, "enemy_hit", self.c.ids[i], "{damage}|{name}|{}|{}|{}", ev.text(self.c), F(part), F(self.m[i].hp.f64() / 1000.0));
        self.incoming(i, Dec::int(damage), ev, true);
    }
    /// Barriers spend the value of their timed grant, earliest end first.
    fn absorb(&mut self, i: usize, mut damage: i64) -> i64 {
        let now = self.now;
        let mut list: Vec<(Dec, usize)> =
            self.m[i].timed.iter().enumerate().filter(|(_, t)| t.k.code == ix(1) && t.end.gt(now)).map(|(k, t)| (t.end, k)).collect();
        list.sort_by(|a, b| a.0.cmp(b.0));
        for (_, k) in list {
            let t = &mut self.m[i].timed[k];
            let used = t.v.min(damage);
            t.v -= used;
            damage -= used;
            self.note_taken(i, "barrier", |t| t.4 += used);
            self.revalue(i, ix(1));
            if damage == 0 {
                break;
            }
        }
        damage
    }
    fn note_taken(&mut self, i: usize, name: &str, f: impl FnOnce(&mut Tally)) {
        if self.trace.is_none() {
            return;
        }
        let at = self.taken.iter().position(|x| x.0 == i && x.1 == name).unwrap_or_else(|| {
            self.taken.push((i, name.to_string(), Tally::default()));
            self.taken.len() - 1
        });
        f(&mut self.taken[at].2);
    }
    fn taken_notes(&mut self) {
        let c = self.c;
        let rows = std::mem::take(&mut self.taken).into_iter();
        let mut lines: Vec<String> =
            rows.map(|(i, name, t)| format!("taken|{}|{name}|{}|{}|{}|{}|{}", c.ids[i], t.0, F(t.1), F(t.2), t.3, t.4)).collect();
        lines.sort();
        if let Some(t) = &mut self.trace {
            t.1.extend(lines);
        }
    }

    // ---- boss buffs and states on members (boss_buffs.py, incoming.py), Scenario.db_boss_buffs ---------------

    fn satiety_now(&self) -> i64 {
        (self.sat - self.now.sub(self.sat_since).floor().div_euclid(5)).max(0)
    }
    fn feed(&mut self, n: i64) {
        let old = self.satiety_now();
        self.sat_since = if old == 0 { self.now } else { self.sat_since.addi(5 * (self.sat - old)) };
        self.sat = old + n;
    }
    /// Per mille on ATK and DEF that enemy n has from itself.
    fn own_buffs(&self, n: Id) -> i64 {
        let e = self.foe(n);
        let mine = |s: &&(Dec, Option<Vec<(Id, u32)>>)| self.now.lt(s.0) && s.1.as_ref().is_none_or(|v| v.contains(&(n, e.uid)));
        let mut up = 300 * self.shells.iter().filter(mine).count() as i64;
        if self.now.lt(e.blessed.0) {
            up += e.blessed.1;
        }
        if n == 0 {
            up += match self.kind {
                ICE => 20 * self.ice,
                GIA => 70 * self.satiety_now(),
                PURGATORY => 50 * e.fire,
                COMET => 10 * self.resonance,
                _ => 0,
            };
        }
        up
    }
    /// The same for ATK alone, with the stardust of the boss tab.
    fn enemy_up(&self, n: Id) -> i64 {
        let foes = &self.c.common.foes;
        let mut up = if self.c.buffs { self.own_buffs(n) } else { 0 };
        if foes.weaken {
            up = (up - self.foe(n).total(ix(11), self.now)).max(-1000);
        }
        up + if foes.star { 0 } else { self.stardust(n) }
    }
    fn stardust(&self, n: Id) -> i64 {
        if n == 0 && self.now.lt(self.t.star_up.0) { self.t.star_up.1 } else { 0 }
    }
    /// Per mille on the damage that enemy n deals.
    fn enemy_dealt(&self, n: Id) -> i64 {
        let foes = &self.c.common.foes;
        let down = if foes.weaken { self.foe(n).total(ix(42), self.now) } else { 0 };
        if foes.star { self.stardust(n) - down } else { -down }
    }
    // ---- burn.py and foes.py
    fn stoned(&self, n: Id) -> bool {
        self.c.common.foes.stone && self.foe(n).active(3, self.now)
    }
    /// Damage has landed on enemy n: a petrification ends with 750 per mille.
    fn crumble(&mut self, n: Id) {
        if !self.stoned(n) {
            return;
        }
        let (key, k) = (self.key(n), self.foe(n).crumbles);
        self.foe_mut(n).crumbles += 1;
        if self.chance("'foe'", "'stone'", &key, &Ev::Text(&k.to_string()), "release", 0, 750) {
            let now = self.now;
            self.foe_mut(n).until[3] = now;
            ev!(self, "stone_ends", 0, "{key}");
            let e = self.foe(n);
            if let Some((token, _)) = e.petrified {
                let uid = e.uid;
                self.at(now, P_AUTO, E::Stir(n, uid, token));
            }
        }
    }
    /// Minion n wants to act while it is petrified or paralysed. ready: of the heal it wants to begin.
    fn hold_still(&mut self, n: Id, uid: u32, ready: Option<Dec>) {
        let e = self.foe(n);
        let wakes = e.until[3].max(e.until[4]);
        if !self.c.common.foes.stone {
            return self.at(wakes, P_AUTO, ready.map_or(E::AddAct(n, uid), |t| E::Mend(n, uid, t)));
        }
        let e = self.foe_mut(n);
        let token = e.holds;
        (e.holds, e.petrified) = (token + 1, Some((token, ready)));
        self.at(wakes, P_AUTO, E::Stir(n, uid, token));
    }
    fn stir(&mut self, n: Id, uid: u32, token: i64) {
        let Some(e) = self.foes.get_mut(n as usize).and_then(|e| e.as_mut()).filter(|e| e.uid == uid) else { return };
        match e.petrified {
            Some((k, ready)) if k == token => {
                e.petrified = None;
                match ready {
                    None => self.add_attack(n, uid),
                    Some(t) => self.add_mend(n, uid, t),
                }
            }
            _ => {}
        }
    }
    /// A minion that is frozen at the end of its motion rests twice as long.
    fn frozen_wait(&self, n: Id, wait: Dec, motion: Dec) -> Dec {
        if self.c.common.foes.frozen && self.foe(n).active(FREEZE, self.now.add(motion)) { Self::thousandths(2.0 * wait.f64()) } else { wait }
    }
    /// A burn has just been laid on enemy n.
    fn scorch(&mut self, n: Id, actor: usize, owner: &str, ev: &Ev) {
        let Some(body) = self.c.common.burn.as_ref().filter(|_| self.pat.is_some()) else { return };
        // burn.points: 15 per mille of the maximum, in single precision as the game
        let value = if n == 0 { body[self.kind as usize] } else { (self.foe(n).hp_max as f32 * 0.015f32).floor() as i64 };
        let event = format!("({owner}, {})", ev.text(self.c));
        let e = self.foe_mut(n);
        e.scorch += 1;
        let x = Scorch { n, uid: e.uid, token: e.scorch, value, actor, event, k: 1 };
        self.at(self.now.addi(1), P_END, E::Scorch(Box::new(x)));
    }
    fn scorch_tick(&mut self, mut x: Box<Scorch>) {
        let Some(e) = self.foes.get(x.n as usize).and_then(|e| e.as_ref()) else { return };
        if e.uid != x.uid || e.scorch != x.token || e.until[1].lt(self.now) {
            return;
        }
        let (n, value, actor, open, k) = (x.n, x.value, x.actor, e.flags & 1 == 0, x.k);
        let key = self.key(n);
        let text = format!("('burn_hurt', {}, {key}, {k})", x.event);
        x.k += 1;
        self.at(self.now.addi(1), P_END, E::Scorch(x));
        if value != 0 && open {
            ev!(self, "burn_hurt", self.c.ids[actor], "{key}|{value}|{k}");
            self.scorching = true;
            self.credit_clip(n, value, Some(actor), Some(&Ev::Text(&text)));
        }
    }
    // ---- the statue of 1300021
    fn statue_start(&mut self, i: usize, s: Rc<Serial<'c>>, shot: i64) {
        if !self.serves(i, &s) {
            return;
        }
        let c = self.c;
        let (p, a) = (&c.prof[i], &c.prof[i].plan);
        let targets = self.cast_targets(i);
        if targets.is_empty() {
            return self.at(self.now.add(a.wait), P_CLIP, E::StatueStart(i, s, shot));
        }
        let bond = if c.common.aim.servants { c.common.bond.get(i).map_or(0, |b| b.0) } else { 0 };
        let critical = c.procs && self.crit(i, &s.text, shot, fdiv((p.crit + c.gear[i].1 + bond) * s.spec.ratio, 1000));
        let started = self.startable(i, 0, &targets);
        let x = Rc::new(Cast { started, critical, targets: RefCell::new(self.stamp(&targets)), epoch: self.m[i].epoch, stand: s.site, ..Cast::plain(i) });
        for op in p.normal.iter().filter(|o| matches!(&*o.kind, "검사" | "피해")) {
            self.at(self.now.add(op.off), P_CLIP, E::StatueClip(s.clone(), x.clone(), op, shot));
        }
        self.at(self.now.add(a.duration).add(a.interval.expect("interval")), P_CLIP, E::StatueStart(i, s, shot + 1));
    }
    fn statue_clip(&mut self, s: Rc<Serial<'c>>, x: Rc<Cast>, op: &'c Op, shot: i64) {
        let c = self.c;
        let i = x.actor;
        if !self.serves(i, &s) {
            return;
        }
        let text = format!("({0}, ({0}, {shot}), {1})", s.text, op.tag.owner_r);
        let ev = Ev::Text(&text);
        x.place.set(x.stand);
        let mut ids = self.choose_targets(&x, op, &ev);
        x.place.set(None);
        let Do::Damage { raw, .. } = &op.what else {
            if ids.is_empty() {
                ids = self.choose_targets(&x, op, &ev); // it has walked up to its enemy like a member
            }
            *x.hits.borrow_mut() = self.stamp(&ids);
            return;
        };
        let (p, ratio) = (&c.prof[i], s.spec.ratio);
        let atk = fdiv(self.party[i][0] * ratio, 1000);
        let mult = if x.critical { fdiv(p.crit_damage * ratio, 1000) as f64 / 1000.0 } else { 1.0 };
        for &j in ids.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let (defense, void) = self.guarded(j);
            let bucket = 1.0 + void as f64 / 1000.0 - self.cut(j) - self.servant_cut(j);
            let key = self.key(j);
            let roll = self.roll(c.ids[i], &op.tag.owner_r, &ev, &key, "damage");
            let (weak, element) = self.matchup(i, j, 0);
            let value = damage(atk, defense, raw / 100.0, mult, weak, bucket, roll, element);
            ev!(self, "servant_hit", c.ids[i], "{key}|{value}");
            self.credit_clip(j, value, Some(i), Some(&ev));
        }
    }
    /// Loss in proportion to max HP.
    fn share(&mut self, i: usize, k: usize) -> i64 {
        fdiv(self.stats(i).hp * self.c.ctx.loss[k], 1000)
    }
    fn starve(&mut self, i: usize, n: i64) {
        // The hit may have taken the member down.
        if self.tab.is_some() && !self.present(i) {
            return;
        }
        let r = &mut self.m[i].raid;
        let fresh = r.hunger == 0;
        r.hunger_token += fresh as i64;
        r.hunger = (r.hunger + n).min(99);
        let token = r.hunger_token;
        if fresh {
            self.at(self.now.addi(1), P_END, E::Hunger(i, token));
        }
    }
    fn hunger_tick(&mut self, i: usize, token: i64) {
        let r = &self.m[i].raid;
        if r.hunger_token != token || r.hunger == 0 || !self.present(i) {
            return;
        }
        let damage = self.share(i, 1) * self.m[i].raid.hunger;
        let text = if self.tab.is_some() {
            let r = &mut self.m[i].raid;
            r.hungers += 1;
            format!("('enemy', 'hunger', {})", r.hungers - 1)
        } else {
            format!("('enemy', 'hunger', {token}, {})", self.now.repr())
        };
        self.hurt(i, damage, "飢餓", &Ev::Text(&text), false);
        self.at(self.now.addi(1), P_END, E::Hunger(i, token));
    }
    /// status_effects.Landing.status of a member. True when the ailment takes hold.
    fn afflict(&mut self, i: usize, k: usize, chance: i64, seconds: Dec, ev: &Ev) -> bool {
        let until = self.now.add(seconds);
        if self.m[i].raid.until[k].gt(until) {
            return false;
        }
        let up = match k {
            1 => [ix(1013), ix(1014)],
            4 => [ix(1033), ix(1034)],
            _ => panic!("unsupported: ailment {k} on a member"),
        };
        let own = self.tab.map_or(0, |t| t.member_ep) + self.m[i].raid.acc[k];
        let resist = own + self.v(i, ix(1003)) - self.v(i, ix(1004)) + self.v(i, up[0]) - self.v(i, up[1]);
        let p = (chance.max(0) - resist.max(0)).clamp(0, 1000);
        let key = format!("('player', {})", self.c.ids[i]);
        let boss = self.raid.expect("raid").name_r.as_str();
        if !self.chance(boss, k as i64, "'enemy'", ev, "status", key.as_str(), p) {
            return false;
        }
        let r = &mut self.m[i].raid;
        r.until[k] = until;
        r.acc[k] += 200;
        true
    }
    /// subscriptions.abnormal
    fn abnormal(&mut self, i: usize, k: usize, ev: &Ev) {
        if self.present(i) {
            self.m[i].raid.ail |= 1 << k;
            self.notify(Topic::AllyReceiveAbnormal, Who::M(i), ev, Note { value: Num::I(k as i64), ..Note::default() });
        }
    }
    fn ignite(&mut self, i: usize, chance: i64, seconds: i64, ev: &Ev) {
        if self.safe(i, STATE_SAFE) || self.tab.is_some() && !self.present(i) || !self.afflict(i, 1, chance, Dec::int(seconds), ev) {
            return;
        }
        self.m[i].raid.burn_token += 1;
        let token = self.m[i].raid.burn_token;
        if !self.measure {
            self.abnormal(i, 1, ev);
        }
        self.at(self.now.addi(1), P_END, E::Burning(i, token, seconds));
    }
    fn burning(&self, i: usize) -> bool {
        self.m[i].raid.ail & 2 != 0
    }
    fn burn_tick(&mut self, i: usize, token: i64, left: i64) {
        if self.m[i].raid.burn_token != token || !self.present(i) || !(self.measure || self.burning(i)) {
            return;
        }
        let damage = self.share(i, 0);
        self.hurt(i, damage, "炎上", &Ev::Text(&format!("('enemy', 'burn', {token}, {left})")), false);
        if left > 1 {
            self.at(self.now.addi(1), P_END, E::Burning(i, token, left - 1));
        } else {
            self.m[i].raid.ail &= !2;
        }
    }
    /// GospelMartyrdomAction: level 1 to 4 draws that many of four debuffs, level 5 dies through invincibility.
    fn martyr(&mut self, open: &str) {
        for i in 0..self.c.field {
            let n = self.m[i].raid.gospel;
            if n == 0 || !self.present(i) {
                continue;
            }
            if n < 5 {
                let boss = self.raid.expect("raid").name_r.as_str();
                let mut draws = [(0.0, 0); 4];
                for (k, x) in draws.iter_mut().enumerate() {
                    *x = (self.priority(boss, "'martyr'", &Ev::Text(&format!("{open}, {k})")), self.c.ids[i], "select"), k);
                }
                draws.sort_by(|a, b| fcmp(&a.0, &b.0));
                if draws[..n as usize].iter().any(|x| x.1 == 1) {
                    self.m[i].raid.down = self.now.addi(30); // DEF -50%. ATK, max HP and chain limits are not modelled
                }
                continue;
            }
            let kill = "殉教令 즉사";
            self.note_taken(i, kill, |t| t.0 += 1);
            if !self.measure {
                self.m[i].invincible = Dec::ZERO;
                self.lose(i, MARTYR_KILL, kill, &Ev::Text(&format!("{open})")), 99.0);
            }
        }
    }
    /// A field member started a normal attack, an action skill or its part of a chain.
    fn acted(&mut self, i: usize, chain: bool) {
        if self.blizzard && i < self.c.field {
            let n = self.m[i].raid.acts;
            self.m[i].raid.acts += 1;
            if !(chain && self.c.common.safe[DOT_SAFE]) {
                self.at(self.now, P_NORMAL, E::Freeze(i, n));
            }
        }
    }
    fn freeze_cost(&mut self, i: usize, n: i64) {
        if self.present(i) {
            let damage = self.share(i, 2);
            self.hurt(i, damage, "ブリザード", &Ev::Text(&format!("('enemy', 'blizzard', {n})")), false);
        }
    }

    // ---- boss tab: stages, facilities, boss clock (boss_tab.py) --------------------------------------------------

    fn level(&self, tab: &'c Tab) -> &'c Level {
        &tab.level[[0, 0, 1, 3, 2][self.phase as usize]]
    }
    fn body_defense(&mut self) {
        if let Some(tab) = self.tab {
            self.foe_mut(0).base = self.level(tab).defense;
        }
    }
    fn pool(&mut self, max: i64, left: i64) {
        let e = self.foe_mut(0);
        (e.hp_max, e.hp) = (max as f64, left as f64);
        self.body_defense();
    }
    /// 풍요의 여신상: every living member of the field, no crit, no element. Each heal takes one stack of hunger.
    fn statue(&mut self, n: i64) {
        let x = self.tab.and_then(|t| t.statue.as_ref()).expect("statue");
        for j in 0..self.c.field {
            if !self.present(j) {
                continue;
            }
            let id = self.c.ids[j];
            let u = self.priority("'facility'", "'statue'", &Ev::Text(&n.to_string()), id, "heal");
            let more = (1000 + self.v(j, ix(112)) - self.v(j, ix(113))).max(0);
            let value = (x.power * x.ratio * (1.0 - x.spread + 2.0 * x.spread * u) * more as f64 / 1000.0) as i64;
            if value <= 0 {
                continue;
            }
            let r = &mut self.m[j].raid;
            r.hunger = (r.hunger - 1).max(0);
            let (old, hp) = (self.m[j].hp, self.stats(j).hp);
            let new = D1000.min(old.add(Dec::int(value).muli(1000).divi(hp)));
            self.m[j].hp = new;
            if !new.eq(old) {
                self.invalidate(j, 7);
            }
            ev!(self, "heal", "facility", "statue|{id}|{value}|{}", new.sub(old));
            let note = Note { recipient: Some(j), value: Num::I(value), ..Note::default() };
            self.notify(Topic::ReceiveRecovery, Who::M(j), &Ev::Text(&format!("('statue', {n}, {id})")), note);
        }
        self.at(self.now.add(x.every), P_CLIP, E::Statue(n + 1));
    }
    /// 동결진: the body steps on it whenever it can be hit, then the trap is gone for its repair time.
    fn trap(&mut self, n: i64) {
        let x = self.tab.and_then(|t| t.trap.as_ref()).expect("trap");
        if self.boss_in && self.foe(0).flags & 4 == 0 {
            let r = self.status(0, FREEZE as i64, x.chance, x.seconds, BOSS, "'trap'", &Ev::Text(&n.to_string()));
            note!(self, "trap", "{r}");
            self.at(self.now.add(x.repair), P_CLIP, E::Trap(n + 1));
        } else {
            self.at(self.now.addi(1), P_CLIP, E::Trap(n));
        }
    }

    /// Boss time at battle time t. A frozen boss waits, walks and charges slower, its motions keep their length.
    fn boss_at(&self, t: Dec) -> Dec {
        let lost = Dec::int(1).sub(Dec::int(self.tab.expect("boss tab").frozen).divi(1000));
        let mut sum = Dec::ZERO;
        for &(a, b) in self.t.slow.iter().filter(|s| s.0.lt(t)) {
            sum = sum.add(lost.mul(t.min(b).sub(a)));
        }
        t.sub(sum)
    }
    fn boss_now(&self) -> Dec {
        if self.t.slow.is_empty() {
            self.now
        } else {
            self.boss_at(self.now)
        }
    }
    fn battle_at(&self, mut b: Dec) -> Dec {
        let rate = Dec::int(self.tab.expect("boss tab").frozen).divi(1000);
        for &(start, end) in &self.t.slow {
            if b.le(start) {
                break;
            }
            if b.sub(start).le(rate.mul(end.sub(start))) {
                return start.add(b.sub(start).div(rate));
            }
            b = b.add(Dec::int(1).sub(rate).mul(end.sub(start)));
        }
        b
    }
    /// Gives every pending event of the boss script a new time.
    fn move_script(&mut self, to: impl FnMut(&Self, usize, Dec) -> Dec) {
        self.move_events(|e| matches!(e, E::Phase(..)), to);
    }
    /// New times for the pending events that `mine` picks. The order of equal times stays.
    fn move_events(&mut self, mine: impl Fn(&E) -> bool, mut to: impl FnMut(&Self, usize, Dec) -> Dec) {
        let mut q = std::mem::take(&mut self.q).into_vec();
        let mut k = 0;
        for it in &mut q {
            if self.slab[it.k as usize].as_ref().is_some_and(&mine) {
                it.t = to(self, k, it.t);
                it.f = it.t.approx();
                k += 1;
            }
        }
        self.q = q.into();
    }
    fn moved(&mut self) {
        self.pose_gen += 1;
        self.boss_pt.0 = NEVER;
    }
    /// The freeze or the step changed. Beyond this step the rate is not known yet.
    fn retime(&mut self) {
        // One pass over a taken queue: boss times with the old spans first, then the new spans, then the new times.
        let mut q = std::mem::take(&mut self.q).into_vec();
        let script = |s: &Self, it: &It| matches!(s.slab[it.k as usize], Some(E::Phase(..)));
        let mine: Vec<Dec> = q.iter().filter(|it| script(self, it)).map(|it| self.boss_at(it.t)).collect();
        let (now, boss, (slowable, end)) = (self.now, self.boss_now(), self.t.pace);
        self.t.slow.retain(|s| s.0.lt(now));
        self.t.slow.iter_mut().for_each(|s| s.1 = s.1.min(now));
        let until = self.foe(0).until[FREEZE];
        if slowable && until.gt(now) && end.gt(boss) {
            let frozen = self.tab.expect("boss tab").frozen;
            self.t.slow.push((now, until.min(now.add(end.sub(boss).muli(1000).divi(frozen)))));
        }
        let mut k = 0;
        for it in &mut q {
            if script(self, it) {
                it.t = now.max(self.battle_at(mine[k]));
                it.f = it.t.approx();
                k += 1;
            }
        }
        self.q = q.into();
        self.moved();
    }
    fn set_pace(&mut self, slowable: bool, span: Dec) {
        self.t.pace = (slowable, self.boss_now().add(span));
        if !self.t.slow.is_empty() || self.foe(0).until[FREEZE].gt(self.now) {
            self.retime();
        }
    }
    /// The running motion ends earlier or later: every later event of the boss moves with its end.
    fn shift(&mut self, delta: Dec) {
        self.move_script(|s, _, t| if t.gt(s.now) { s.now.max(t.add(delta)) } else { t });
        if self.phase < ASSAULT {
            self.move_start += delta.f64();
            self.moved();
        }
    }

    // ---- boss tab: what the named actions do ------------------------------------------------------------

    fn act_part(&mut self, tab: &'c Tab, part: Part, wait: Dec) {
        let next = match part {
            Part::Barrier => tab.barrier.as_ref().map(|_| (Dec::ZERO, P::Raise)),
            Part::Heart => tab.heart.as_ref().map(|x| (x.count, P::CountBurning)),
            Part::Dread => tab.dread.as_ref().map(|x| (x.at, P::Dread)),
            Part::Sinner => tab.sinner.as_ref().map(|x| (x.at, P::Sinner)),
            Part::Fanatic => tab.fanatic.as_ref().map(|x| (x.at, P::Fanatic)),
            Part::Appeal => tab.appeal.map(|x| (x.0, P::Boast)),
            Part::Stardust => tab.stardust.map(|x| (x.0, P::Stardust)),
            Part::Cure => tab.cure.map(|x| (x.0, P::Cure)),
            Part::Grace => tab.grace.map(|x| (x.0, P::Grace)),
            // After the summon of the same instant.
            Part::Flock => tab.grace.filter(|_| self.phase < ASSAULT).map(|_| (Dec::new(1, -2), P::NoFlock)),
        };
        if let Some((at, p)) = next {
            self.later(wait.add(at), p);
        }
    }
    fn gimmick(&mut self, p: P, tab: &'c Tab) {
        match p {
            P::Raise => {
                let x = tab.barrier.as_ref().expect("barrier");
                self.t.barrier = if self.phase != ASSAULT { fdiv(self.foe(0).hp_max as i64 * x.hp, 1000) } else { 0 };
                self.t.barrier_from = self.now;
                self.t.barriers.push((self.now, None));
                self.later(x.seconds, P::Lower);
            }
            P::Lower => {
                let x = tab.barrier.as_ref().expect("barrier");
                if self.t.barrier != 0 {
                    self.t.barrier = 0;
                    self.later(x.length.sub(x.seconds).sub(Dec::new(1, -3)), P::Through);
                }
            }
            // Not broken: resonance up and a share of everybody's max HP is gone for good. HP above the new maximum is cut off.
            P::Through => {
                let x = tab.barrier.as_ref().expect("barrier");
                note!(self, "barrier_held", "");
                self.resonate(x.resonance);
                for i in 0..self.c.field {
                    if self.present(i) {
                        let max = self.stats(i).hp;
                        let hp = self.m[i].hp.muli(max);
                        self.lower_stat(i, ix(81), x.max_hp, None);
                        let max = self.stats(i).hp;
                        self.m[i].hp = D1000.min(hp.divi(max));
                        self.refresh();
                    }
                }
            }
            P::Dread => {
                let x = tab.dread.as_ref().expect("dread");
                let (ids, text) = self.reached_by(0, "Skill001B", x.targets);
                for i in ids {
                    if self.safe(i, STATE_SAFE) {
                        continue;
                    }
                    if let Some(g) = self.c.prof[i].gauge {
                        self.m[i].gauge = Dec::ZERO.max(self.m[i].gauge.sub(Dec::int(g).muli(x.charge).divi(1000)));
                    }
                    let ev = Ev::Text(&text);
                    let k = self.level_of_faith();
                    if self.afflict(i, 4, x.value[k], x.seconds[k], &ev) {
                        self.abnormal(i, 4, &ev);
                        let end = self.m[i].raid.until[4];
                        self.stop(i, end);
                        self.at(end, P_END, E::Recovered(i, 4, end));
                    }
                }
            }
            P::Sinner => {
                let x = tab.sinner.as_ref().expect("sinner");
                for i in self.reached_by(1, "Skill003A", x.targets).0 {
                    for code in [ix(11), ix(21)] {
                        let k = self.level_of_faith();
                        self.lower_stat(i, code, x.value[k], Some(x.seconds[k]));
                    }
                }
            }
            P::Fanatic => {
                let x = tab.fanatic.as_ref().expect("fanatic");
                let (ids, text) = self.reached_by(2, "Skill003B", x.targets);
                for i in ids {
                    if self.safe(i, SKILL_SAFE) {
                        continue;
                    }
                    let value = fdiv(self.stats(i).hp * x.value[self.level_of_faith()], 1000);
                    self.hurt(i, value, "Skill003B", &Ev::Text(&text), false);
                    let e = self.foe_mut(0);
                    let gain = value.min((e.hp_max - e.hp) as i64);
                    e.hp += gain as f64;
                    self.t.dealt -= gain;
                }
            }
            P::Boast => {
                let (_, code, v, seconds) = tab.appeal.expect("appeal");
                self.brace(code, v, seconds);
            }
            P::Stardust => {
                let (_, up, seconds) = tab.stardust.expect("stardust");
                self.t.star_up = (self.now.add(seconds), up * self.t.eaten);
            }
            P::Cure => {
                let (_, heal, more, crest) = tab.cure.expect("cure");
                let ids = self.fires();
                self.heal_enemy(0, heal + more * ids.len() as i64);
                for i in ids {
                    for code in [PASSION, IMPACT] {
                        let held = self.m[i].stacks[code];
                        if held != 0 {
                            self.stack(i, code, -crest.min(held), "'FlameCure'", &Ev::Text(""), i, None);
                        }
                    }
                }
            }
            P::Grace => self.raise(0, self.level_of_faith()),
            P::NoFlock => {
                if self.adds.is_empty() {
                    let (at, length, planned) = tab.grace.expect("grace");
                    self.later(at.sub(Dec::new(1, -2)), P::Grace);
                    self.shift(length.sub(planned));
                }
            }
            P::Doze => {
                if self.t.asleep {
                    let (every, heal, ice) = tab.hibernation;
                    self.heal_enemy(0, heal);
                    self.ice += ice;
                    self.later(every, P::Doze);
                }
            }
            P::MayWake => {
                self.t.sleep_over = true;
                self.check_clear(false);
            }
            _ => unreachable!("main script"),
        }
    }
    fn fires(&self) -> Vec<usize> {
        (0..self.c.field).filter(|&i| self.present(i) && self.burning(i)).collect()
    }
    fn break_barrier(&mut self) {
        let x = self.tab.and_then(|t| t.barrier.as_ref()).expect("barrier");
        let took = self.now.sub(self.t.barrier_from);
        *self.t.barriers.last_mut().expect("barrier") = (self.t.barrier_from, Some(took));
        note!(self, "barrier_broken", "{:?}", took.f64());
        self.pulsation();
        self.shift(took.add(x.down).sub(x.length));
    }
    /// A stat of a member goes down, None: for good.
    fn lower_stat(&mut self, i: usize, code: usize, v: i64, seconds: Option<Dec>) {
        if self.safe(i, STATE_SAFE) {
            return;
        }
        let end = self.now.add(seconds.unwrap_or(Dec::int(1_000_000)));
        self.grant += 1;
        let k = TKey { j: i, code, actor: BOSS, own: 0, src: Src::Grant(self.grant) };
        self.put_timed(k, v, end, false);
        if seconds.is_some() {
            self.at(end, P_END, E::Clear(k, end));
        }
    }
    /// Skill001B of 기아 feeds the boss by the share of HP it takes.
    fn beta(&mut self, tab: &'c Tab, i: usize, damage: i64) {
        if let (Some((per, delay)), true) = (tab.beta, damage > 0 && self.present(i)) {
            let extra = ((damage * 100) as f64 / self.stats(i).hp as f64) as i64 / per;
            if extra != 0 {
                self.later(delay, P::Feed(extra));
            }
        }
    }
    /// Members that a skill of 천사 reaches: faith + extra at random, without those who dodge it. And the text of the event.
    fn reached_by(&mut self, k: usize, name: &str, extra: i64) -> (Vec<usize>, String) {
        let serial = self.t.drawn[k];
        self.t.drawn[k] += 1;
        let text = format!("('enemy', '{name}', ('state', {serial}))");
        let ids = (0..self.c.field).filter(|&i| self.present(i)).collect();
        let boss = self.raid.expect("raid").name_r.as_str();
        let ids = self.drawn(ids, boss, &text, self.level_of_faith() + extra as usize);
        // A use of its own, apart from the action's hits.
        let using = (1000 + k as i64, serial);
        (ids.into_iter().filter(|&i| !self.avoids(i, name, using, &text, &Ev::Text(&text))).collect(), text)
    }
    /// Cannot act: the running motion is cut and its charge is lost, no force chain, no dodge. The gauge goes on filling.
    fn stop(&mut self, i: usize, end: Dec) {
        let now = self.now;
        let m = &mut self.m[i];
        m.epoch += 1;
        m.action_until = now;
        m.immune = Dec::ZERO;
        (m.busy, m.tail, m.raid.stopped) = (end, end, end);
        note!(self, "stopped", "{}|{:?}", self.c.ids[i], end.f64());
        if self.c.prof[i].gauge.is_some() {
            self.check_ready(i);
        }
    }

    /// Paralysis taken away: the member acts from now on. What waited for the end of the stop moves here, nothing is added.
    fn release(&mut self, i: usize) {
        let (now, end) = (self.now, std::mem::take(&mut self.m[i].raid.stopped));
        if end.le(now) || !self.m[i].busy.eq(end) {
            return;
        }
        (self.m[i].busy, self.m[i].tail) = (now, now);
        self.move_events(|e| matches!(e, E::Normal(j, _) | E::Ready(j) if *j == i), |_, _, t| if t.eq(end) { now } else { t });
        note!(self, "released", "{}", self.c.ids[i]);
        self.wake_followers();
    }

    // ---- boss tab: assault and line 3 -------------------------------------------------------------------

    /// What the begin() of a line does, for a stage of this section.
    fn stage(&mut self, phase: u8) {
        self.origin = self.point(0);
        self.t.walks.clear();
        self.phase = phase;
        self.held_kind = NEVER as u8;
        self.waiting = false;
        self.t.barrier = 0;
        self.moved();
        note!(self, "phase", "");
        self.start_script();
    }
    /// The transition itself takes no battle time.
    fn enter_assault(&mut self, tab: &'c Tab) {
        self.stage(ASSAULT);
        self.pool(tab.assault, tab.assault);
        let (code, cut, seconds) = tab.entry_cut;
        if cut != 0 {
            self.brace(code, cut, seconds);
        }
        if tab.entry_fire != 0 {
            self.set_fire(self.hellfire + tab.entry_fire);
        }
        if tab.entry_resonance != 0 {
            self.resonate(tab.entry_resonance);
        }
        if let Some((chance, seconds)) = tab.entry_burn {
            let ids: Vec<usize> = (0..self.c.field).filter(|&i| self.present(i) && self.boss_reaches(i)).collect();
            for i in ids {
                self.ignite(i, chance, seconds, &Ev::Text("('enemy', 'ModeChange', 0, 0)"));
            }
        }
        self.row(0, false, 0);
    }
    /// boss_tab.guard: a damage cut of the body, the highest of a code counts.
    fn brace(&mut self, code: usize, cut: i64, seconds: Dec) {
        let end = self.now.add(seconds);
        self.t.guards.push((code, cut, end));
        let mods = &mut self.foe_mut(0).mods;
        match mods.iter_mut().find(|m| m.0 == code) {
            Some(m) => m.1 = m.1.max(cut),
            None => mods.push((code, cut)),
        }
        self.at(end, P_CUT, E::EndCut(code));
    }
    fn end_cut(&mut self, code: usize) {
        let now = self.now;
        self.t.guards.retain(|g| g.2.gt(now));
        let left = self.t.guards.iter().filter(|g| g.0 == code).map(|g| g.1).max().unwrap_or(0);
        self.foe_mut(0).mods.iter_mut().filter(|m| m.0 == code).for_each(|m| m.1 = left);
    }
    fn break_assault(&mut self) {
        let tab = self.tab.expect("boss tab");
        self.t.broken = Some(self.now);
        self.t.break_queued = false;
        self.phase_flags(0, false);
        self.stage(LAST);
        self.pool(tab.line, tab.last);
        note!(self, "assault_break", "");
        for (n, _) in self.adds.clone() {
            let victim = self.key(n);
            self.remove_add(n, true);
            self.notify(Topic::DeadEnemy, Who::None, &Ev::Death(&victim, Some(&Ev::Text("'assault_break'"))), Note::default());
        }
        let (count, energy, delay) = tab.orbs;
        for _ in 0..count {
            self.at(self.now.add(delay), P_CLOCK, E::BreakOrb(energy));
        }
        self.row(1, false, 0);
    }
    /// boss_tab.step: rows of an action list until one takes time.
    fn row(&mut self, list: usize, mut looped: bool, mut n: usize) {
        let tab = self.tab.expect("boss tab");
        loop {
            let rows = &tab.lists[list];
            if n == rows[usize::from(looped)].len() {
                (looped, n) = (true, 0);
            }
            let mut row = rows[usize::from(looped)][n];
            n += 1;
            let asked = match row {
                Row::Skill(a, _) => Some(a),
                // one question for the whole choice, before it is made
                Row::Pick(k) => match tab.picks[k][0] {
                    Row::Skill(a, _) | Row::Unless(a, ..) => Some(a),
                    _ => None,
                },
                _ => None,
            };
            if asked.is_some_and(|a| self.jammed(a)) {
                continue;
            }
            self.t.place = (list, looped, n);
            if let Row::Pick(k) = row {
                let text = format!("({}, {})", ["'assault'", "'broken'"][list], self.t.picks[list]);
                self.t.picks[list] += 1;
                let boss = self.raid.expect("raid").name_r.as_str();
                let u = self.priority(boss, "'enemy_pick'", &Ev::Text(&text), 0, "select");
                let x = &tab.picks[k];
                row = x[((u * x.len() as f64) as usize).min(x.len() - 1)];
            }
            match row {
                Row::Wait(t) | Row::Walk(t, ..) | Row::Charge(t) => self.set_pace(true, t),
                _ => self.set_pace(false, Dec::ZERO),
            }
            let mut span = Dec::ZERO;
            match row {
                Row::Skill(a, t) => {
                    self.act(a, self.now);
                    span = t;
                }
                Row::Unless(a, t, skip) => {
                    if self.adds.is_empty() {
                        self.act(a, self.now);
                        n += skip;
                        self.t.place = (list, looped, n);
                        span = t;
                    }
                }
                Row::Pose(t) => span = t,
                Row::Wait(t) => {
                    self.normals(t);
                    span = t;
                }
                Row::Walk(t, d, speed) => {
                    let start = self.boss_now().f64();
                    self.t.walks.push((start, d, speed));
                    self.moved();
                    self.normals(t);
                    span = t;
                }
                Row::Charge(t) => {
                    self.phase_flags(28, false);
                    span = t;
                }
                Row::Strike => return self.at(self.now, P_ENTRY, E::Whole),
                Row::Summon(cmd, kind, r, by_faith, delay) => {
                    let r = if by_faith { Some(self.c.ctx.faith[self.level_of_faith()]) } else { r };
                    self.summon(cmd, kind, r, delay);
                }
                Row::Hush(t) => self.normal_end = self.boss_now().add(t),
                Row::Resume => self.normal_end = self.boss_now(),
                // resume_boss goes on
                Row::Nightmare(limit) => {
                    self.t.clear_limit = limit;
                    return self.hide(NIGHTMARE);
                }
                // wake goes on
                Row::Hibernate(t) => return self.sleep(tab, t),
                Row::Faith => self.faith_check(),
                Row::Appeal(a) => self.pattern_call(P::Appeal(a)),
                Row::Predation(t) => self.later(t, P::Predation),
                Row::Burn(t) => self.later(t, P::Burn),
                Row::Resonate(v, t) => self.later(t, P::Resonate(v)),
                Row::Pulse(t) => self.later(t, P::Pulsation),
                Row::Absorb(t) => self.later(t, P::Absorb),
                Row::Meteor(shower) => self.pattern_call(P::Meteor(shower)),
                Row::Pick(_) => unreachable!("nested choice"),
            }
            if !span.is_zero() {
                return self.later(span, P::Row(list, looped, n));
            }
        }
    }
    fn go_on(&mut self) {
        let paused = self.normal_end; // the pause of the normals has its own clock
        self.start_script();
        self.normal_end = self.normal_end.max(paused);
        let (list, looped, n) = self.t.place;
        self.row(list, looped, n);
    }
    /// Hibernation of 빙하: no damage, no target, until every add is gone.
    fn sleep(&mut self, tab: &'c Tab, seconds: Dec) {
        (self.t.asleep, self.t.sleep_over) = (true, false);
        let mut live = Ids::new();
        self.adds.iter().for_each(|a| live.push(a.0));
        self.set_live(live);
        self.boss_in = false;
        self.phase_flags(29, false);
        self.later(tab.hibernation.0, P::Doze);
        self.later(seconds, P::MayWake);
    }
    fn wake(&mut self) {
        self.t.asleep = false;
        self.boss_in = true;
        let mut live = self.live;
        live.push(0);
        self.set_live(live);
        self.phase_flags(0, false);
        self.go_on();
    }
    fn tab_result(&self) -> TabResult {
        let (t, ids) = (&self.t, &self.c.ids);
        let f = |x: Option<Dec>| x.map(|x| x.f64());
        TabResult {
            won: f(t.won),
            entry: f(t.entry),
            broken: f(t.broken),
            failed: f(t.failed),
            lost: f(t.lost),
            stage: self.phase as i64,
            dealt: t.dealt,
            barriers: t.barriers.iter().map(|b| (b.0.f64(), f(b.1))).collect(),
            fallen: t.fallen.iter().map(|x| (ids[x.0], x.1.f64(), x.2 as i64)).collect(),
            down: (0..self.c.field).filter(|&i| self.m[i].hp.is_zero()).map(|i| ids[i]).collect(),
        }
    }

    /// Adds walk up, then attack as long as that generation lives.
    fn add_walk(&mut self, n: Id, enemy: i64) {
        if self.raiders.get(&enemy).is_none_or(|r| r.hits.is_empty()) {
            return;
        }
        let (x, z) = self.point(n);
        let goal = self.pose().0 - 5.5;
        let t = (hypot((x - goal).max(0.0), z) - 1.5).max(0.0) / self.foe_db[&enemy].speed;
        let into = self.outside(n, None);
        let t = match self.far_shot(n) {
            _ if into != 0.0 => {
                let holds = self.hold_adds && !(self.foe(n).intro && self.main().is_some());
                let x = if holds { x } else { x.min(self.edge()) };
                into + match self.far_shot(n) {
                    Some(shot) => x - self.shot_goal(shot, x, goal + self.foe(n).body.b[2] / 2.0),
                    None => hypot((x - goal).max(0.0), z) - 1.5,
                }.max(0.0) / self.foe_db[&enemy].speed
            }
            Some(shot) => (x - self.shot_goal(shot, x, goal + self.foe(n).body.b[2] / 2.0)).max(0.0) / self.foe_db[&enemy].speed,
            None => t,
        };
        let t = if self.walk().is_some() { 0.0 } else { t }; // add_attack looks whether somebody is in reach
        // The timer of the first attack starts when the unit is made.
        let t = Self::thousandths(t.max(self.raiders[&enemy].interval.f64()));
        let uid = self.foe(n).uid;
        self.at(self.now.add(t), P_AUTO, E::AddAct(n, uid));
    }
    fn attacker(&self, n: Id, uid: u32) -> Option<&'c Raider> {
        let e = self.foes.get(n as usize)?.as_ref()?;
        (e.uid == uid).then(|| &self.raiders[&e.enemy])
    }
    /// ATK, crit chance, crit damage and repeat chance of an add.
    fn add_nums(&self, n: Id, row: &Raider) -> (i64, i64, i64, i64) {
        match self.tab {
            Some(t) => {
                let e = self.foe(n);
                let x = t.adds[&e.enemy].nums[e.grade];
                (x.attack, x.crit, x.crit_damage, x.combo)
            }
            None => (self.c.incoming.expect("enemy ATK")[2], row.crit, row.crit_damage, row.combo),
        }
    }
    /// An add that holds strikes only what its own attack box covers from the spawn point, one that advances has walked up.
    fn reaches(&mut self, n: Id) -> bool {
        if self.walk().is_some() {
            return !self.in_reach(n).is_empty() || self.aimed(n).is_none();
        }
        if !self.hold_adds {
            return true;
        }
        let (x, z) = self.point(n);
        let body = &self.foe(n).body;
        let [typ, reach, depth, _, high] = body.attack;
        let width = body.b[2];
        let gap = x - width / 2.0 - (self.pose().0 - 5.5);
        if let Some((low, high, _)) = self.far_shot(n) {
            return low <= gap && gap <= high;
        }
        if typ == 1.0 {
            gap <= if reach != 0.0 { reach } else { high } && z.abs() <= depth / 2.0 + 0.5
        } else {
            gap <= high
        }
    }
    fn add_attack(&mut self, n: Id, uid: u32) {
        let Some(row) = self.attacker(n, uid) else { return };
        // The target of a walking add is chosen when the attack begins. Nobody in reach: it looks again soon.
        let walk = self.walk().filter(|_| !self.hold_adds);
        let numb = self.jam().is_some() && self.numb(n);
        if walk.is_none() && numb {
            return self.hold_still(n, uid, None);
        }
        if let Some(t) = walk.and_then(|_| self.wait_outside(n)) {
            return self.at(t, P_AUTO, E::AddAct(n, uid));
        }
        let reach = self.reaches(n);
        if let (false, Some(w)) = (reach, walk) {
            return self.at(self.now.add(w.every), P_AUTO, E::AddAct(n, uid));
        }
        if walk.is_some() {
            self.foe_mut(n).struck = self.in_reach(n).first().copied();
        }
        if numb {
            return self.hold_still(n, uid, None);
        }
        if let Some(jam) = self.jam().filter(|_| reach && self.foe(n).active(5, self.now) && !self.foe(n).active(6, self.now)) {
            if self.outside(n, None) == 0.0 && self.charmed(n, jam.charm) {
                return self.at(self.now.add(row.interval), P_AUTO, E::AddAct(n, uid));
            }
        }
        let rest = self.resting(n);
        if rest != 0.0 {
            return self.at(self.now.add(Self::thousandths(rest + 0.001)), P_AUTO, E::AddAct(n, uid));
        }
        if !reach {
            return self.at(self.now.add(row.interval), P_AUTO, E::AddAct(n, uid));
        }
        self.first_deed(n);
        self.start_flight(n, uid);
        let serial = self.foe(n).acts;
        self.foe_mut(n).acts += 1;
        for (k, h) in row.hits.iter().enumerate() {
            self.at(self.now.add(h.0), P_AUTO, E::AddBlow(n, uid, serial, k));
        }
        let wait = self.next_wait(n, row, serial);
        let wait = self.frozen_wait(n, wait, row.length);
        self.at(self.now.add(row.length).add(wait), P_AUTO, E::AddAct(n, uid));
    }
    /// Seconds between the end of a normal attack or heal and the next one.
    fn next_wait(&mut self, n: Id, row: &Raider, serial: i64) -> Dec {
        // UnitAttackContinuous: the chance drops by 100 per mille per success, a failure starts over.
        let key = self.key(n);
        let p = (self.add_nums(n, row).3 - 100 * self.foe(n).repeats).max(0);
        // The boss tab leaves the slot out: the key of the add tells it already.
        let seat = if self.tab.is_some() || self.main().is_some_and(|m| m.add_seat) { 0 } else { n as i64 };
        let again = self.chance("'add'", "'combo'", &key, &Ev::Text(&serial.to_string()), "combo", seat, p);
        let e = self.foe_mut(n);
        e.repeats = if again { e.repeats + 1 } else { 0 };
        if again { REPEAT_WAIT } else { row.interval }
    }
    fn add_land(&mut self, n: Id, uid: u32, serial: i64, k: usize) {
        let c = self.c;
        let Some(row) = self.attacker(n, uid) else { return };
        if self.jam().is_some() && self.numb(n) {
            return; // its motion is cut
        }
        let ids: Vec<usize> = (0..c.field).filter(|&i| self.present(i) && self.can_strike(n, i)).collect();
        if ids.is_empty() {
            return;
        }
        let whole = format!("('add', {}, {serial})", self.key(n));
        let text = format!("{}, {k})", &whole[..whole.len() - 1]);
        let ev = Ev::Text(&text);
        // fly_hate: a harpy strikes the member that its running attack is aimed at.
        let who = if c.common.aim.fly_hate.is_some() && self.foe_db[&self.foe(n).enemy].flies && self.foe(n).struck.is_some_and(|i| ids.contains(&i)) { &Reach::Near } else { &row.who };
        let i = match who {
            Reach::Far => ids.into_iter().max_by(|&a, &b| fcmp(&c.stand[a], &c.stand[b]).then_with(|| c.ids[a].cmp(&c.ids[b]))).unwrap(),
            Reach::Random => {
                let mut v = vec![];
                for i in ids {
                    v.push((self.priority("'add'", "'enemy_target'", &ev, c.ids[i], "select"), i));
                }
                v.into_iter().min_by(|a, b| fcmp(&a.0, &b.0)).unwrap().1
            }
            Reach::Near if self.foe(n).struck.is_some_and(|i| ids.contains(&i)) => self.foe(n).struck.unwrap(),
            Reach::Near => {
                let z = self.point(n).1;
                let far = |i: usize| 5.0 * c.stand[i] + 7.5 * (self.lane(i) - z).abs();
                let order = |a: usize, b: usize| (a >= c.nf).cmp(&(b >= c.nf)).then_with(|| fcmp(&far(a), &far(b)));
                ids.into_iter().min_by(|&a, &b| order(a, b).then_with(|| c.ids[a].cmp(&c.ids[b]))).unwrap()
            }
        };
        let (force, crit, crit_damage, _) = self.add_nums(n, row);
        let attack = fdiv(force * (1000 + self.enemy_up(n)), 1000);
        self.enemy_hit(i, attack, row.hits[k].1, false, "잡몹 평타", (-1 - uid as i64, serial), &whole, &ev, crit, crit_damage, false);
    }

    // ---- normal attacks (clip_dispatch.Dispatch) -----------------------------------------------

    fn stack(&mut self, i: usize, k: usize, v: i64, src: &str, ev: &Ev, origin: usize, effect: Option<i64>) {
        let before = self.m[i].stacks[k];
        if self.change(i, k, v) {
            let delta = self.m[i].stacks[k] - before;
            if delta != 0 || k == PASSION && v > 0 {
                ev!(self, "stack", self.c.ids[i], "{}|{delta}|{v}|{src}", self.c.codes[k]);
            }
            if v > 0 && (delta != 0 || k == PASSION) {
                let e = Ev::Recv(src, ev, self.c.ids[i], self.c.codes[k]);
                self.received(i, k, Some(origin), &e, effect, v);
            }
        }
    }
    // ---- tab_walk.py ------------------------------------------------------------------------------

    fn walk(&self) -> Option<&'c Walk> {
        match self.tab {
            Some(t) => t.walk.as_ref(),
            None => self.main()?.walk.as_ref(),
        }
    }
    fn main(&self) -> Option<&'c Main> {
        self.c.common.main.as_ref()
    }
    fn late(&self) -> Late {
        self.tab.map_or_else(|| self.main().map_or(Late::Off, |m| m.late), |t| t.late)
    }
    fn heart(&self) -> Option<&'c Heart> {
        match self.tab {
            Some(t) => t.heart.as_ref(),
            None => self.main()?.heart.as_ref().map(|x| &x.0),
        }
    }
    /// Minions on the field at the start, with their places.
    fn start_group(&self) -> &'c [(i64, (f64, f64))] {
        match (self.tab, self.main(), self.pat) {
            (Some(t), ..) => &t.group,
            (_, Some(m), Some(p)) => m.group.get(&p.name).map_or(&[], |v| v),
            _ => &[],
        }
    }
    /// Scenario.cast_safe: the member is in its own skill or chain motion and `part` does nothing to it.
    fn safe(&self, i: usize, part: usize) -> bool {
        self.c.common.safe[part] && self.m[i].immune.gt(self.now)
    }
    fn cast_guard(&mut self, i: usize, until: Dec) {
        self.m[i].immune = self.m[i].immune.max(until);
    }
    /// What the affection points of member i leave of a charge.
    fn bonded(&self, i: usize, value: Dec) -> Dec {
        self.c.common.bond.get(i).map_or(value, |b| value.muli(1000 + b.1).divi(1000))
    }
    fn own_place(&mut self, i: usize) -> (f64, f64) {
        let stand = self.c.caster[i].as_ref().expect("unsupported: member without a place").stand;
        match self.m[i].spot {
            Some(p) => (self.face(0).0 + p.0, p.1),
            None => (self.face(0).0 - stand, self.lane(i)),
        }
    }
    /// hate_first: the first target of an action. which: 0 normal, 1 enhanced, 2 skill.
    fn most_hated(&mut self, i: usize, which: usize) -> Ids {
        let mut ids = self.candidates();
        if self.c.common.aim.hate_first.as_ref().expect("hate_first").member[i][which].1 {
            ids = ids.keep(|n| n == 0 || !self.foe_db[&self.foe(n).enemy].flies);
        }
        self.ranked(ids, Order::Hate, i).cut(1)
    }
    /// fc_place.window: metres to the face of an enemy at which the action begins, near and far, and half its depth.
    fn window(&self, i: usize, which: usize) -> Option<(f64, f64, f64)> {
        let w = self.c.common.aim.hate_first.as_ref().expect("hate_first");
        let rule = w.member[i][which].0.as_ref().filter(|r| r.kind != 0)?;
        Some(self.reach_of(i, rule, w.start))
    }
    fn reach_of(&self, i: usize, rule: &Range, start: f64) -> (f64, f64, f64) {
        let more = 1.0 + self.v(i, ix(4001)) as f64 / 1000.0;
        if rule.kind == 1 {
            return (0.0, start * rule.far * more, rule.depth / 2.0);
        }
        let scale = if i >= self.c.nf { 2.0 } else { 1.0 };
        let (low, high) = (rule.low * scale, rule.high * more * scale);
        let free = (1.0 - start) / 2.0 * (high - low);
        (low + free, high - free, rule.depth / 2.0)
    }
    /// fc_place.within: those whose face is within near and far of `own`, minions also in depth.
    fn within(&mut self, ids: Ids, own: (f64, f64), (near, far, half): (f64, f64, f64)) -> Ids {
        ids.keep(|j| {
            let gap = self.face(j).0 - own.0;
            near - 1e-6 <= gap && gap <= far + 1e-6 && (j == 0 || (self.point(j).1 - own.1).abs() <= half + 0.5 + 1e-6)
        })
    }
    /// fc_place.startable: the enemies on which a normal (0), enhanced (1) or skill action (2) that asks the hate list can begin now.
    /// None: no such action, its place is not known, or nobody is within reach (we let it begin, the game would let the member walk).
    fn startable(&mut self, i: usize, action: usize, targets: &[Id]) -> Option<Rc<[(Id, u32)]>> {
        let c = self.c;
        if !c.common.aim.cut_first || self.pat.is_none() || targets.first().is_none_or(|&j| member(j).is_some()) {
            return None;
        }
        let w = c.caster[i].as_ref()?;
        let rule = if action == 2 { &w.range[0] } else { &w.strike[action] };
        let ids = self.candidates();
        let mut ids = self.reachable(ids, i, action);
        if let Some(rule) = rule.as_ref().filter(|r| r.kind != 0) {
            let own = self.own_place(i);
            ids = self.within(ids, own, self.reach_of(i, rule, 0.8));
        }
        (!ids.is_empty()).then(|| self.stamp(&ids).into())
    }
    /// clip_dispatch.aimed_at: the target of the action; if the action could not have begun on it, the one that the hit check has left.
    fn aimed_at(&self, x: &Cast, ids: &[Id], asks: bool) -> Option<Id> {
        let aim = self.retain(&x.targets).first().copied()?;
        if asks && !self.begun(x).contains(&aim) { ids.first().copied() } else { Some(aim) }
    }
    fn begun(&self, x: &Cast) -> Ids {
        let mut out = Ids::new();
        x.started.iter().flat_map(|a| a.iter()).filter(|a| self.holds(**a)).for_each(|a| out.push(a.0));
        out
    }
    /// fc_place.leader_away: None = the action begins now, else the seconds after which member i asks again.
    fn leader_away(&mut self, i: usize, which: usize, n: Id) -> Option<Dec> {
        let c = self.c;
        let w = c.common.aim.hate_first.as_ref().expect("hate_first");
        let stand = c.caster[i].as_ref()?.stand;
        let (near, far, half) = self.window(i, which)?;
        let own = self.own_place(i);
        let (x, z) = (self.face(n).0, self.point(n).1);
        let gap = x - own.0;
        if !w.walk {
            return (gap > far + 1e-6 && (w.far[i] || self.v(i, ix(603)) > 0)).then(|| Self::thousandths(w.step));
        }
        let now = self.nowf;
        let live = self.live;
        let line = live.iter().map(|&j| self.point(j).0).fold(f64::INFINITY, f64::min);
        let goal = if self.m[i].going_back {
            (line - w.line, own.1)
        } else if near - 1e-6 <= gap && gap <= far + 1e-6 && (n == 0 || (z - own.1).abs() <= half + 0.5 + 1e-6) {
            if std::mem::take(&mut self.m[i].walking) {
                let k = self.m[i].walks;
                self.m[i].walks += 1;
                let u = self.priority(c.ids[i], "'walk'", &Ev::Text(&k.to_string()), 0, "select");
                self.m[i].rest = now + w.pause * (0.8 + 0.4 * u);
            }
            if own.0 > line + w.line + 1e-6 {
                self.m[i].going_back = true; // CheckBattleLineConditional: after this action
            }
            return None;
        } else {
            if now < self.m[i].rest {
                return Some(Self::thousandths(w.step.min(self.m[i].rest - now).max(0.05)));
            }
            let step = if gap > far { gap - far } else if gap < near { gap - near } else { 0.0 };
            let home = self.face(0).0 - stand;
            let gz = if (z - own.1).abs() <= half + 0.5 { own.1 } else { z + if own.1 > z { half } else { -half } };
            ((home - w.left).max((own.0 + step).min(self.pose().0 + w.edge)), gz)
        };
        let length = hypot(goal.0 - own.0, goal.1 - own.1);
        if length < 0.01 {
            self.m[i].going_back = false;
            return None; // at the edge of the area: it takes what is there
        }
        let step = length.min(w.speed * w.step);
        let face = self.face(0).0;
        self.m[i].spot = Some((own.0 + (goal.0 - own.0) * step / length - face, own.1 + (goal.1 - own.1) * step / length));
        self.m[i].walking = true;
        if step == length {
            self.m[i].going_back = false;
        }
        Some(Self::thousandths((step / w.speed).max(0.05)))
    }
    /// D(str(round(x, 3)))
    fn thousandths(x: f64) -> Dec {
        let t = format!("{x:.3}");
        let t = t.trim_end_matches('0');
        Dec::parse(&if t.ends_with('.') { format!("{t}0") } else { t.into() }).expect("walk time")
    }
    /// Place of a front or back member now.
    fn standing_at(&mut self, i: usize) -> (f64, f64) {
        match self.m[i].away {
            Some((p, end)) if self.now.lt(end) => p,
            _ => self.own_place(i),
        }
    }
    /// The rest of cast_place: members of the table leave for their target.
    fn plan_move(&mut self, i: usize, kind: u8, ids: &[Id]) {
        let Some(w) = self.walk() else { return };
        self.m[i].away = None;
        if let (20, Some(d), Some(&j)) = (kind, w.moves[i], ids.first()) {
            if member(j).is_none() {
                let key = self.key(j);
                self.at(self.now.add(d.wait), P_MOVE, E::MoveOff(i, self.m[i].epoch, j, key));
            }
        }
    }
    fn move_off(&mut self, i: usize, epoch: u32, j: Id, key: &str) {
        if self.m[i].epoch != epoch || !self.present(i) || !self.live.contains(&j) || &*self.key(j) != key {
            return;
        }
        let d = self.walk().and_then(|w| w.moves[i]).expect("move");
        let ((x, z), (tx, tz)) = (self.own_place(i), self.point(j));
        let (dx, dz) = (tx - d.near - x, tz + d.side - z);
        let or = |v: f64| if v != 0.0 { v } else { 1e-9 };
        let (mut left, mut run) = (0.0, 0.0);
        if d.speed != 0.0 {
            left = 1f64.min(d.near / 2.0 / or(dx.abs())).min(d.side.abs() / 2.0 / or(dz.abs()));
            run = hypot(dx, dz) * (1.0 - left) / d.speed;
        }
        let span = Dec::parse(&format!("{:.3}", run + d.stay)).expect("move time");
        self.m[i].away = Some(((x + dx * (1.0 - left), z + dz * (1.0 - left)), self.now.add(span)));
    }
    /// What the hits of member i left on add n.
    fn threat(&self, n: Id, i: usize) -> f64 {
        let (v, t) = self.foe(n).heat.get(i).copied().unwrap_or_default();
        (v - self.walk().map_or(0.0, |w| w.fall) * (self.nowf - t)).max(0.0)
    }
    /// Before every hit of a front or back member on an add.
    fn anger(&mut self, x: &Cast, j: Id) {
        let Some(w) = self.walk() else { return };
        if j <= 0 || x.actor >= self.c.field {
            return;
        }
        let gain = w.gain[match x.mode {
            0 => usize::from(x.special),
            20 => 2,
            30 => 3,
            _ => panic!("unsupported: threat of mode {}", x.mode),
        }];
        let row = (self.threat(j, x.actor) + gain, self.nowf);
        let field = self.c.field;
        let heat = &mut self.foe_mut(j).heat;
        heat.resize(field, (0.0, 0.0));
        heat[x.actor] = row;
    }
    fn hate(&mut self, n: Id, i: usize, x: f64, z: f64) -> f64 {
        let (a, b) = self.standing_at(i);
        let taunt = if self.c.common.foes.taunt && hypot(x - a, z - b) <= 10.0 { self.v(i, ix(602)) as f64 } else { 0.0 };
        let mut near = 5.0 * (x - a).abs() + 7.5 * (z - b).abs();
        if let Some(members) = self.c.common.aim.fly_hate.as_ref().filter(|_| self.foe_db[&self.foe(n).enemy].flies) {
            let high = if members[i] { (15.0 * (x - a).abs() + 10.0 * (z - b).abs()).trunc() } else { 0.0 };
            near = -near.trunc() - high;
        }
        self.threat(n, i).floor() - near + taunt
    }
    /// The member that add n goes for.
    fn aimed(&mut self, n: Id) -> Option<usize> {
        let (x, z) = self.point(n);
        let mut best: Option<(f64, usize)> = None;
        for i in 0..self.c.field {
            if self.present(i) && self.can_strike(n, i) {
                let hate = self.hate(n, i, x, z);
                if best.is_none_or(|b| hate > b.0 + 1e-9) {
                    best = Some((hate, i));
                }
            }
        }
        best.map(|b| b.1)
    }
    fn aim(&mut self) {
        let w = self.walk().expect("walk");
        for (n, _) in self.adds.clone() {
            self.aim_one(n, self.foe(n).uid);
        }
        self.at(self.now.add(w.every), P_MOVE, E::Aim);
    }
    fn aim_one(&mut self, n: Id, uid: u32) {
        let w = self.walk().expect("walk");
        if self.foes.get(n as usize).is_none_or(|e| e.as_ref().is_none_or(|e| e.uid != uid)) {
            return;
        }
        {
            let enemy = self.foe(n).enemy;
            let (x, z) = self.point(n);
            let into = self.outside(n, None);
            let rise = self.rising(n);
            if rise != 0.0 {
                self.foe_mut(n).aim = Some([x, z, self.nowf, x, z, self.foe_db[&enemy].speed]);
                if rise < w.every.f64() {
                    self.at(self.now.add(Self::thousandths(rise + 0.0006)), P_MOVE, E::AimOne(n, uid));
                }
                return;
            }
            if into != 0.0 {
                self.foe_mut(n).stroll = None; // the edge has moved past the place where it stood
                let speed = self.c.common.aim.far.expect("far_adds").into;
                self.foe_mut(n).aim = Some([x, z, self.nowf, self.edge(), z, speed]);
                if into < w.every.f64() {
                    // Inside before the next look.
                    self.at(self.now.add(Self::thousandths(into + 0.0006)), P_MOVE, E::AimOne(n, uid));
                }
                return;
            }
            if self.resting(n) != 0.0 {
                return; // land_flight moves it
            }
            let who = if enemy == self.soul || self.stays(n) { None } else { self.aimed(n) };
            let mut goal = (x, z);
            if let Some(i) = who {
                let (a, b) = self.standing_at(i);
                let [typ, reach, depth, low, high] = self.foe(n).body.attack;
                let shot = self.far_shot(n);
                let stop = match shot {
                    Some((_, high, free)) => high - free,
                    None if typ == 1.0 => (if reach != 0.0 { reach } else { high }) * 0.8,
                    None => low.max(high * 0.8),
                };
                let (d, half) = (x - a, depth / 2.0);
                if d.abs() > w.edge + stop {
                    goal.0 = a + if d > 0.0 { w.edge + stop } else { -w.edge - stop };
                }
                if let (Some(shot), true) = (shot, d >= 0.0) {
                    goal.0 = self.shot_goal(shot, x, a + w.edge);
                }
                if (z - b).abs() > half {
                    goal.1 = b + if z > b { half } else { -half };
                }
            }
            let now = self.nowf;
            self.foe_mut(n).aim = Some([x, z, now, goal.0, goal.1, self.foe_db[&enemy].speed]);
        }
    }
    /// Members inside the attack range of add n, the most hated one first.
    fn in_reach(&mut self, n: Id) -> Vec<usize> {
        let edge = self.walk().expect("walk").edge;
        let (x, z) = self.point(n);
        let [typ, reach, depth, _, high] = self.foe(n).body.attack;
        let (near, far) = match self.far_shot(n) {
            Some((low, high, _)) => (low - 1e-6, high),
            None => (f64::NEG_INFINITY, if typ == 1.0 && reach != 0.0 { reach } else { high }),
        };
        let mut rows = vec![];
        for i in 0..self.c.field {
            if self.present(i) && self.can_strike(n, i) {
                let (a, b) = self.standing_at(i);
                let gap = (x - a).abs() - edge;
                if gap <= far + 1e-6 && (z - b).abs() <= depth / 2.0 + 0.5 && gap >= near {
                    rows.push((-self.hate(n, i, x, z), i));
                }
            }
        }
        rows.sort_by(|a, b| fcmp(&a.0, &b.0));
        rows.into_iter().map(|r| r.1).collect()
    }
    fn begin_actions(&mut self) {
        if self.pat.is_some() && self.c.common.aim.far.is_some() {
            self.at(self.now, P_EDGE, E::Edge);
        }
        self.begin_timers();
        if self.walk().is_some() {
            self.at(self.now, P_MOVE, E::Aim);
        }
    }
    fn begin_timers(&mut self) {
        let c = self.c;
        // The interval timers start with the unit, so they run from scene entry.
        let origin = self.timer_origin;
        let left = |t: Dec| Dec::ZERO.max(t.add(origin));
        for i in 0..c.n {
            self.cursor_choose(i);
            let p = &c.prof[i].plan;
            if let Some(t) = p.interval {
                if !t.is_zero() {
                    self.schedule_field(i, left(t));
                }
            }
            if let (true, Some(t), true, true) = (i >= c.field, p.special_interval, p.has_special, c.assist_skills) {
                if !t.is_zero() {
                    self.at(left(t), P_AUTO, E::Normal(i, true));
                }
            }
        }
        if let Some(tab) = self.tab {
            if let Some(x) = &tab.statue {
                self.at(x.every, P_CLIP, E::Statue(0));
            }
            if let Some(x) = &tab.trap {
                self.at(x.ready, P_CLIP, E::Trap(0));
            }
        }
    }
    /// Next time a healing-weapon member may start an action, None while it follows the front row.
    fn follow_gate(&self, i: usize) -> Option<Dec> {
        if (0..self.c.field).any(|j| self.present(j) && self.m[j].hp.lt(D1000)) {
            let every = self.m[i].every.expect("healing weapon");
            let since = self.now.sub(self.m[i].from);
            return Some(if since.c > 0 { self.m[i].from.add(every.muli(since.div(every).ceil())) } else { self.now.add(every) });
        }
        let lead = (0..self.c.nf).any(|j| j != i && self.present(j) && self.m[j].action_until.le(self.now));
        (!lead).then_some(self.now)
    }
    fn wake_followers(&mut self) {
        let mut w: Vec<usize> = (0..self.c.field).filter(|&i| self.m[i].follower).collect();
        w.sort_by_key(|&i| self.c.ids[i]);
        for i in w {
            self.check_ready(i);
        }
    }
    fn schedule_field(&mut self, i: usize, t: Dec) {
        self.m[i].normal_due = Some(t);
        self.at(t, P_NORMAL, E::Field(i, t));
    }
    fn cast_targets(&mut self, i: usize) -> Ids {
        let c = self.c;
        if c.prof[i].plan.healer {
            let mut best: Option<usize> = None;
            for j in 0..c.field {
                if self.present(j) && self.m[j].hp.lt(D1000) && best.is_none_or(|b| self.m[j].hp.lt(self.m[b].hp)) {
                    best = Some(j);
                }
            }
            return best.map_or(Ids::new(), |j| Ids::one(mid(j)));
        }
        if i >= c.field {
            return Ids::new();
        }
        if self.pat.is_some() {
            let ids = self.candidates();
            let ids = self.reachable(ids, i, usize::from(self.cursor_special(i)));
            return self.ranked(ids, Order::Hate, i).cut(1);
        }
        self.live.cut(1)
    }
    fn start_normal(&mut self, i: usize, assist: bool) {
        let c = self.c;
        let a = &c.prof[i].plan;
        if self.now.lt(self.m[i].busy) {
            self.at(self.m[i].busy, if assist { P_AUTO } else { P_NORMAL }, E::Normal(i, assist));
            return;
        }
        if !assist && !c.ore && a.context.ends_with("/anim18") {
            return; // SupporterStateBase.IsActionNormalAvailable
        }
        let attempt = self.m[i].attempt[assist as usize];
        self.m[i].attempt[assist as usize] += 1;
        let path = if assist { "assist_special" } else { "normal" };
        let mut targets = self.cast_targets(i);
        if c.common.aim.hate_first.is_some() && self.pat.is_some() && targets.first().is_some_and(|&j| member(j).is_none()) && self.present(i) {
            let which = usize::from(self.cursor_special(i));
            targets = self.most_hated(i, which);
            if let Some(t) = targets.first().copied().and_then(|n| self.leader_away(i, which, n)) {
                return self.at(self.now.add(t), P_NORMAL, E::Normal(i, assist));
            }
        }
        if !assist {
            self.m[i].waiter = false;
            if !targets.is_empty() && self.m[i].every.is_some() && self.present(i) {
                let t = self.follow_gate(i).expect("somebody is hurt");
                if t.gt(self.now) {
                    self.schedule_field(i, t);
                    return;
                }
            }
        }
        let support = i >= c.field;
        let here = self.present(i);
        if !here || targets.is_empty() && !support {
            let t = self.now.add(a.wait);
            if !assist && here && a.healer {
                self.m[i].waiter = true;
                self.schedule_field(i, t);
            } else {
                self.at(t, P_NORMAL, E::Normal(i, assist));
            }
            return;
        }
        let choice = if !support || assist { self.cursor_take(i) } else { Some(false) };
        let special = choice == Some(true);
        if choice.is_none() || !(if special { a.has_special } else { a.has_context }) || assist && !special {
            let t = if assist { a.special_interval } else { a.interval }.expect("action interval");
            self.at(self.now.add(t), P_NORMAL, E::Normal(i, assist));
            return;
        }
        self.m[i].latest = if special { 11 } else { 10 };
        let execution = self.m[i].emit[assist as usize];
        self.m[i].emit[assist as usize] += 1;
        let context = if special { &a.special } else { &a.context };
        ev!(self, path, c.ids[i], "{attempt}|{execution}|{context}|{}", special as u8);
        if !assist {
            self.acted(i, false);
        }
        if c.prof[i].gauge.is_some() {
            self.charge(i, Dec::int(1), context);
        }
        let st = self.stats(i);
        let critical = !support && c.procs && self.crit(i, "'normal'", attempt, st.crit + c.gear[i].1);
        let token = Ev::Path(c.ids[i], path, attempt);
        let value = Num::I(if special { 2 } else { 1 });
        self.notify(Topic::NormalAttackCount, Who::M(i), &token, Note { value, ..Note::default() });
        if critical {
            self.notify(Topic::Critical, Who::M(i), &token, Note::default());
            self.cursor_notify(i, 2);
        }
        let started = self.startable(i, usize::from(special), &targets);
        let cast = Rc::new(Cast {
            started,
            attempt,
            special,
            critical,
            targets: RefCell::new(self.stamp(&targets)),
            epoch: self.m[i].epoch,
            ..Cast::plain(i)
        });
        for op in if special { &c.prof[i].special } else { &c.prof[i].normal } {
            self.at(self.now.add(op.off), P_CLIP, E::Clip(cast.clone(), op));
        }
        let end = self.now.add(if special { a.special_duration } else { a.duration });
        if !assist {
            self.m[i].doing = Some((u8::from(special), end)); // the actions of an assist never become the current one
        }
        self.m[i].busy = end.add(a.wait);
        self.at(end, P_FINISH, E::NormalEnd(cast, assist));
    }
    /// db_contract.normal_delays
    fn wait_factor(&self, i: usize) -> Dec {
        Dec::int((1000 + self.v(i, ix(131)) - self.v(i, ix(130))).max(0)).divi(1000)
    }
    fn finish_normal(&mut self, x: &Rc<Cast>, assist: bool) {
        self.finish_critical(x);
        let i = x.actor;
        if self.m[i].epoch != x.epoch {
            self.at(self.now, P_NORMAL, E::Normal(i, assist));
            return;
        }
        let a = &self.c.prof[i].plan;
        let extra = !assist && self.cursor_combo(i, x.attempt);
        if extra {
            let e = Ev::Named("combo", self.c.ids[i], x.attempt);
            self.notify(Topic::AttackContinuous, Who::M(i), &e, Note::default());
        }
        self.cursor_finish(i, true);
        self.m[i].from = self.now;
        let raw = if assist { a.special_interval } else { a.interval }.expect("action interval");
        let factor = self.wait_factor(i);
        let wait = a.wait.mul(factor);
        let delay = if extra { a.wait } else { raw.max(a.wait) }.mul(factor);
        let old = self.m[i].busy;
        let busy = self.now.add(wait).max(self.m[i].tail).max(self.m[i].action_until);
        self.m[i].busy = busy;
        if busy.lt(old) && self.auto && self.c.prof[i].gauge.is_some() {
            self.check_ready(i);
        }
        let t = self.now.add(delay);
        if assist {
            self.at(t, P_AUTO, E::Normal(i, true));
        } else {
            self.schedule_field(i, t);
        }
    }
    fn charge(&mut self, j: usize, base: Dec, src: &str) {
        if self.c.prof[j].gauge.is_none() {
            return;
        }
        let eff = self.stats(j).eff;
        let value = self.bonded(j, base.muli((1000 + eff).max(0)).divi(1000));
        self.m[j].gauge = self.m[j].gauge.add(value);
        ev!(self, "charge", self.c.ids[j], "{src}|{base}|{value}");
        if self.auto {
            self.check_ready(j);
        }
    }

    // ---- targets -------------------------------------------------------------------------------

    fn logical(&self, j: Id) -> String {
        match member(j) {
            Some(i) => self.c.ids[i].to_string(),
            None => self.foe(j).key.to_string(),
        }
    }
    fn stamp(&self, ids: &[Id]) -> Vec<(Id, u32)> {
        ids.iter().map(|&j| (j, member(j).map_or_else(|| self.foe(j).uid, |i| self.m[i].epoch))).collect()
    }
    fn holds(&self, (j, id): (Id, u32)) -> bool {
        match member(j) {
            Some(i) => self.present(i) && self.m[i].epoch == id,
            None => self.live.contains(&j) && self.foe(j).uid == id,
        }
    }
    fn retain(&self, a: &RefCell<Vec<(Id, u32)>>) -> Ids {
        let mut out = Ids::new();
        a.borrow().iter().filter(|x| self.holds(**x)).for_each(|x| out.push(x.0));
        out
    }
    fn choose_targets(&mut self, x: &Cast, op: &Op, ev: &Ev) -> Ids {
        let normal = x.mode == 0 && x.point.is_none() && x.actor < self.c.field && matches!(op.what, Do::Check(_));
        if normal && self.walk().is_some() {
            // The box of a normal attack lies at the own place. Nobody in it: the member has walked up, as without tab_walk.
            let own = x.stand.unwrap_or_else(|| self.standing_at(x.actor));
            let ids = self.choose_at(x, op, ev, Some(own));
            if !ids.is_empty() {
                return ids;
            }
            return self.choose_at(x, op, ev, None);
        }
        self.choose_at(x, op, ev, x.place.get())
    }
    /// clip_dispatch.allies_inside: those whose body meets the box. Centre: the ally or enemy it lands on or aims at, else the caster.
    /// A caster without a place (an assist) reaches everybody.
    fn allies_inside(&mut self, x: &Cast, own: &Option<HitBox>, ids: Ids, place: Option<(f64, f64)>) -> Ids {
        let Some((h, anchor)) = own else { return ids };
        if h[0] == 2.0 {
            return ids;
        }
        let origin = if *anchor || x.point.is_some() {
            let first = x.targets.borrow().first().map(|t| t.0);
            match first.and_then(member) {
                Some(i) => self.spot(i),
                None => x.point,
            }
        } else {
            match place {
                Some(p) => Some(self.box_origin(x, p)),
                None => self.spot(x.actor),
            }
        };
        let Some(origin) = origin else { return ids };
        ids.keep(|j| self.spot(member(j).unwrap()).is_none_or(|p| intersects(h, origin, p, (1.0, 1.0))))
    }
    /// standing_at, None for an assist.
    fn spot(&mut self, i: usize) -> Option<(f64, f64)> {
        self.c.caster[i].is_some().then(|| self.standing_at(i))
    }
    fn choose_at(&mut self, x: &Cast, op: &Op, ev: &Ev, place: Option<(f64, f64)>) -> Ids {
        let c = self.c;
        let t = &op.tgt;
        let mut ids = match t.mode {
            1 => return self.retain(&x.hits),
            3 => return self.retain(&x.targets),
            4 => return Ids::new(),
            2 if t.side == 3 || op.airy => self.retain(&x.hits),
            2 => self.struck_by(self.retain(&x.hits), x.actor),
            _ if t.side == 3 => return Ids::one(mid(x.actor)),
            _ if t.side == 1 && &*op.kind == "cast" => {
                // A search of its own looks through the list of the whole battle: no 10 m, new minions as at a hit.
                let ids = if c.common.aim.search_all && self.pat.is_some() { self.hittable(self.live) } else { self.candidates() };
                self.searched(ids, x.actor, action_of(x.mode))
            }
            _ if t.side == 1 => {
                let ids = self.in_reach_of_hits();
                let ids = self.struck_by(ids, x.actor);
                if let Some(only) = &x.only {
                    // In this frame of its flight the box meets these.
                    let mut met = Ids::new();
                    only.iter().filter(|e| self.holds(**e) && ids.contains(&e.0)).for_each(|e| met.push(e.0));
                    return met;
                }
                ids
            }
            _ => {
                let mut a = Ids::new();
                (0..c.n).for_each(|i| a.push(mid(i)));
                if &*op.kind == "cast" {
                    self.searched(a, x.actor, action_of(x.mode))
                } else if op.airy {
                    a
                } else {
                    self.struck_by(a, x.actor)
                }
            }
        };
        if ids.is_empty() {
            return ids;
        }
        // cut_first: search, order and count first, and only who is left is tested with the box.
        let cut = c.common.aim.cut_first && self.pat.is_some() && matches!(op.what, Do::Check(_));
        let ours = ids[0] < 0;
        // A check that takes the most hated of all, in an action that began on the most hated one.
        let asks = cut && x.started.is_some() && t.mode == 0 && t.side == 1 && t.count != 0 && t.order == Order::Hate;
        if ours {
            let dead = matches!(op.what, Do::Revive(_));
            ids = ids.keep(|j| {
                let i = member(j).unwrap();
                let p = &c.prof[i];
                (if dead { self.m[i].hp.is_zero() } else { self.present(i) })
                    && (i != x.actor || t.self_ok)
                    && (t.assist || i < c.field)
                    && (t.row == 0 || t.row == p.row || t.row == if p.row != 3 { 4 } else { 3 })
                    && t.element & (1 << p.element) != 0
                    && t.weapon & (1 << (p.weapon / 10 - 100)) != 0
            });
            if let (Do::Check(own), 2, true, true, false) = (&op.what, t.side, c.common.aim.ally_box, self.pat.is_some(), cut) {
                ids = self.allies_inside(x, own, ids, place);
            }
            match t.order {
                Order::Attack => ids = ids.by(|j| -self.attack_stat(member(j).unwrap()), |a, b| a.cmp(b)),
                Order::LowRatio => ids = ids.by(|j| self.m[member(j).unwrap()].hp, |a, b| a.cmp(*b)),
                Order::LowHp => {
                    ids = ids.by(
                        |j| {
                            let i = member(j).unwrap();
                            let hp = self.stats(i).hp;
                            self.m[i].hp.muli(hp)
                        },
                        |a, b| a.cmp(*b),
                    )
                }
                Order::LowCharge => {
                    let g = |j: Id| c.prof[member(j).unwrap()].gauge;
                    ids = ids.keep(|j| g(j).is_some());
                    ids = ids.by(|j| self.m[member(j).unwrap()].gauge.divi(g(j).unwrap()), |a, b| a.cmp(*b));
                }
                _ => {}
            }
        } else {
            if t.option == 2 {
                ids = ids.keep(|j| !t.filter.iter().any(|k| self.foe(j).total(*k, self.now) != 0));
            }
            if asks {
                // ReadyActionCheckBase.CheckHetaCharacter: a swing begins only when the most hated one is within reach. Here it begins
                // anyway, so who was out of reach then does not take the place of the others. A shot keeps what it flies at.
                let mut able = self.begun(x);
                if x.point.is_some() {
                    self.retain(&x.targets).first().into_iter().for_each(|&j| able.push(j));
                }
                let near = ids.keep(|j| able.contains(&j));
                if !near.is_empty() {
                    ids = near;
                }
            }
            if let Do::Check(own) = &op.what {
                if self.pat.is_none() {
                    if let (false, Some((h, anchor)), false) = (c.boss1, own, ids.is_empty()) {
                        if h[0] != 2.0 {
                            let p = self.point(ids[0]);
                            let origin = x.point.unwrap_or(if *anchor { p } else { (p.0 - h[1].max(0.5), 0.0) });
                            ids = ids.keep(|j| intersects(h, origin, self.point(j), (1.0, 1.0)));
                        }
                    }
                } else if !cut {
                    ids = self.enemies_inside(x, own, ids, place, false, false);
                }
            }
            if self.pat.is_some() && t.order != Order::Random {
                // Near and Far: the x of the field, also in a projectile (MostBackSideComparer has no origin).
                ids = self.ranked(ids, t.order, x.actor);
            }
        }
        if t.order == Order::Random {
            ids = ids.by(
                |j| {
                    let target = self.logical(j);
                    self.priority(c.ids[x.actor], &op.tag.key_r, ev, target.as_str(), "select")
                },
                fcmp,
            );
        }
        if t.count != 0 {
            ids = ids.cut(t.count);
        }
        if let (true, Do::Check(own), false) = (cut, &op.what, ids.is_empty()) {
            if !ours {
                ids = self.enemies_inside(x, own, ids, place, true, asks);
            } else if t.side == 2 && c.common.aim.ally_box {
                ids = self.allies_inside(x, own, ids, place);
            }
        }
        if t.side == 1 && c.common.aim.search_all && self.pat.is_some() && &*op.kind == "cast" {
            ids = self.may_start(x.actor, x.mode, ids, t.order);
        }
        ids
    }
    /// ReadyActionCheckBase.CheckTargetSkillParameter: new minions are dropped, and for a skill who is out of its reach.
    fn may_start(&mut self, i: usize, kind: u8, ids: Ids, order: Order) -> Ids {
        let c = self.c;
        let ids = self.grown(ids);
        let Some(rule) = c.caster[i].as_ref().and_then(|w| w.range[0].as_ref()).filter(|r| kind == 20 && order != Order::Hate && r.kind != 0) else { return ids };
        let window = self.reach_of(i, rule, 0.8);
        let own = self.own_place(i);
        self.within(ids, own, window)
    }
    /// clip_dispatch.enemies_inside: those of ids whose body meets the box of the clip. cut: ids are the ones that the search has left.
    fn enemies_inside(&mut self, x: &Cast, own: &Option<HitBox>, mut ids: Ids, place: Option<(f64, f64)>, cut: bool, asks: bool) -> Ids {
        let c = self.c;
        let k = match x.mode {
            20 => 2,
            30 => 3,
            _ => usize::from(x.special),
        };
        let (rule, reach) = &c.prof[x.actor].rules[k];
        let (mut hit, mut first, mut centre) = (rule, rule, x.point);
        if let (true, Some((_, anchor))) = (c.common.aim.clip_box, own) {
            hit = own;
            if first.is_none() {
                first = own;
            }
            if *anchor && centre.is_none() {
                // HitCheck.collisionTarget 1: at the target of the skill
                if let Some(j) = self.aimed_at(x, &ids, asks) {
                    if member(j).is_none() {
                        centre = Some(self.point(j));
                    }
                }
            }
        }
        if let (Some((h, _)), Some((f, _)), false) = (hit, first, ids.is_empty()) {
            let origin = match (centre, place) {
                (Some(p), _) => p,
                (None, Some(p)) => self.box_origin(x, p),
                (None, None) => {
                    let mut face = f64::INFINITY;
                    // Not known where it stands: so that it reaches the enemy that the action is aimed at.
                    let aimed = if cut { self.aimed_at(x, &ids, asks).filter(|&j| member(j).is_none()).or(Some(ids[0])) } else { None };
                    for &j in aimed.as_ref().map_or(&*ids, std::slice::from_ref) {
                        face = face.min(self.face(j).0);
                    }
                    let back = x.actor >= c.nf && x.actor < c.field;
                    let gap = 0.8 * (reach * if back { 2.0 } else { 1.0 }).min((f[1] + f[2] * 0.5).max(0.5));
                    (face - gap, self.lane(x.actor))
                }
            };
            ids = ids.keep(|j| intersects(h, origin, self.point(j), self.size(j)));
        }
        ids
    }

    // ---- clips ---------------------------------------------------------------------------------

    fn dispatch_clip(&mut self, x: &Rc<Cast>, op: &'c Op) {
        let c = self.c;
        let i = x.actor;
        if x.parent.len() == 2 && (!self.present(i) || self.m[i].epoch != x.epoch) {
            return;
        }
        for cond in &op.cond {
            let ok = match *cond {
                Cond::Crit => x.critical,
                Cond::Stack(k, n, want) => (self.stk(i, k) >= n) == want,
                Cond::Lane(l, want) => (x.lane == l) == want,
                Cond::Spend(k, n, want) => {
                    x.spent.iter().find(|s| s.0 == k && s.1 == n).expect("spend gate").2 == want
                }
                Cond::Held(k, n, want) => {
                    let held = if k < NSTACK {
                        x.snapshot[k]
                    } else if k == ix(170) {
                        x.snapshot[NSTACK]
                    } else {
                        0
                    };
                    (held >= n) == want
                }
            };
            if !ok {
                return;
            }
        }
        let ev = Ev::Clip(x, &op.tag.owner_r);
        let id = c.ids[i];
        match &op.what {
            Do::Mining => {
                self.notify(Topic::OreMining, Who::M(i), &ev, Note::default());
                ev!(self, "mining", id, "{}", op.tag.owner);
                return;
            }
            Do::Summon(s) => return self.summon_clip(x, op, s),
            Do::Share { base, mult, code } => return self.distribution(x, op, &ev, *base, *mult, *code),
            _ => {}
        }
        let ids = self.choose_targets(x, op, &ev);
        let mut split = None;
        match &op.what {
            Do::Check(_) => {
                *x.hits.borrow_mut() = self.stamp(&ids);
                return;
            }
            Do::Fire { missing, .. } => {
                if ids.is_empty() && missing.is_some() {
                    self.fire_clip(x, op, None);
                }
                for &j in ids.iter() {
                    self.fire_clip(x, op, Some(j));
                }
                return;
            }
            Do::Mana(v) => {
                if x.mode != 0 && !ids.is_empty() {
                    let v = self.gear_mana(i, *v);
                    self.mana_orb(v, id, &op.tag.owner);
                }
                return;
            }
            Do::Damage { raw, raw_d, split: true, .. } if !ids.is_empty() => {
                // skill_plan.split_rate
                let rate = if ids.len() == 1 { *raw } else { raw_d.divi(ids.len() as i64).ceil2().f64() };
                ev!(self, "split", id, "{}|{}|{}", op.tag.owner, ids.len(), F(rate));
                split = Some(rate);
            }
            _ => {}
        }
        for &j in ids.iter() {
            let hit = matches!(op.what, Do::Damage { .. } | Do::Linked { .. });
            let ally = member(j);
            if hit && ally.is_some()
                || matches!(op.what, Do::Heal(_) | Do::Barrier { .. } | Do::Gauge(_)) && ally.is_none()
                || matches!(op.what, Do::Status { .. } | Do::Dot { .. }) && ally.is_some()
            {
                continue;
            }
            if ally.is_none() {
                let flags = self.foe(j).flags;
                let closed = match op.what {
                    _ if hit => flags & 1 != 0,
                    Do::Status { .. } => flags & 4 != 0,
                    _ => flags & 29 == 29, // every bit: a charging boss (28) lets debuffs in
                };
                if closed {
                    continue;
                }
            }
            if op.tgt.q < 100 {
                let target = self.logical(j);
                if !self.chance(id, &*op.tag.owner_r, &op.tag.key_r, &ev, "target", target.as_str(), op.tgt.q) {
                    continue;
                }
            }
            match &op.what {
                Do::Damage { .. } | Do::Linked { .. } => self.deal_clip(x, op, &ev, j, split),
                Do::Buff(b) => {
                    if !op.tag.once || x.mode != 0 {
                        self.apply_buff(i, &op.tag, b, &ev, j, None);
                    }
                }
                Do::Heal(h) => self.recover_clip(i, x.critical, &op.tag, h, &ev, ally.unwrap(), false),
                Do::Status { k, base, dur } => {
                    let r = self.status(j, *k, *base, *dur, i, &op.tag.key_r, &ev);
                    ev!(self, "status", id, "{}|{}|{r}", self.logical(j), op.tag.owner);
                    if *k == 1 && r == "applied" {
                        self.scorch(j, i, &op.tag.owner_r, &ev);
                    }
                }
                Do::Gauge(v) if c.prof[ally.unwrap()].gauge.is_some() => {
                    let g = c.prof[ally.unwrap()].gauge.unwrap();
                    self.charge(ally.unwrap(), Dec::int(fdiv(g * v, 1000)), &op.tag.owner);
                }
                _ if x.mode != 0 => self.receive_extra(x, op, &ev, j),
                _ => {}
            }
        }
    }
    fn positions(i: usize) -> (f64, f64) {
        (i as f64 * 0.5, (i % 3) as f64 - 1.0)
    }
    fn fire_clip(&mut self, x: &Rc<Cast>, op: &'c Op, j: Option<Id>) {
        let c = self.c;
        let i = x.actor;
        let Do::Fire { delay, time, amount, missing, count, spacing, fly } = &op.what else { unreachable!() };
        let step = if i >= c.nf && i < c.field { 3.0 } else { 1.0 };
        let (point, start) = match j {
            None => {
                let start = if self.pat.is_some() { (self.face(0).0 - step, self.lane(i)) } else { (0.0, 0.0) };
                let m = missing.as_ref().unwrap();
                ((start.0 + m.0, start.1 + m.1), start)
            }
            Some(j) => match member(j) {
                Some(k) => (Self::positions(k), Self::positions(i)),
                None if self.pat.is_some() => (self.point(j), (self.face(j).0 - step, self.lane(i))),
                None => (self.point(j), (0.0, 0.0)),
            },
        };
        let late = if x.mode != 0 && c.common.aim.late_branch { op.late.as_ref().map(|l| self.decide_late(x, l)) } else { None };
        let (snapshot, spent) = late.unwrap_or_else(|| (x.snapshot, x.spent.clone()));
        let stamp = j.map_or(vec![], |j| self.stamp(&[j]));
        let dest = j.map_or_else(|| missing.as_ref().unwrap().2.to_string(), |j| self.logical(j));
        let mut end_x = point.0;
        for shot in 0..*count {
            end_x += (shot as f64 - (count - 1) as f64 / 2.0) * spacing;
            let mut travel =
                if *time { *amount } else { Dec::of_f64(hypot(end_x - start.0, point.1 - start.1)).div(*amount) };
            let impact = (end_x, point.1);
            let mut swept: Option<(&Vec<usize>, Meets)> = None;
            match fly {
                Fly::Still if c.common.aim.flight => travel = Dec::ZERO,
                Fly::Sweep { once, kids } if c.common.aim.flight && self.pat.is_some() => {
                    let check = kids.iter().map(|&k| &op.kids[k]).find(|o| matches!(o.what, Do::Check(_))).expect("check of a flying box");
                    let ahead = missing.as_ref().map(|m| (m.0, m.1));
                    swept = self.sweep(x, check, *once, j.map(|_| impact), ahead, amount.f64()).map(|m| (kids, m));
                }
                _ => {}
            }
            let token = if *count == 1 { dest.clone() } else { format!("({dest}, {shot})") };
            let parent = x.below(&op.tag.owner_r, &token);
            let flight = Rc::new(Cast {
                targets: RefCell::new(stamp.clone()),
                hits: RefCell::new(stamp.clone()),
                parent,
                point: Some(impact),
                done: x.done.clone(),
                snapshot,
                spent: spent.clone(),
                roster: x.roster.clone(),
                started: x.started.clone(),
                place: x.place.clone(),
                only: x.only.clone(),
                ..**x
            });
            ev!(self, "fire", c.ids[i], "{}|{dest}|{}|{shot}", op.tag.owner, self.now.add(*delay).add(travel));
            for (k, place, ids) in swept.iter().flat_map(|s| &s.1) {
                let part = Rc::new(Cast {
                    targets: RefCell::new(stamp.clone()),
                    hits: RefCell::new(stamp.clone()),
                    parent: x.below(&op.tag.owner_r, &format!("({token}, {k})")),
                    point: Some(*place),
                    only: Some(self.stamp(ids).into()),
                    done: x.done.clone(),
                    spent: spent.clone(),
                    roster: x.roster.clone(),
                    started: x.started.clone(),
                    place: x.place.clone(),
                    ..*flight
                });
                for &kid in swept.as_ref().unwrap().0 {
                    x.done.pending.set(x.done.pending.get() + 1);
                    self.queue_clip(delay.add(Dec::int(*k).divi(60)), E::Land(part.clone(), &op.kids[kid]));
                }
            }
            for (n, child) in op.kids.iter().enumerate() {
                if swept.as_ref().is_some_and(|s| s.0.contains(&n)) {
                    continue;
                }
                x.done.pending.set(x.done.pending.get() + 1);
                self.queue_clip(delay.add(travel).add(child.off), E::Land(flight.clone(), child));
            }
        }
    }
    /// clip_dispatch.sweep: whom the box meets first in which frame on the way from the member to dest (None: `ahead` of the member).
    /// Enemies stand still meanwhile. None = no place of the member, it lands as a whole.
    fn sweep(&mut self, x: &Cast, check: &Op, once: bool, dest: Option<(f64, f64)>, ahead: Option<(f64, f64)>, speed: f64) -> Option<Meets> {
        let i = x.actor;
        let start = x.place.get().or_else(|| self.c.caster[i].is_some().then(|| self.own_place(i)))?;
        let Do::Check(Some((h, _))) = &check.what else { unreachable!() };
        let dest = dest.unwrap_or_else(|| {
            let m = ahead.unwrap();
            (start.0 + m.0, start.1 + m.1)
        });
        let ids = self.in_reach_of_hits();
        let ids = if check.airy { ids } else { self.struck_by(ids, i) };
        let length = hypot(dest.0 - start.0, dest.1 - start.1);
        let (mut seen, mut meets) = (vec![], vec![]);
        for k in (check.off.f64() * 60.0 - 1e-6).ceil() as i64..=(length / speed * 60.0 - 1e-6).ceil() as i64 {
            let part = if length != 0.0 { (k as f64 * speed / 60.0 / length).min(1.0) } else { 1.0 };
            let place = (start.0 + (dest.0 - start.0) * part, start.1 + (dest.1 - start.1) * part);
            let mut new = vec![];
            for &n in ids.iter() {
                if !seen.contains(&n) && intersects(h, place, self.point(n), self.size(n)) {
                    new.push(n);
                }
            }
            if !new.is_empty() {
                seen.extend(&new);
                meets.push((k, place, new));
                if once {
                    break;
                }
            }
        }
        Some(meets)
    }
    /// late_branch: the stacks count, and are paid, when the projectile is made (SkillEffectFire.Execute, before its delay).
    fn decide_late(&mut self, x: &Cast, costs: &[(usize, i64)]) -> ([i64; NSTACK + 1], Vec<(usize, i64, bool)>) {
        let (c, i) = (self.c, x.actor);
        let snapshot = self.held(i);
        let mut spent = x.spent.clone();
        for &(k, n) in costs {
            let ok = self.consume(i, k, n, &x.roster, &Ev::Skill(c.ids[i], x.mode, x.lane, x.attempt, Some((c.codes[k], n))));
            match spent.iter_mut().find(|s| s.0 == k && s.1 == n) {
                Some(s) => s.2 = ok,
                None => spent.push((k, n, ok)),
            }
        }
        (snapshot, spent)
    }
    /// The stacks of member i and code 170, as the branches of a skill read them.
    fn held(&self, i: usize) -> [i64; NSTACK + 1] {
        let mut out = [0; NSTACK + 1];
        out[..NSTACK].copy_from_slice(&self.m[i].stacks);
        out[NSTACK] = self.v(i, ix(170));
        out
    }
    fn receive_projectile(&mut self, x: &Rc<Cast>, op: &'c Op) {
        let mode = (!matches!(op.what, Do::Mining)).then_some(op.tgt.mode);
        if x.point.is_some() && mode == Some(0)
            || x.targets.borrow().is_empty()
            || !self.retain(&x.targets).is_empty()
            || x.point.is_some() && mode == Some(1) && !self.retain(&x.hits).is_empty()
        {
            self.dispatch_clip(x, op);
        }
        x.done.pending.set(x.done.pending.get() - 1);
        if x.done.finished.get() {
            self.finish_critical(x);
        }
    }
    fn finish_critical(&mut self, x: &Cast) {
        x.done.finished.set(true);
        if x.done.pending.get() == 0 && !x.done.consumed.borrow().is_empty() {
            for k in x.done.consumed.borrow().iter() {
                if let Some(end) = self.m[k.j].timed.iter().find(|t| t.k == *k && t.once).map(|t| t.end) {
                    self.clear_clip(*k, end);
                }
            }
        }
    }
    /// Shared damage bucket: outgoing, down, status, received and debuffed bonuses. mode 99 = pursuit.
    fn bonus(&mut self, i: usize, j: Id, mode: u8) -> i64 {
        let now = self.now;
        let e = self.foe(j);
        let mut b = self.outgoing(i, j) - self.v(i, ix(42)) - self.v(i, ix(43)) - e.total(ix(52), now);
        if e.any_until {
            const STATUS: [usize; 7] = [0, ix(3020), ix(3022), ix(3024), ix(3026), ix(3028), ix(3030)];
            for k in 1..7 {
                if e.active(k, now) {
                    b += self.v(i, STATUS[k]);
                }
            }
        }
        if mode == 20 || mode == 30 {
            b += self.v(i, ix(140)) - self.v(i, ix(141)) + e.total(ix(55), now) - e.total(ix(56), now);
        } else if mode == 0 {
            b += e.total(ix(53), now) - e.total(ix(54), now);
        }
        if e.debuffed(now) {
            b += self.v(i, ix(3101));
        }
        b
    }
    /// Damage-dealt bonus of member i against enemy j.
    fn outgoing(&self, i: usize, j: Id) -> i64 {
        let mut value = self.v(i, ix(41));
        let Some(tab) = self.tab else { return value };
        let traits = if j == 0 { tab.traits } else { tab.adds[&self.foe(j).enemy].traits };
        for &(who, code, slot, mask) in &self.c.filters {
            if who == i && slot == 0 && traits & mask != 0 {
                value = value.max(self.v(i, code));
            }
        }
        // 星憧: back row against the boss, front row against the others.
        if let (Some((cut, _)), true) = (tab.stars, self.m[i].raid.starred.gt(self.now)) {
            if (i >= self.c.nf && i < self.c.field) == (j == 0) {
                value -= cut;
            }
        }
        value
    }
    /// Factors of the element: weak hit with its bonus per mille, what the resistance leaves.
    fn matchup(&self, i: usize, j: Id, bonus: i64) -> (f64, f64) {
        let Some(tab) = self.tab else {
            return (weak_factor_of(!self.c.weak.is_empty() && self.c.weak[j as usize], bonus), 1.0);
        };
        let row = if j == 0 { &tab.element } else { &tab.adds[&self.foe(j).enemy].element };
        let (weak, resist) = row[self.c.prof[i].element as usize - 1];
        (weak_factor_of(weak, bonus), (1.0 - resist).clamp(0.0, 1.0))
    }
    /// DEF and void per mille of enemy j for a hit now, with what the boss gives itself.
    fn guarded(&self, j: Id) -> (i64, i64) {
        let (defence, void) = self.foe(j).at(if self.c.buffs { self.own_buffs(j) } else { 0 }, self.now);
        // A petrified one: the highest of all sources counts, no sum.
        (defence, if self.stoned(j) { void.max(1000) } else { void })
    }
    fn servant_cut(&self, j: Id) -> f64 {
        if self.tab.is_some() { self.foe(j).total(ix(52), self.now) as f64 / 1000.0 } else { 0.0 }
    }
    fn cut(&self, j: Id) -> f64 {
        if j == 0 { self.reduction } else { 0.0 }
    }
    fn deal_clip(&mut self, x: &Rc<Cast>, op: &'c Op, ev: &Ev, j: Id, split: Option<f64>) {
        let c = self.c;
        let i = x.actor;
        self.anger(x, j);
        let (rate, drain) = match &op.what {
            Do::Linked { base, step, code } => {
                assert!(x.mode == 0 || *code < NSTACK || *code == ix(170), "stack snapshot");
                ((base + step * self.stk(i, *code)) as f64 / 1000.0, 0)
            }
            Do::Damage { raw, enhance, drain, .. } => match split {
                Some(r) => (r / 100.0, 0),
                None => {
                    let mut raw = *raw;
                    if x.mode != 0 {
                        for (mask, v) in enhance {
                            let e = self.foe(j);
                            if (1..7).any(|k| mask & (1 << k) != 0 && e.active(k, self.now)) {
                                raw += v;
                            }
                        }
                    }
                    (raw / 100.0, *drain)
                }
            },
            _ => unreachable!(),
        };
        let bonus = self.bonus(i, j, x.mode);
        let (defense, void) = self.guarded(j);
        let crit = if x.critical { self.stats(i).crit_damage as f64 / 1000.0 } else { 1.0 };
        let key = self.key(j);
        let roll = self.roll(c.ids[i], &op.tag.key_r, ev, &key, "damage");
        let (weak, element) = self.matchup(i, j, self.v(i, ix(202)) - self.v(i, ix(203)));
        let bucket = 1.0 + bonus as f64 / 1000.0 + void as f64 / 1000.0 - self.cut(j);
        let atk = self.attack_stat(i);
        let value = damage(atk, defense, rate, crit, weak, bucket, roll, element);
        ev!(self, "hit", c.ids[i], "{}|{key}|{}|{value}", op.tag.owner, F(rate));
        if drain != 0 {
            let points = fdiv(value * drain, 1000);
            self.points[i] += points;
            let mut s = String::with_capacity(160);
            s.push_str("drain");
            c.ids[i].w(&mut s);
            s.push_str(&op.tag.key_r);
            ev.put(c, &mut s);
            if self.seen.insert(s) {
                self.coeff[i] += rate * drain as f64 / 1000.0;
            }
            self.heal_clip(i, i, points, &op.tag.owner, ev, false);
        }
        self.credit_clip(j, value, Some(i), Some(ev));
        if value != 0 || c.has_chase {
            let e = Ev::Hit(ev, &key);
            let n = Note { value: Num::I(value), critical: x.critical, ..Note::default() };
            self.notify(Topic::GiveDamage, Who::M(i), &e, n);
        }
        if x.critical && self.once > 0 && x.done.consumed.borrow().is_empty() {
            *x.done.consumed.borrow_mut() = self.m[i].timed.iter().filter(|t| t.once).map(|t| t.k).collect();
        }
    }
    fn heal_clip(&mut self, i: usize, j: usize, value: i64, owner: &str, ev: &Ev, ability: bool) {
        let c = self.c;
        if self.peace && c.buffs && self.member_hits && !self.measure {
            return;
        }
        if value > 0 && self.m[j].raid.hunger > 0 {
            self.m[j].raid.hunger -= 1;
        }
        let old = self.m[j].hp;
        let hp = self.stats(j).hp;
        let new = old.add(Dec::int(value).muli(1000).divi(hp)).min(D1000);
        self.m[j].hp = new;
        if !new.eq(old) {
            self.invalidate(j, 7);
        }
        if c.heal_on_full || new.gt(old) {
            self.recv[i * c.n + j] += 1;
        }
        ev!(self, "heal", c.ids[i], "{owner}|{}|{value}|{}", c.ids[j], new.sub(old));
        let note = || Note { recipient: Some(j), value: Num::I(value), ..Note::default() };
        if !ability {
            self.notify(Topic::GiveRecovery, Who::M(i), ev, note());
        }
        self.notify(Topic::ReceiveRecovery, Who::M(j), &Ev::Rec(c.ids[i], ev, c.ids[j]), note());
    }
    #[allow(clippy::too_many_arguments)]
    fn recover_clip(&mut self, i: usize, critical: bool, tag: &Tag, h: &Heal, ev: &Ev, j: usize, ability: bool) {
        let c = self.c;
        let (value, points) = match h.kind {
            1 => {
                let (a, b) = (self.stats(i).hp, self.stats(j).hp);
                let mut v = [a, b, a.max(b)][h.source as usize] as f64 * h.rate / 100.0;
                if h.cap != 0 {
                    v = v.min(h.cap as f64);
                }
                (v, v)
            }
            2 => (h.fixed as f64, h.fixed as f64),
            _ => {
                let p = &c.prof[i];
                let mut up = self.v(i, ix(110)) - self.v(i, ix(111));
                if c.common.heal_atk {
                    up += self.v(i, ix(10)) + self.v(i, ix(14)) - self.v(i, ix(11)) + c.common.crest * self.m[i].stacks[IMPACT];
                }
                let power = fdiv((self.party[i][0] + self.v(i, ix(12)) - self.v(i, ix(13))) * (1000 + up), 1000).max(1) as f64;
                let crit = if critical { self.stats(i).crit_damage as f64 / 1000.0 } else { 1.0 };
                let elemental = if p.element != 0 && p.element == c.prof[j].element { 1.1 } else { 1.0 };
                let u = self.priority(c.ids[i], &tag.key_r, ev, c.ids[j], "heal");
                let v = power * (h.rate / 100.0) * 0.4000000059604645 * crit * elemental * (0.95 + 0.1 * u);
                (v, power * h.rate / 100.0 * 0.4)
            }
        };
        self.points[i] += points.floor() as i64;
        let mut s = String::with_capacity(160);
        c.ids[i].w(&mut s);
        s.push_str(&tag.key_r);
        ev.put(c, &mut s);
        if self.seen.insert(s) {
            self.coeff[i] += h.rate / 100.0;
        }
        self.heal_clip(i, j, value.floor() as i64, &tag.owner, ev, ability);
    }
    fn apply_buff(&mut self, i: usize, tag: &Tag, b: &Buff, ev: &Ev, j: Id, effect: Option<i64>) {
        let c = self.c;
        if b.code == ix(602) && !c.common.foes.taunt {
            return;
        }
        let Some(m) = member(j) else {
            if c.flags[b.code].strategy == 0 || b.dur.is_zero() {
                return; // reported as an issue by the reference
            }
            let more = if b.code == ix(1064) && c.common.foes.loss { self.v(i, ix(1065)) } else { 0 };
            let (r, _) = self.debuff(j, b.code, b.v + more, b.dur, c.ids[i], &tag.key_r, ev, false);
            ev!(self, "debuff", c.ids[i], "{}|{}|{r}", self.logical(j), tag.owner);
            return;
        };
        if b.code < NSTACK {
            if b.code == 2 && self.m[m].stacks[2] != 0 {
                return;
            }
            self.stack(m, b.code, b.v, &tag.owner_r, ev, i, effect);
        } else {
            let mut b = *b;
            if b.code == ix(1) {
                let (x, y) = (self.stats(i).hp, self.stats(m).hp);
                b.v = fdiv([x, y, x.max(y)][b.limit as usize] * b.v, 1000);
                b.limit = 0;
            }
            self.store_buff(i, tag, &b, m);
            let e = Ev::Recv(&tag.owner_r, ev, c.ids[m], c.codes[b.code]);
            self.received(m, b.code, Some(i), &e, effect, 1);
        }
    }
    fn store_buff(&mut self, i: usize, tag: &Tag, b: &Buff, j: usize) {
        let f = self.c.flags[b.code];
        let mut k = TKey { j, code: b.code, actor: i, own: tag.id, src: Src::Plain };
        let mut v = b.v;
        if b.limit != 0 {
            k.src = Src::Cap(b.limit);
            v += self.m[j].timed.iter().find(|t| t.k == k).map_or(0, |t| t.v);
        } else if (f.additive || f.higher) && !tag.noncumul {
            self.grant += 1;
            k.src = Src::Grant(self.grant);
        }
        let end = self.now.add(b.dur);
        self.put_timed(k, v, end, tag.once);
        ev!(self, "buff", if i == CRYSTAL { tag.owner.to_string() } else { self.c.ids[i].to_string() }, "{}|{}|{}|{v}|{end}", self.c.ids[j], tag.owner, self.c.codes[b.code]);
        if !b.dur.is_zero() {
            self.at(end, P_END, E::Clear(k, end));
        }
    }
    fn put_timed(&mut self, k: TKey, v: i64, end: Dec, once: bool) {
        // A projectile of a fallen member still lands. Its buff on the member would be there after a revival.
        if self.tab.is_some() && k.j < self.c.field && self.m[k.j].hp.is_zero() {
            return;
        }
        let list = &mut self.m[k.j].timed;
        match list.iter_mut().find(|t| t.k == k) {
            Some(t) => {
                t.v = v;
                t.end = end;
                if once && !t.once {
                    t.once = true;
                    self.once += 1;
                }
            }
            None => {
                list.push(Timed { k, v, end, once });
                self.once += usize::from(once);
            }
        }
        self.revalue(k.j, k.code);
    }
    fn revalue(&mut self, j: usize, code: usize) {
        let (mut regular, mut sum, mut capped, mut limit) = (0, 0, 0, 0);
        let additive = self.c.flags[code].additive;
        for t in self.m[j].timed.iter().filter(|t| t.k.code == code) {
            if let Src::Cap(n) = t.k.src {
                capped += t.v;
                limit = limit.max(n);
            } else if additive {
                sum += t.v;
            } else {
                regular = regular.max(t.v);
            }
        }
        self.set_temp(j, code, regular + sum + capped.min(limit));
    }
    fn clear_clip(&mut self, k: TKey, end: Dec) {
        let list = &mut self.m[k.j].timed;
        if let Some(at) = list.iter().position(|t| t.k == k && t.end.eq(end)) {
            let t = list.remove(at); // insertion order, like the reference's dict: `absorb` reads it
            self.once -= usize::from(t.once);
            self.revalue(k.j, k.code);
        }
    }
    fn distribution(&mut self, x: &Cast, op: &Op, ev: &Ev, base: i64, mult: i64, code: usize) {
        let c = self.c;
        let i = x.actor;
        let n = self.stk(i, code);
        let amount = base + fdiv(n.max(0) * mult, 1000);
        let mut out: Vec<(usize, i64, i64)> = (0..c.field)
            .filter(|&j| self.present(j) && op.tgt.element & (1 << c.prof[j].element) != 0)
            .map(|j| (j, self.m[j].stacks[IMPACT], 0))
            .collect();
        for _ in 0..amount.max(0) {
            // min() keeps the first of equal members.
            let Some(best) = out.iter_mut().filter(|o| o.1 + o.2 < 20).min_by_key(|o| o.1 + o.2) else { break };
            best.2 += 1;
        }
        for &(j, _, count) in &out {
            if count != 0 {
                self.stack(j, IMPACT, count, &op.tag.owner_r, ev, i, None);
            }
        }
        if n != 0 {
            self.m[i].stacks[code] = 0;
            self.refresh();
        }
        ev!(self, "distribution", c.ids[i], "{}|{amount}", op.tag.owner);
    }

    // ---- skills and force chain (skill_runtime) ------------------------------------------------

    fn rule(&self, i: usize, k: usize) -> impl Iterator<Item = &'c Rule> + '_ {
        let c = self.c;
        c.rules[i][k].iter().filter(|r| r.2.is_none_or(|x| self.inst[x]))
    }
    fn eligible(&self, i: usize, kind: u8) -> bool {
        let Some(s) = &self.c.prof[i].skill[usize::from(kind == 30)] else { return false };
        if !self.present(i) {
            return false;
        }
        if kind == 20 {
            return !(s.requires_empty && self.m[i].servant.is_some()) && self.rule(i, 0).next().is_none();
        }
        self.rule(i, 1).all(|(_, d, _)| BASE[..NSTACK].iter().position(|k| *k == d[0]).map_or(0, |k| self.m[i].stacks[k]) >= d[1])
    }
    fn launch(&mut self, i: usize, kind: u8, lane: u8, roster: &[usize]) {
        if !self.eligible(i, kind) {
            return;
        }
        let c = self.c;
        let plan = c.prof[i].skill[usize::from(kind == 30)].as_ref().unwrap();
        self.m[i].latest = kind;
        let id = c.ids[i];
        let slot = match self.m[i].skill.iter().position(|x| x.0 == (kind, lane)) {
            Some(k) => k,
            None => {
                self.m[i].skill.push(((kind, lane), 0));
                self.m[i].skill.len() - 1
            }
        };
        let attempt = self.m[i].skill[slot].1;
        self.m[i].skill[slot].1 += 1;
        let ev = Ev::Skill(id, kind, lane, attempt, None);
        let action = if kind == 20 { "self_skill" } else { "fc_attack" };
        let rate = self.stats(i).crit + c.gear[i].1;
        let crit = c.procs && self.crit(i, &format!("('{action}', {})", LANE[lane as usize]), attempt, rate);
        let who = Who::M(i);
        let value = Num::I(if kind == 20 { 4 } else { 8 });
        self.notify(Topic::NormalAttackCount, who, &ev, Note { value, ..Note::default() });
        self.notify(Topic::OtherAllyActivateActionSkill, who, &ev, Note { value: Num::I(kind as i64), ..Note::default() });
        if crit {
            self.notify(Topic::Critical, who, &ev, Note::default());
            self.cursor_notify(i, 2);
        }
        let snapshot = self.held(i);
        let mut spent: Vec<(usize, i64, bool)> = vec![];
        let late = |cost: &(usize, i64)| c.common.aim.late_branch && plan.roots.iter().filter_map(|o| o.late.as_ref()).any(|l| l.contains(cost));
        let waits = plan.costs.iter().any(late);
        for &(k, n) in plan.costs.iter().filter(|c| !late(c)) {
            let ok = self.consume(i, k, n, roster, &Ev::Skill(id, kind, lane, attempt, Some((c.codes[k], n))));
            match spent.iter_mut().find(|s| s.0 == k && s.1 == n) {
                Some(s) => s.2 = ok,
                None => spent.push((k, n, ok)),
            }
        }
        let mut x = Cast {
            attempt,
            critical: crit,
            epoch: self.m[i].epoch,
            mode: kind,
            lane,
            snapshot,
            spent,
            roster: if waits { roster.into() } else { Rc::from([]) },
            ..Cast::plain(i)
        };
        let mut ids = match &plan.search {
            Some(op) => {
                let ids = self.choose_targets(&x, op, &ev);
                // ChainSkillSequence.PreExecuteSkill: nobody by the condition of the chain.
                let other = ids.is_empty() && kind == 30 && self.pat.is_some() && (c.common.aim.aerial.is_some() || c.common.aim.search_all);
                if other { self.newest(i).map_or(ids, Ids::one) } else { ids }
            }
            None => {
                let ids = self.candidates();
                let ids = self.reachable(ids, i, action_of(kind));
                if self.pat.is_some() { self.ranked(ids, Order::Hate, i) } else { ids }.cut(1)
            }
        };
        let mut moved = String::new();
        if self.pat.is_some() && c.place[usize::from(kind == 30)] {
            let (place, target) = self.cast_place(i, kind, &ids);
            self.plan_move(i, kind, &ids);
            x.place.set(place);
            if let Some(j) = target {
                ids = Ids::one(j);
            }
            if self.trace.is_some() {
                let place = place.map_or(String::new(), |p| format!("{} {}", F(p.0), F(p.1)));
                moved = format!("|{place}|{}", target.map_or("None".into(), |j| j.to_string()));
            }
        }
        *x.targets.borrow_mut() = self.stamp(&ids);
        if kind == 20 && plan.search.is_none() && c.caster[i].as_ref().is_some_and(|w| w.hates) {
            x.started = self.startable(i, 2, &ids);
        }
        let length = plan.prep.add(plan.body);
        if self.local.is_some() {
            self.m[i].chain_until = Some(self.anim.add(length));
        } else {
            self.m[i].doing = Some((action_of(kind) as u8, self.now.add(length)));
        }
        let x = Rc::new(x);
        ev!(self, action, id, "{attempt}|{}|{:?}|{}|{}{}", LANE[lane as usize], self.names(&ids), self.anim, plan.context, moved);
        self.acted(i, kind == 30);
        if kind == 20 {
            self.reset_combo(i);
            let until = self.now.add(plan.prep).add(plan.body);
            self.m[i].action_until = until;
            self.cast_guard(i, until);
            self.m[i].busy = until.add(c.prof[i].plan.wait);
        }
        for op in &plan.roots {
            self.queue_clip(plan.prep.add(op.off), E::Clip(x.clone(), op));
        }
        self.queue_clip(plan.prep.add(plan.body), E::SkillEnd(x));
    }
    /// The last enemy of the list that the chain of i reaches, not the nearest one.
    fn newest(&self, i: usize) -> Option<Id> {
        let last = self.adds.iter().rev().map(|a| a.0)
            .find(|&j| self.live.contains(&j) && self.foe(j).flags & 1 == 0 && !(self.c.common.aim.newborn && self.foe(j).fresh) && self.reaches_up(i, 3, j));
        last.or_else(|| self.live.contains(&0).then_some(0))
    }
    /// fc_place.py. Where the caster stands, and the enemy it jumps to instead of its targets.
    fn cast_place(&mut self, i: usize, kind: u8, ids: &[Id]) -> (Option<(f64, f64)>, Option<Id>) {
        let c = self.c;
        let Some(who) = &c.caster[i] else { return (None, None) };
        let Some(rule) = &who.range[usize::from(kind == 30)] else { return (None, None) };
        let own = self.own_place(i);
        if who.centred {
            let at = match ids.first() {
                Some(&j) if member(j).is_none() => self.point(j),
                _ => own,
            };
            return (Some(at), None);
        }
        if kind == 20 || ids.is_empty() || ids.iter().any(|&j| member(j).is_some() || self.in_range(i, rule, own, j)) {
            return (Some(own), None);
        }
        let Some(j) = self.newest(i) else { return (Some(own), None) };
        let gap = 0.8 * if rule.kind == 1 { rule.far } else { rule.high };
        let x = self.face(j).0;
        let x = if x > own.0 { x - gap } else { x + gap };
        (Some((x.min(self.pose().0 + 5.0), own.1)), Some(j))
    }
    /// CharacterActionRule.IsInsideAttackArea. The boss always passes the depth.
    fn in_range(&mut self, i: usize, rule: &Range, own: (f64, f64), j: Id) -> bool {
        if rule.kind == 0 {
            return true;
        }
        let (near, end) = if rule.kind == 1 { (0.0, rule.far) } else { (rule.low, rule.high) };
        let back = i >= self.c.nf && i < self.c.field;
        let scale = if rule.kind == 2 && back { 2.0 } else { 1.0 };
        let d = self.face(j).0 - own.0;
        let end = end * (scale * (1.0 + self.v(i, ix(4001)) as f64 / 1000.0));
        near * scale - 1e-8 <= d && d <= end + 1e-8 && (j == 0 || (self.point(j).1 - own.1).abs() <= rule.depth / 2.0 + 1e-8)
    }
    /// Where the box of a placed cast lies: at the caster, or at the target as long as it is there.
    fn box_origin(&mut self, x: &Cast, mut place: (f64, f64)) -> (f64, f64) {
        if self.walk().is_some() {
            if x.mode == 0 {
                return place;
            }
            if x.mode == 20 && self.m[x.actor].away.is_some_and(|a| self.now.lt(a.1)) {
                place = self.standing_at(x.actor);
                x.place.set(Some(place)); // it stays there on this cast
            }
        }
        if self.c.caster[x.actor].as_ref().is_some_and(|w| w.centred) {
            if let Some(&j) = self.retain(&x.targets).first() {
                return self.point(j);
            }
        }
        place
    }
    /// Slots as Python sees them: member ids and enemy numbers.
    fn names(&self, ids: &[Id]) -> Vec<i64> {
        ids.iter().map(|&j| member(j).map_or(j as i64, |i| self.c.ids[i])).collect()
    }
    fn finish_skill(&mut self, x: &Cast) {
        self.finish_critical(x);
        let i = x.actor;
        if self.m[i].epoch == x.epoch && self.present(i) {
            self.cursor_finish(i, false);
            self.m[i].from = self.now;
            let wait = self.c.prof[i].plan.wait.mul(self.wait_factor(i));
            let t = self.now.add(wait);
            let old = self.m[i].busy;
            if x.mode == 20 {
                self.m[i].busy = t.max(self.m[i].tail);
                if self.m[i].busy.lt(old) && self.auto {
                    self.check_ready(i);
                }
            } else {
                self.m[i].busy = old.max(t);
            }
        }
    }
    /// No orb starts while the gauge is full. Otherwise its value is added when it arrives.
    fn mana_orb(&mut self, v: Dec, who: i64, src: &'c str) {
        if self.c.orb_delay.is_zero() {
            self.exec(E::Orb(v, who, src));
        } else if self.mana.lt(D10) {
            self.at(self.now.add(self.c.orb_delay), P_CLOCK, E::Orb(v, who, src));
        } else {
            if who == CLOCK {
                ev!(self, "orb_blocked", "clock", "{v}|{src}");
            } else {
                ev!(self, "orb_blocked", who, "{v}|{src}");
            }
        }
    }
    /// The only entry for income. Miasma halves drops from level 1, natural mana from 2, everything from 3.
    fn mana_delta(&mut self, v: Dec, who: impl Display, src: &str) {
        let from = match src {
            "enemy_drop" | "assault_break" => 1,
            "natural" => 2,
            _ => 3,
        };
        let v = if self.c.miasma >= from { v.divi(2) } else { v };
        let gain = v.min(D10.sub(self.mana));
        self.mana = self.mana.add(gain);
        ev!(self, "mana", who, "{gain}|{src}");
    }
    fn begin_skills(&mut self) {
        let c = self.c;
        self.auto = true;
        for i in 0..c.n {
            if c.prof[i].gauge.is_some() {
                self.set_tick(i, c.charge_tick);
                self.check_ready(i);
            }
        }
        self.at(c.first_tick, P_CLOCK, E::Mana);
        for (k, x) in c.break_mana.iter().enumerate() {
            self.at(x.0, P_CLOCK, E::Break(k));
        }
        self.tick_auto = c.idle;
        self.poll = c.auto_period.muli(if c.idle { c.speed } else { 1 });
        let mut phase = Dec::ZERO;
        if self.tick_auto {
            phase = match c.auto_phase {
                Some(p) => p.muli(c.speed),
                None => {
                    let key = format!("({}, ('clock', 'auto', 'phase'), 0)", self.seed);
                    self.poll.muli((unit(word(key.as_bytes())) * 1e6) as i64).divi(1_000_000)
                }
            };
        }
        self.at(phase, P_AUTO, E::Choose);
    }
    fn mana_tick(&mut self) {
        let c = self.c;
        let t = if c.new_stage_on_tick { self.now } else { Dec::ZERO.max(self.now.sub(c.tick)) };
        let rate = if c.nine || t.lt(Dec::int(30)) {
            Dec::new(1, -1)
        } else if t.lt(Dec::int(60)) {
            Dec::new(15, -2)
        } else {
            Dec::new(2, -1)
        };
        self.mana_delta(c.tick.mul(rate), "clock", "natural");
        self.at(self.now.add(c.tick), P_CLOCK, E::Mana);
    }
    fn set_tick(&mut self, i: usize, t: Dec) {
        self.m[i].due = Some(t);
        self.at(t, P_CLOCK, E::Personal(i, t));
    }
    fn full(&self, i: usize) -> bool {
        self.m[i].gauge.ge(Dec::int(self.c.prof[i].gauge.expect("gauge")))
    }
    fn check_ready(&mut self, i: usize) {
        if self.full(i) && self.local.is_none() && self.eligible(i, 20) {
            self.at(self.now.max(self.m[i].busy), P_READY, E::Ready(i));
        }
    }
    /// A ready skill asks for an enemy again, one look at a time.
    fn look_later(&mut self, i: usize, wait: Dec) {
        if self.m[i].waiting.le(self.now) {
            self.m[i].waiting = self.now.add(wait);
            self.at(self.m[i].waiting, P_READY, E::Ready(i));
        }
    }
    fn ready_skill(&mut self, i: usize) {
        if !self.full(i) || !self.eligible(i, 20) || self.live.is_empty() {
            return;
        }
        if self.now.lt(self.m[i].busy) {
            return self.check_ready(i);
        }
        if self.m[i].every.is_some() {
            let Some(t) = self.follow_gate(i) else {
                self.m[i].follower = true;
                return;
            };
            if t.gt(self.now) {
                self.at(t, P_READY, E::Ready(i));
                return;
            }
            self.m[i].follower = false;
        }
        let wants = |s: &Self| s.c.prof[i].skill[0].as_ref().unwrap().wants;
        if self.pat.is_some() && self.nobody(i) {
            // Nobody that can be chosen: the skill stays ready.
            return self.look_later(i, Dec::new(5, -1));
        }
        if self.pat.is_some() && self.c.common.aim.hate_first.is_some() && i < self.c.field && wants(self) && self.c.prof[i].skill[0].as_ref().unwrap().search.is_none() {
            if self.m[i].waiting.gt(self.now) {
                return;
            }
            if let Some(t) = self.most_hated(i, 2).first().copied().and_then(|n| self.leader_away(i, 2, n)) {
                return self.look_later(i, t);
            }
        }
        self.m[i].gauge = Dec::ZERO;
        self.launch(i, 20, 2, &[]);
        self.wake_followers();
    }
    fn choose_chain(&mut self) {
        self.auto_pause = Dec::ZERO;
        self.poll_chain();
        let mut delay = self.poll;
        if self.tick_auto {
            while delay.le(self.auto_pause) {
                delay = delay.add(self.poll);
            }
            delay = delay.sub(self.auto_pause);
        }
        self.at(self.now.add(delay), P_AUTO, E::Choose);
    }
    fn poll_chain(&mut self) {
        let c = self.c;
        if let Some(tab) = self.tab.filter(|t| !matches!(t.hand, Hand::Card)) {
            let auto = matches!(tab.hand, Hand::Auto);
            // One crystal at a time, as soon as it can be paid: the barrier, the assault and line 3.
            if self.t.barrier != 0 || self.phase >= ASSAULT {
                if !self.grown(self.live).is_empty()
                    && self.cooldown.le(self.now)
                    && self.now.lt(c.limit)
                    && !(!auto && self.front_due != 0 && self.press(0, true))
                {
                    self.press(1, true);
                }
                return;
            }
            if let Hand::Save(part, full) = tab.hand {
                if self.phase == 2 && self.foe(0).hp as i64 * 1000 <= tab.line * part && self.mana.lt(Dec::int(full)) {
                    return;
                }
            }
        }
        let known = self.grown(self.live);
        if known.is_empty() || self.now.lt(self.cooldown) || self.now.eq(c.limit) && !c.press_at_end {
            return;
        }
        let front = if c.idle { known.len() >= 3 && c.wind_auto } else { self.front_due != 0 && !self.second };
        let back = self.second || c.tap || self.mana.ge(c.gems[1].as_ref().unwrap().mana_min);
        for lane in if c.idle && !c.front_first { [1, 0] } else { [0, 1] } {
            if [front, back][lane] && self.press(lane, !c.idle) {
                break;
            }
        }
    }
    /// player: does not wait for members in motion. AUTO does, and it looks at the positioning windows.
    fn press(&mut self, lane: usize, player: bool) -> bool {
        let c = self.c;
        let Some(gem) = &c.gems[lane] else { return false };
        const FREE: usize = ix(20000001);
        let temp = |s: &Self, i: usize| s.temp[i * s.nc + FREE];
        let off = if lane == 0 { (0..c.n).filter(|&i| self.present(i)).map(|i| temp(self, i)).max().unwrap_or(0) } else { 0 };
        let cost = (gem.cost - off).max(0);
        let group = &c.fc[lane];
        if group.is_empty() || self.mana.lt(Dec::int(cost)) {
            return false;
        }
        let linked = |i: usize| c.prof[i].chain[lane];
        let mut order: Vec<usize> = Vec::with_capacity(c.n);
        for i in group.iter().copied().chain((0..c.n).filter(|&i| linked(i))) {
            if !order.contains(&i) {
                order.push(i);
            }
        }
        let now = self.now;
        let within = |a: &[(usize, Dec, Dec)], i: usize| a.iter().any(|w| w.0 == i && w.1.le(now) && now.lt(w.2));
        let moving = |s: &Self, i: usize| {
            s.present(i) && s.m[i].action_until.gt(now) || !player && within(&c.positioning, i)
        };
        if (c.block == 1 || c.block == 0 && !player) && order.iter().any(|&i| moving(self, i)) {
            return false;
        }
        let ids: Vec<usize> = order
            .into_iter()
            .filter(|&i| {
                linked(i) && !within(&c.unable, i) && !moving(self, i) && self.m[i].tail.le(now) && self.eligible(i, 30)
            })
            .take(gem.limit)
            .collect();
        if ids.is_empty() {
            return false;
        }
        if lane == 0 {
            for i in 0..c.n {
                if temp(self, i) != 0 {
                    self.cancel_code(i, FREE);
                }
            }
            self.front_due = (self.front_due - 1).max(0);
        } else if !c.idle {
            self.front_due += c.front_per_back;
            if c.pair {
                self.second = !self.second;
            }
        }
        self.mana = self.mana.addi(-cost);
        self.cooldown = now.add(c.cooldown);
        let key: Rc<str> = format!("({}, {})", LANE[lane], self.press_no[lane]).into();
        self.press_no[lane] += 1;
        let qualified: Vec<usize> =
            ids.iter().copied().filter(|&i| self.stk(i, gem.code) >= self.crest_need(i, gem.code, gem.min, &ids)).collect();
        let count = qualified.len();
        let wind_atk = if gem.wind { qualified.iter().map(|&i| self.attack_stat(i)).sum() } else { 0 };
        let rank = c.rank + ids.iter().map(|&i| self.rule(i, 2).map(|r| r.1[0]).sum::<i64>()).sum::<i64>();
        let lane8 = lane as u8;
        self.notify(
            Topic::ActivateForceChainAssignedOnlyOnStart,
            Who::Lane(lane8),
            &Ev::Text(&key),
            Note { roster: &ids, ..Note::default() },
        );
        let names: Vec<i64> = ids.iter().map(|&i| c.ids[i]).collect();
        if self.kind == GOSPEL && c.buffs {
            self.chains.push((key.clone(), ids.clone()));
        }
        ev!(self, "press", LANE[lane], "{cost}|{rank}|{names:?}|{count}");
        if lane == 1 {
            self.presses.push((count as i64, names));
        }
        self.local = Some(BinaryHeap::with_capacity(64));
        let mut elapsed = Dec::ZERO;
        let mut ends = vec![];
        let roster: Rc<[usize]> = ids.clone().into();
        for (pos, &i) in ids.iter().enumerate() {
            let plan = c.prof[i].skill[1].as_ref().unwrap();
            let span = plan.prep.add(plan.body);
            ends.push((i, elapsed.add(span), span));
            self.queue_clip(elapsed, E::Launch(i, lane8, roster.clone()));
            elapsed = elapsed.add(span.min(if pos + 1 == ids.len() { c.ctx.last_wait } else { c.ctx.chain_wait }));
        }
        let begin = elapsed.add(c.finish_cutin);
        let finish = begin.add(gem.duration);
        self.auto_pause = finish;
        for (i, end, span) in ends {
            if let (true, Some(due)) = (c.fc_charge, self.m[i].due) {
                let start = end.sub(span);
                let inside = Dec::ZERO.max(end.min(finish).sub(start));
                let mut left = due.sub(now);
                while left.le(inside) {
                    self.queue_clip(start.add(left), E::Frozen(i));
                    left = left.add(c.charge_tick);
                }
                self.set_tick(i, now.add(left).sub(inside));
                if let (Some(due), false) = (self.m[i].normal_due, inside.is_zero()) {
                    self.schedule_field(i, now.max(due.sub(inside)));
                }
            }
            let tail = Dec::ZERO.max(end.sub(finish));
            self.m[i].tail = now.add(tail);
            self.m[i].doing = (!tail.is_zero()).then(|| (3, now.add(tail)));
            self.cast_guard(i, now.add(tail));
            self.m[i].busy = self.m[i].busy.max(self.m[i].tail);
            ev!(self, "chain_flow", c.ids[i], "{end}|{finish}|{tail}");
        }
        if gem.rank.is_some() {
            for (n, off) in gem.times.iter().enumerate() {
                self.queue_clip(begin.add(*off), E::Strike(gem, rank, key.clone(), n as i64));
            }
        }
        if gem.wind && count > 0 {
            self.queue_clip(begin.add(Dec::new(15, -1)), E::Wind(key.clone(), wind_atk));
        }
        if let (Some(x), true) = (&gem.combo, count > 0) {
            self.queue_clip(begin.add(x.0), E::WindCombo(gem, key.clone()));
        }
        if !gem.rates.is_empty() {
            self.queue_clip(begin.add(Dec::new(3333, -3)), E::CrystalBuff(gem, key.clone(), count));
        }
        while self.local.as_ref().unwrap().peek().is_some_and(|t| t.t.le(finish)) {
            let it = self.local.as_mut().unwrap().pop().unwrap();
            self.anim = it.t;
            let e = self.take(it.k);
            self.exec(e);
        }
        while let Some(it) = self.local.as_mut().unwrap().pop() {
            let e = self.take(it.k);
            self.at(now.add(it.t).sub(finish), P_CLIP, e);
        }
        self.local = None;
        self.anim = Dec::ZERO;
        self.chain_done(lane8, &key);
        true
    }
    fn chain_done(&mut self, lane: u8, key: &str) {
        self.settle();
        ev!(self, "fc_end", LANE[lane as usize], "{key}");
        if let Some(at) = self.chains.iter().position(|x| &*x.0 == key) {
            for j in self.chains.remove(at).1 {
                let lv = &mut self.m[j].raid.gospel;
                *lv = (*lv - 1).max(0);
            }
        }
        self.notify(Topic::ActivateForceChain, Who::Lane(lane), &Ev::Text(key), Note::default());
        for i in 0..self.c.n {
            if self.c.prof[i].gauge.is_some() {
                self.check_ready(i);
            }
        }
    }
    fn wind_append(&mut self, key: &str, atk: i64) {
        let live = self.hittable(self.live);
        for &j in live.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let target = self.key(j);
            let roll = self.roll("'열풍'", key, &Ev::Text("'append'"), &target, "rank");
            let value = crystal_damage(atk, self.guarded(j).0, 1.25, roll);
            ev!(self, "crystal_strike", "열풍", "{value}|{target}");
            self.credit_clip(j, value, None, None);
        }
    }
    /// The crystal is no member: its buff counts as received, but not as received from another ally.
    fn wind_combo(&mut self, gem: &Gem, key: &str) {
        let c = self.c;
        let (_, buff, tag) = gem.combo.as_ref().unwrap();
        let ev = format!("({key}, 'append')");
        for j in 0..c.field {
            if self.present(j) {
                self.store_buff(CRYSTAL, tag, buff, j);
                let e = Ev::Recv(&tag.owner_r, &Ev::Text(&ev), c.ids[j], c.codes[buff.code]);
                self.received(j, buff.code, None, &e, None, 1);
            }
        }
    }
    fn crystal_strike(&mut self, gem: &Gem, rank: i64, key: &str, n: i64) {
        let (base, step) = gem.rank.unwrap();
        let live = self.hittable(self.live);
        let mut text = String::new();
        n.w(&mut text);
        for &j in live.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let target = self.key(j);
            let roll = self.roll(gem.name_r.as_str(), key, &Ev::Text(&text), &target, "rank");
            let value = crystal_damage(base + step * rank, self.guarded(j).0, gem.hits[n as usize], roll);
            ev!(self, "crystal_strike", gem.name, "{value}|{target}");
            self.credit_clip(j, value, None, None);
        }
    }
    fn crystal_buff(&mut self, gem: &Gem, key: &str, count: usize) {
        let rate = gem.rates[count];
        let ruin = gem.name == "붕괴";
        let live = self.hittable(self.live);
        let hit = live.keep(|j| {
            self.debuff(j, gem.debuff, rate, gem.seconds, gem.name_r.as_str(), &gem.name_r, &Ev::Text(key), ruin).0 == "applied"
        });
        ev!(self, "crystal_buff", gem.name, "{}|{rate}|{:?}", self.c.codes[gem.debuff], &*hit);
    }
    fn receive_extra(&mut self, x: &Rc<Cast>, op: &'c Op, ev: &Ev, j: Id) {
        let c = self.c;
        let i = x.actor;
        match &op.what {
            Do::Revive(hp) => self.revive(member(j).expect("revive target"), *hp, Dec::ZERO, ev, false),
            Do::Cleanse(kind) => {
                // Only boss states put ailments on members.
                if let Some(j) = member(j) {
                    let r = &mut self.m[j].raid;
                    let held = r.ail & 1 << 4;
                    if *kind == 0 {
                        (r.until, r.ail) = Default::default();
                    } else {
                        r.until[*kind as usize] = Dec::ZERO;
                        r.ail &= !(1 << kind);
                    }
                    if held != 0 && r.ail & held == 0 && self.tab.is_some() {
                        self.release(j);
                    }
                }
            }
            Do::Cancel(code) => self.cancel_code(member(j).expect("unsupported: cancel on an enemy"), *code),
            Do::Dot { code, v, span, period } => {
                let (r, token) = self.debuff(j, *code, *v, *span, c.ids[i], &op.tag.key_r, ev, false);
                let key = self.key(j);
                ev!(self, "debuff", c.ids[i], "{key}|{}|{r}", op.tag.owner);
                if r == "applied" {
                    let (defense, void) = self.guarded(j);
                    let b = self.outgoing(i, j) - self.v(i, ix(42)) - self.foe(j).total(ix(52), self.now);
                    let bucket = 1.0 + b as f64 / 1000.0 + void as f64 / 1000.0;
                    let atk = self.attack_stat(i);
                    let value = damage(atk, defense, *v as f64 / 1000.0, 1.0, 1.0, bucket, 1.0, 1.0);
                    let d = DotTick {
                        actor: i,
                        op,
                        ev: ev.text(c),
                        j,
                        uid: self.foe(j).uid,
                        token,
                        end: self.now.add(*span),
                        value,
                        period: *period,
                    };
                    self.at(self.now.add(*period), P_CLIP, E::Dot(Box::new(d)));
                }
            }
            Do::Barrier { damage, barrier, dur } => {
                let m = member(j).unwrap();
                let hp = self.stats(m).hp;
                self.m[m].hp = Dec::int(1).max(self.m[m].hp.addi(-damage));
                self.invalidate(m, 7);
                let b = Buff { code: ix(1), v: fdiv(hp * barrier, 1000), dur: *dur, limit: 0 };
                self.store_buff(i, &op.tag, &b, m);
            }
            _ => {
                ev!(self, "unsupported", c.ids[i], "{}", op.kind);
            }
        }
    }
    fn dot(&mut self, d: Box<DotTick<'c>>) {
        let now = self.now;
        if !self.holds((d.j, d.uid)) || now.gt(d.end) {
            return;
        }
        let e = self.foe(d.j);
        if !e.debs.iter().any(|x| x.code == ix(701) && x.token == d.token) {
            return;
        }
        if e.flags & 1 == 0 {
            let Do::Dot { v, .. } = &d.op.what else { unreachable!() };
            ev!(self, "hit", self.c.ids[d.actor], "{}|{}|{}|{}", d.op.tag.owner, self.foe(d.j).key, F(*v as f64 / 1000.0), d.value);
            self.scorching = self.c.common.burn.is_some();
            self.credit_clip(d.j, d.value, Some(d.actor), Some(&Ev::Text(&d.ev)));
        }
        let next = now.add(d.period);
        if next.le(d.end) {
            self.at(next, P_CLIP, E::Dot(d));
        }
    }

    // ---- listeners (listeners.py, subscriptions.py) --------------------------------------------

    fn crest_need(&self, i: usize, k: usize, base: i64, roster: &[usize]) -> i64 {
        let mut need = base;
        if k == IMPACT {
            for &j in roster {
                for (owner, d, _) in self.rule(j, 3) {
                    if d[0] == BASE[k] && (i != *owner || d[1] != 0) {
                        need = (need - d[2]).max(1);
                    }
                }
            }
        }
        need
    }
    fn consume(&mut self, i: usize, k: usize, base: i64, roster: &[usize], ev: &Ev) -> bool {
        let c = self.c;
        let need = self.crest_need(i, k, base, roster);
        let held = self.stk(i, k);
        let ok = held >= need && need > 0;
        let guard = ok && self.temp[i * self.nc + ix(608)] == c.codes[k];
        let used = if ok && !guard { need } else { 0 };
        ev!(self, "consume", c.ids[i], "{}|{base}|{need}|{held}|{used}", c.codes[k]);
        if ok {
            if guard {
                self.cancel_code(i, ix(608));
            } else {
                self.stack(i, k, -used, "'spend'", ev, i, None);
            }
            if k == IMPACT {
                for j in 0..c.n {
                    if self.present(j) {
                        self.cursor_notify(j, 5);
                    }
                }
            }
            let note = || Note { value: Num::I(k as i64), ..Note::default() };
            self.notify(Topic::SpendBuff, Who::M(i), ev, note());
            self.notify(Topic::AllySpendBuff, Who::M(i), ev, note());
        }
        ok
    }
    fn cancel_code(&mut self, i: usize, k: usize) {
        if k < NSTACK {
            let n = self.m[i].stacks[k];
            if n != 0 {
                self.stack(i, k, -n, "'cancel'", &Ev::Text(""), i, None);
            }
        } else {
            let mut gone = 0;
            self.m[i].timed.retain(|t| {
                gone += usize::from(t.k.code == k && t.once);
                t.k.code != k
            });
            self.once -= gone;
            self.revalue(i, k);
        }
        ev!(self, "cancel", self.c.ids[i], "{}", self.c.codes[k]);
    }
    fn start_listeners(&mut self) {
        let c = self.c;
        if c.procs && !c.front_hits.is_zero() && (c.incoming.is_none() || self.measure) {
            self.at(Dec::int(1).div(c.front_hits), P_CLOCK, E::Front(1));
        }
        for (k, x) in c.kills.iter().enumerate() {
            self.at(x.0, P_CLOCK, E::Kill(k));
        }
        if self.timer_origin.is_zero() {
            self.start_timers();
        }
        for i in 0..c.n {
            let hp = self.m[i].hp;
            if self.present(i) && hp.lt(D1000) {
                let key = format!("('initial', {})", c.ids[i]);
                self.notify(Topic::BelowHp, Who::M(i), &Ev::Text(&key), Note { value: Num::D(hp), ..Note::default() });
            }
        }
    }
    fn start_timers(&mut self) {
        for &k in &self.c.by_topic[Topic::Duration as usize] {
            self.schedule_duration(k, 1);
        }
    }
    fn kill_notice(&mut self, i: Option<usize>, ev: &Ev) {
        if let Some(i) = i {
            self.notify(Topic::DestroyEnemy, Who::M(i), ev, Note::default());
        }
        self.notify(Topic::DeadEnemy, i.map_or(Who::None, Who::M), ev, Note::default());
    }
    fn front_trial(&mut self, n: i64) {
        let c = self.c;
        for i in 0..c.nf {
            if self.pat.is_some() && !self.live.contains(&0) {
                break;
            }
            if !self.present(i) || self.m[i].invincible.gt(self.now) {
                continue;
            }
            let ev = Ev::Named("front", c.ids[i], n);
            let dodge = self.stats(i).dodge - self.v(i, ix(71));
            if self.chance(c.ids[i], "'avoid'", "'front'", &ev, "avoid", c.ids[i], (dodge - 1).max(0)) {
                self.dodge_success(i, &ev);
            } else if !c.chip.is_zero() {
                let hp = self.stats(i).hp;
                self.incoming(i, c.chip.muli(hp), &ev, c.chip_charge);
            } else {
                self.notify(Topic::ReceiveDamage, Who::M(i), &ev, Note { value: Num::I(1), ..Note::default() });
            }
        }
        self.at(Dec::int(n + 1).div(c.front_hits), P_CLOCK, E::Front(n + 1));
    }
    fn schedule_duration(&mut self, k: usize, n: i64) {
        let ms = self.c.listener(k).g.ms;
        let frame = if ms != 0 { fdiv(n * ms * 60, 1000) + 1 } else { n };
        self.at(self.timer_origin.add(Dec::int(frame).divi(60)), P_CLOCK, E::Due(k, n));
    }

    fn notify(&mut self, topic: Topic, who: Who, ev: &Ev, n: Note) {
        let c = self.c;
        let list = match who {
            Who::M(i) if topic.owned() => &c.by_owner[i * NTOPIC + topic as usize],
            _ if topic.owned() => return,
            _ => &c.by_topic[topic as usize],
        };
        for &k in list {
            let (owner, ..) = c.listeners[k];
            let l = c.listener(k);
            let g = &l.g;
            let same = who == Who::M(owner);
            if self.active[k] || n.link.is_some_and(|x| x != k) {
                continue;
            }
            if l.revive {
                if !self.m[owner].hp.is_zero() || self.present(owner) {
                    continue;
                }
            } else if !self.present(owner) {
                continue;
            }
            if g.limit.is_some_and(|x| self.used[k] >= x) {
                continue;
            }
            match topic {
                Topic::OtherAllyActivateActionSkill => {
                    if same || !(if n.value.int() == 20 { g.action_skill } else { g.chain_skill }) {
                        continue;
                    }
                }
                Topic::ReceiveBuffFromOtherAlly => {
                    let code = n.code.expect("buff code");
                    let f = c.flags[code];
                    if !same || n.origin.is_none_or(|o| o == owner) || code < 2 || f.debuff || f.unique {
                        continue;
                    }
                }
                Topic::ReceiveBuffAlly | Topic::ReceiveBuffOtherAlly => {
                    if same && !g.include_self {
                        continue;
                    }
                }
                Topic::ActivateForceChainAssignedOnlyOnStart => {
                    let code = g.buff_type.expect("gate code");
                    if !n.roster.contains(&owner) || n.roster.iter().map(|&j| self.stk(j, code)).sum::<i64>() < g.stack_count {
                        continue;
                    }
                }
                Topic::AllyReceiveAbnormal => {
                    if g.abnormal != 0 && g.abnormal != n.value.int() {
                        continue;
                    }
                }
                Topic::DeadEnemy | Topic::ActivateForceChain | Topic::AllySpendBuff => {}
                _ if !same => continue,
                _ => {}
            }
            if g.exclude_self && same || n.value.lt(g.threshold) {
                continue;
            }
            match topic {
                Topic::ReceiveBuff
                | Topic::ReceiveBuffAlly
                | Topic::ReceiveBuffOtherAlly
                | Topic::ReceiveBuffFromOtherAlly
                | Topic::ReceiveBuffExceptAbility => {
                    let code = n.code.expect("buff code");
                    let Who::M(i) = who else { unreachable!() };
                    if g.buff_type.is_some_and(|b| b != code)
                        || n.effect.is_some_and(|e| g.exclude.contains(&e))
                        || self.stk(i, code) < g.stack_count
                    {
                        continue;
                    }
                }
                Topic::AllySpendBuff | Topic::SpendBuff => {
                    if g.specify && Some(n.value.int() as usize) != g.buff_type {
                        continue;
                    }
                }
                Topic::GiveDamage => {
                    if n.value.int() == 0 && !l.append || g.critical_only && !n.critical {
                        continue;
                    }
                }
                Topic::BelowHp => {
                    if n.value.gt(g.hp_threshold) {
                        continue;
                    }
                }
                Topic::NormalAttackCount => {
                    if g.skill_flag & n.value.int() == 0 {
                        continue;
                    }
                }
                _ => {}
            }
            if l.append && !matches!(self.m[owner].latest, 10 | 11) {
                continue;
            }
            if g.costs.iter().any(|x| self.stk(owner, x.0) < x.1) {
                continue;
            }
            self.progress[k] += 1;
            if self.progress[k] % g.every != 0 {
                continue;
            }
            let cause = n.recipient.map_or(who, Who::M);
            if l.p < 1000 {
                if !c.procs {
                    continue;
                }
                let target = cause.text(c);
                if !self.chance(c.ids[owner], l.effect, &l.tag.key_r, ev, topic.name(), target.as_str(), l.p) {
                    continue;
                }
            }
            let token = Ev::Token(topic, who, ev, cause);
            let mut targets = match &l.dst {
                Dst::Recipient => Ids::one(mid(n.recipient.expect("recipient"))),
                Dst::Assigned => {
                    let mut a = Ids::new();
                    n.roster.iter().for_each(|&j| a.push(mid(j)));
                    a
                }
                Dst::Enemy(codes) => {
                    let live = self.live;
                    live.keep(|j| codes.iter().all(|k| self.foe(j).total(*k, self.now) != 0))
                }
                Dst::Own => Ids::one(mid(owner)),
                d => {
                    let mut a = Ids::new();
                    for j in 0..c.n {
                        if self.present(j) && matches(&c.prof, owner, j, d) {
                            a.push(mid(j));
                        }
                    }
                    a
                }
            };
            if g.search == 11 {
                targets = targets
                    .by(
                        |j| {
                            let j = member(j).expect("HP order of enemies");
                            let hp = self.stats(j).hp;
                            self.m[j].hp.muli(hp)
                        },
                        |a, b| a.cmp(*b),
                    )
                    .cut(g.random);
            } else if g.search == 2 {
                if self.pat.is_some() {
                    assert!(self.now.c >= 0 || targets.is_empty(), "unsupported: enemy position before the battle");
                    assert!(targets.iter().all(|j| *j >= 0), "distance order of allies");
                    targets = targets.by(|j| self.face(j).0, fcmp);
                }
                targets = targets.cut(g.random);
            } else if g.random != 0 {
                targets = targets
                    .by(
                        |j| {
                            let target = self.logical(j);
                            self.priority(c.ids[owner], &l.tag.key_r, &token, target.as_str(), "select")
                        },
                        fcmp,
                    )
                    .cut(g.random);
            }
            if targets.is_empty() {
                continue;
            }
            self.active[k] = true;
            self.used[k] += 1;
            for &(code, cost) in &g.costs {
                self.stack(owner, code, -cost, &l.tag.key_r, &token, owner, None);
            }
            ev!(self, "subscription", c.ids[owner], "{}|{:?}|{}|{}", l.effect, self.names(&targets), cause.text(c), ev.text(c));
            for &j in targets.iter() {
                for o in &l.outs {
                    let linked = matches!(o, Out::Buff(b) if g.linked == Some(b.code));
                    self.apply_subscription(owner, l, j, o, if linked { n.amount } else { 1 }, &token);
                }
            }
            self.active[k] = false;
        }
    }
    fn apply_subscription(&mut self, i: usize, l: &'c Listener, j: Id, o: &'c Out, times: i64, ev: &Ev) {
        let c = self.c;
        match o {
            Out::Append(a) => self.queue_clip(a.delay, E::Chase(i, self.m[i].epoch, &l.tag.key_r, ev.text(c), a)),
            Out::Charge(v) => {
                if let Some(g) = member(j).and_then(|j| c.prof[j].gauge) {
                    self.charge(member(j).unwrap(), Dec::int(fdiv(g * v, 1000)), &l.tag.key_r);
                }
            }
            Out::Revive(hp, seconds) => self.revive(member(j).expect("revive target"), *hp, *seconds, ev, true),
            Out::Heal(h) => self.recover_clip(i, false, &l.tag, h, ev, member(j).expect("heal target"), true),
            Out::Buff(b) => {
                let b = Buff { v: b.v * times, ..*b };
                self.apply_buff(i, &l.tag, &b, ev, j, Some(l.effect));
            }
        }
    }
    fn received(&mut self, i: usize, code: usize, origin: Option<usize>, ev: &Ev, effect: Option<i64>, amount: i64) {
        for t in RECEIVE {
            let n = Note { code: Some(code), origin, effect, amount, ..Note::default() };
            self.notify(t, Who::M(i), ev, n);
        }
    }
    /// observed_rewards
    fn dodge_success(&mut self, i: usize, ev: &Ev) {
        let c = self.c;
        ev!(self, "dodge", c.ids[i], "{}", ev.text(c));
        for r in &c.dodge[i] {
            match r {
                Reward::Stack(code, src) => self.stack(i, *code, 1, src, ev, i, None),
                Reward::Buff(b, tag, back) => {
                    for j in 0..c.n {
                        if self.present(j) && if *back { j >= c.nf && j < c.field } else { c.prof[j].weapon == 1060 } {
                            self.apply_buff(i, tag, b, ev, mid(j), None);
                        }
                    }
                }
            }
        }
    }
    /// HP loss from a front trial or an enemy attack. The exporter refuses every other input source.
    fn incoming(&mut self, i: usize, value: Dec, ev: &Ev, charge: bool) {
        let c = self.c;
        if !self.present(i) || value.c <= 0 || self.m[i].invincible.gt(self.now) {
            return;
        }
        let fraction = value.divi(self.stats(i).hp);
        let hp = Dec::ZERO.max(self.m[i].hp.sub(fraction.muli(1000)));
        self.set_hp(i, hp, D1000);
        ev!(self, "hp_loss", c.ids[i], "{}", self.m[i].hp);
        if self.m[i].hp.is_zero() {
            self.m[i].gauge = Dec::ZERO;
            self.m[i].epoch += 1;
            self.leave(i);
            ev!(self, "death", c.ids[i], "");
            self.wake_followers();
            return;
        }
        if let (Some(g), true) = (c.prof[i].gauge, charge) {
            self.charge(i, fraction.muli(g).mul(c.damage_ratio), "damage");
        }
        if i < c.field {
            let mut w: Vec<usize> = (0..c.n).filter(|&j| self.m[j].waiter).collect();
            w.sort_by_key(|&j| c.ids[j]);
            for j in w {
                self.schedule_field(j, self.now);
                self.m[j].waiter = false;
            }
            self.wake_followers();
        }
        self.notify(Topic::ReceiveDamage, Who::M(i), ev, Note { value: Num::D(value), ..Note::default() });
        let hp = Num::D(self.m[i].hp);
        self.notify(Topic::BelowHp, Who::M(i), ev, Note { value: hp, ..Note::default() });
    }
    fn leave(&mut self, i: usize) {
        self.m[i].latest = 0;
        if !self.outlives(i) {
            self.end_servant(i, None);
        }
        let nc = self.nc;
        let now = self.now;
        let m = &mut self.m[i];
        self.once -= m.timed.iter().filter(|t| t.once).count();
        m.timed.clear();
        self.temp[i * nc..(i + 1) * nc].fill(0);
        m.busy = now;
        m.action_until = now;
        m.tail = now;
        m.immune = Dec::ZERO;
        m.stacks = [0; NSTACK];
        for k in 0..nc {
            self.merge(i, k);
        }
        self.refresh();
        self.cursor_reset(i);
        // Tokens and action numbers go on, everything else ends with the member.
        let r = &mut self.m[i].raid;
        *r = Hurt { hunger_token: r.hunger_token, hungers: r.hungers, burn_token: r.burn_token, acts: r.acts, ..Hurt::default() };
        if self.raid.is_some() && self.member_hits {
            self.at(self.now, P_ENTRY, E::Lost);
        }
        if self.tab.is_some() && i < self.c.field {
            self.t.fallen.push((i, self.now, self.phase));
        }
    }
    /// Front and back count, not the assists. The fight ends at once.
    fn check_defeat(&mut self) {
        if !self.measure && self.m[..self.c.field].iter().all(|m| m.hp.is_zero()) {
            self.t.lost = Some(self.now);
            note!(self, "defeat", "");
            self.q.clear();
        }
    }
    fn revive(&mut self, i: usize, hp: i64, seconds: Dec, ev: &Ev, ability: bool) {
        if !self.m[i].hp.is_zero() {
            return;
        }
        let max = self.stats(i).hp;
        self.set_hp(i, Dec::int(hp.min(max)), Dec::int(max));
        self.sync_presence(i);
        self.m[i].invincible = self.now.add(seconds);
        self.cursor_choose(i);
        ev!(self, "revive", self.c.ids[i], "");
        if ability {
            self.notify(Topic::Revived, Who::M(i), ev, Note::default());
        }
    }

    // ---- equipment pursuit (gear_runtime.chase) ------------------------------------------------

    fn chase(&mut self, i: usize, epoch: u32, key: &str, ev: &str, a: &Append) {
        let c = self.c;
        if self.m[i].epoch != epoch || !self.present(i) {
            return;
        }
        // An extra hit looks for its own target: a hit check, not a choice.
        let ids = self.in_reach_of_hits();
        let ids = self.struck_by(ids, i);
        if ids.is_empty() {
            return;
        }
        let event = Ev::Text(ev);
        let targets = match a.order {
            10004 => ids
                .by(
                    |j| {
                        let k = self.key(j);
                        self.priority(c.ids[i], key, &event, &*k, "select")
                    },
                    fcmp,
                )
                .cut(a.count),
            10005 => ids.by(|j| -self.foe(j).hp, fcmp).cut(a.count),
            _ if self.pat.is_some() => {
                let near = self.ranked(ids, Order::Distance, i);
                if a.width != 0.0 {
                    let (x, z) = self.point(near[0]);
                    ids.keep(|j| {
                        let (p, s) = (self.point(j), self.size(j));
                        (p.0 - x).abs() <= (a.width + s.0) / 2.0 && (p.1 - z).abs() <= (a.depth + s.1) / 2.0
                    })
                } else {
                    near.cut(a.count)
                }
            }
            _ => ids.cut(if a.width != 0.0 { c.area_count } else { a.count }),
        };
        for &j in targets.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let bonus = self.bonus(i, j, 99);
            let (defense, void) = self.guarded(j);
            let bucket = 1.0 + bonus as f64 / 1000.0 + void as f64 / 1000.0 - self.cut(j);
            let target = self.key(j);
            let roll = self.roll(c.ids[i], key, &event, &target, "roll");
            let atk = self.attack_stat(i);
            let (weak, element) = self.matchup(i, j, self.v(i, ix(202)) - self.v(i, ix(203)));
            let value = damage(atk, defense, a.rate, 1.0, weak, bucket, roll, element);
            ev!(self, "gear_hit", c.ids[i], "{target}|{value}|{}", F(a.rate));
            self.credit_clip(j, value, Some(i), Some(&Ev::Gear(key, ev, &target)));
        }
    }

    // ---- summons.py ----------------------------------------------------------------------------

    fn summon_clip(&mut self, x: &Cast, op: &'c Op, s: &'c SummonSpec) {
        let c = self.c;
        let i = x.actor;
        if s.mirror && !c.common.foes.statue || !self.present(i) || self.m[i].epoch != x.epoch {
            return;
        }
        self.end_servant(i, None);
        let id = (i, op.tag.id);
        let at = match self.spawn_no.iter().position(|x| x.0 == id) {
            Some(k) => k,
            None => {
                self.spawn_no.push((id, 0));
                self.spawn_no.len() - 1
            }
        };
        let n = self.spawn_no[at].1;
        self.spawn_no[at].1 += 1;
        self.uid += 1;
        let text: Rc<str> = format!("({}, {}, {n})", c.ids[i], op.tag.owner_r).into();
        let end = self.now.add(s.life);
        // The cannon stands where the caster stood, 2 m further on. An assist has no place: before the boss, as without the rule.
        let site = if (c.common.aim.flight && s.shot.is_some() || c.common.aim.servants && s.mirror) && self.pat.is_some() {
            x.place.get().or_else(|| c.caster[i].is_some().then(|| self.own_place(i))).map(|p| if s.mirror { p } else { (p.0 + s.off.0, p.1 + s.off.1) })
        } else {
            None
        };
        let serial = Rc::new(Serial { uid: self.uid, text: text.clone(), spec: s, end, site, place: x.point.map(|p| (p.0 + s.off.0 + s.aim.0, p.1 + s.off.1 + s.aim.1)) });
        self.m[i].servant = Some(serial.clone());
        self.m[i].cur.summoned = true;
        self.cursor_choose(i);
        let p = x.point.unwrap_or_else(|| Self::positions(i));
        let pos = (p.0 + s.off.0, p.1 + s.off.1);
        ev!(self, "servant", c.ids[i], "{text}|{end}|{}|{}|{}", s.ratio, F(pos.0), F(pos.1));
        self.notify(Topic::ServantSummonExist, Who::M(i), &Ev::Text(&text), Note::default());
        self.at(end, P_END, E::ServantEnd(i, serial.uid));
        if let Some(h) = &s.hits {
            self.at(self.now.add(h.1), P_CLIP, E::ServantHit(i, serial, 0));
        } else if s.mirror {
            self.at(self.now.add(c.prof[i].plan.interval.expect("interval")), P_CLIP, E::StatueStart(i, serial, 0));
        } else if let Some(h) = &s.shot {
            self.at(self.now.add(h.0), P_CLIP, E::ServantFire(i, serial, pos, 0));
        }
    }
    /// Cannon and plant stay for their time when their caster falls, the statue goes.
    fn outlives(&self, i: usize) -> bool {
        self.c.common.aim.servants && self.m[i].servant.as_ref().is_some_and(|s| !s.spec.mirror)
    }
    fn serves(&self, i: usize, s: &Serial) -> bool {
        self.m[i].servant.as_ref().is_some_and(|x| x.uid == s.uid) && (self.present(i) || self.outlives(i))
    }
    fn servant_fire(&mut self, i: usize, s: Rc<Serial<'c>>, mut pos: (f64, f64), shot: i64) {
        if !self.serves(i, &s) {
            return;
        }
        let (_, step, speed, delay, _) = s.spec.shot.as_ref().unwrap();
        if self.pat.is_some() {
            pos = s.site.unwrap_or((self.face(0).0 - 4.0 + s.spec.off.0, pos.1));
        }
        let ids = self.reached(&self.c.ctx.scan, pos);
        let touch = self.c.common.aim.flight && self.pat.is_some();
        let ids = if touch { ids.keep(|j| !self.in_the_air(j)) } else { ids };
        if !ids.is_empty() {
            let near = touch.then(|| self.ranked(ids, Order::Near, i)[0]);
            if touch {
                pos.0 += MUZZLE;
            }
            let far = |s: &mut Self, j: Id| {
                let p = s.point(j);
                hypot(p.0 - pos.0, p.1 - pos.1)
            };
            let j = near.unwrap_or_else(|| ids.by(|j| far(self, j), fcmp)[0]);
            let start = self.now.add(*delay);
            let arrival = start.add(Dec::of_f64(far(self, j)).div(*speed));
            ev!(self, "servant_fire", self.c.ids[i], "{shot}|{}|{arrival}", self.foe(j).key);
            let dest = self.point(j);
            let x = Cannon { i, serial: s.clone(), shot, pos, dest, start, arrival, tick: 0, seen: vec![] };
            self.at(start, P_CLIP, E::Cannon(Box::new(x)));
        }
        let next = self.now.add(*step);
        if next.lt(s.end) {
            self.at(next, P_CLIP, E::ServantFire(i, s, pos, shot + 1));
        }
    }
    /// Enemies inside a servant box.
    fn reached(&mut self, h: &[f64; 4], origin: (f64, f64)) -> Ids {
        let ids = self.in_reach_of_hits(); // a hit check, not a choice
        ids.keep(|j| {
            let size = if self.pat.is_some() { self.size(j) } else { (1.0, 1.0) };
            intersects(h, origin, self.point(j), size)
        })
    }
    fn cannon_tick(&mut self, mut x: Box<Cannon<'c>>) {
        let c = self.c;
        let i = x.i;
        let span = x.arrival.sub(x.start);
        let part = if x.arrival.gt(x.start) { self.now.sub(x.start).div(span).f64() } else { 1.0 };
        let point = (x.pos.0 + (x.dest.0 - x.pos.0) * part, x.pos.1 + (x.dest.1 - x.pos.1) * part);
        // HitChangeStateClip: the first frame that touches somebody strikes all who are in the box, and the ball is gone.
        let once = c.common.aim.flight;
        for &j in self.reached(&c.ctx.impact, point).iter() {
            let e = self.foe(j);
            if x.seen.contains(&e.uid) || e.flags & 1 != 0 || once && self.pat.is_some() && self.in_the_air(j) {
                continue;
            }
            x.seen.push(e.uid);
            let key = self.key(j);
            let ev = Ev::Shot(&x.serial.text, x.shot);
            let s = x.serial.spec;
            let atk = fdiv(self.party[i][0] * s.ratio, 1000);
            let (defense, void) = self.guarded(j);
            let roll = self.roll(c.ids[i], CANNON_SRC, &ev, &key, "damage");
            let bucket = 1.0 + void as f64 / 1000.0 - self.cut(j) - self.servant_cut(j);
            let (weak, element) = self.matchup(i, j, 0);
            let value = damage(atk, defense, s.shot.as_ref().unwrap().4 / 100.0, 1.0, weak, bucket, roll, element);
            ev!(self, "servant_hit", c.ids[i], "{key}|{value}");
            self.credit_clip(j, value, Some(i), Some(&ev));
        }
        if self.now.lt(x.start.addi(5).min(x.arrival)) && !(once && !x.seen.is_empty()) {
            x.tick += 1;
            let next = x.start.add(Dec::int(x.tick).divi(60)).min(x.arrival);
            self.at(next, P_CLIP, E::Cannon(x));
        } else {
            ev!(self, "projectile_end", c.ids[i], "{}|{}", x.shot, x.seen.len());
        }
    }
    fn end_servant(&mut self, i: usize, uid: Option<u32>) {
        let c = self.c;
        if self.m[i].servant.is_none() || uid.is_some_and(|u| self.m[i].servant.as_ref().unwrap().uid != u) {
            return;
        }
        let s = self.m[i].servant.take().unwrap();
        self.m[i].cur.summoned = false;
        self.cursor_choose(i);
        for &k in &c.by_owner[i * NTOPIC + Topic::ServantSummonExist as usize] {
            let own = c.listener(k).tag.id;
            let gone: Vec<(TKey, Dec)> =
                self.m[i].timed.iter().filter(|t| t.k.actor == i && t.k.own == own).map(|t| (t.k, t.end)).collect();
            for (k, end) in gone {
                self.clear_clip(k, end);
            }
        }
        ev!(self, "servant_end", c.ids[i], "{}", s.text);
        if uid.is_some() && self.auto && c.prof[i].gauge.is_some() && self.present(i) {
            self.check_ready(i);
        }
    }
    fn servant_attack(&mut self, i: usize, s: Rc<Serial<'c>>, shot: i64) {
        if !self.serves(i, &s) {
            return;
        }
        let c = self.c;
        let (owner, _, step, rate) = s.spec.hits.as_ref().unwrap();
        let ratio = s.spec.ratio;
        let p = &c.prof[i];
        let atk = fdiv(self.party[i][0] * ratio, 1000);
        let ev = Ev::Shot(&s.text, shot);
        // servants: the plant never strikes critically.
        let crit = c.procs && !c.common.aim.servants && self.crit(i, &s.text, shot, fdiv((p.crit + c.gear[i].1) * ratio, 1000));
        let mult = if crit { fdiv(p.crit_damage * ratio, 1000) as f64 / 1000.0 } else { 1.0 };
        let ids = match (c.common.aim.plant.as_ref().filter(|_| self.pat.is_some()), s.place) {
            (Some(h), Some(p)) => self.reached(h, p),
            _ => self.in_reach_of_hits(),
        };
        for &j in ids.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let (defense, void) = self.guarded(j);
            let bucket = 1.0 + void as f64 / 1000.0 - self.cut(j) - self.servant_cut(j);
            let key = self.key(j);
            let roll = self.roll(c.ids[i], owner, &ev, &key, "damage");
            let (weak, element) = self.matchup(i, j, 0);
            let value = damage(atk, defense, rate / 100.0, mult, weak, bucket, roll, element);
            ev!(self, "servant_hit", c.ids[i], "{}|{value}", self.foe(j).key);
            self.credit_clip(j, value, Some(i), Some(&ev));
        }
        let next = self.now.add(*step);
        if next.lt(s.end) {
            self.at(next, P_CLIP, E::ServantHit(i, s.clone(), shot + 1));
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn it(t: Dec, p: i32, n: u32) -> It {
        It { f: t.approx(), p, n, k: n, t }
    }

    /// sum() of Python 3.12.
    #[test]
    fn float_sum() {
        assert_eq!(fsum([0.6 * 6.0, 0.6 * 4.0, 0.5 * 7.3, 0.75 * 4.0, 0.1]).to_bits(), 12.75f64.to_bits());
        assert_eq!(fsum([0.1; 10]), 1.0);
        assert_eq!(fsum([1e16, 1.0, -1e16]), 1.0);
        assert_eq!(fsum([]), 0.0);
    }

    /// Own buffs, blessing and damage cuts of an enemy.
    #[test]
    fn enemy_own_numbers() {
        let mut e = foe();
        assert_eq!(e.at(300, Dec::ZERO), (35, 0));
        e.mods.push((ix(52), 300));
        assert_eq!((e.total(ix(52), Dec::ZERO), e.total(ix(54), Dec::ZERO)), (300, 0));
    }

    /// Python heap order: exact time, then priority, then insertion.
    #[test]
    fn queue_order() {
        let third = Dec::int(1).div(Dec::int(3));
        let step = Dec::new(1, -28);
        let mut q = BinaryHeap::new();
        let rows = [
            it(third.add(step), P_SYNC, 1),
            it(third, P_ENTRY, 2),
            it(third, P_CLIP, 3),
            it(third, P_CLIP, 4),
            it(third, P_END, 5),
            it(Dec::int(2), P_SYNC, 6),
            it(third.sub(step), P_ENTRY, 7),
            it(Dec::new(20, -1), P_SYNC, 8),
            it(Dec::ZERO, P_ENTRY, 9),
        ];
        q.extend(rows);
        let order: Vec<u32> = std::iter::from_fn(|| q.pop().map(|x| x.n)).collect();
        assert_eq!(order, [9, 7, 5, 3, 4, 2, 1, 6, 8]);
    }

    fn foe() -> Foe {
        Foe {
            uid: 1, key: "x".into(), ep: [0; 6], acc: [0; 7], flags: 0, until: [Dec::ZERO; 7], any_until: false, fire: 0,
            base: 27, blessed: (Dec::ZERO, 0), mods: vec![],
            debs: vec![], spans: vec![], hp: 1.0, hp_max: 1.0,
            body: Body { b: [1.0; 3], attack: [0.0; 5] }, enemy: 0, loc: (0.0, 0.0, 0.0), acts: 0, repeats: 0, jams: 0, pt: (NEVER, (0.0, 0.0)),
            grade: 0, intro: false, entered: false, fresh: false, aim: None, stroll: None, rest: Dec::ZERO, rests: 0, flight: None, scorch: 0, crumbles: 0, holds: 0, petrified: None, heat: vec![], struck: None,
        }
    }

    /// REVIEW_DEATH_KO.md, section 7: 혜성 with 171,000 left in line 1, a chain of 417,939. tools/late_case.py writes the
    /// inputs and names their folder; without it there is nothing to test.
    #[test]
    fn a_chain_beyond_the_first_line() {
        use crate::val::decode;
        let Ok(folder) = std::env::var("ABYSS_LATE_CASE") else { return };
        let bytes = |name: &str| std::fs::read(format!("{folder}/{name}")).unwrap();
        let ctx = std::sync::Arc::new(Ctx::new(&decode(&bytes("context")).unwrap()).unwrap());
        let count: usize = String::from_utf8(bytes("count")).unwrap().parse().unwrap();
        for (mode, line, dealt) in [("full", 380_800, 171_000), ("carry", 380_800 - 246_939, 417_939), ("minions", 380_800 - 217_939, 171_000 + 217_939)] {
            let members =
                (0..count).map(|k| std::sync::Arc::new(Profile::new(&ctx, &decode(&bytes(&format!("member{k}"))).unwrap()).unwrap())).collect();
            let card = Card::new(ctx.clone(), members, &decode(&bytes(mode)).unwrap()).unwrap();
            let tab = card.tab.as_ref().unwrap();
            assert_eq!(tab.line, 380_800);
            let mut s = Sim::new(&card, Some(tab.index), false, 1, false, 0);
            s.phase = 1;
            s.t.barrier = 0;
            s.foe_mut(0).hp = 171_000.0;
            let old = s.t.dealt;
            s.local = Some(BinaryHeap::new());
            for v in [100_000, 100_000, 217_939] {
                s.credit_clip(0, v, None, None);
            }
            if mode != "minions" {
                assert_eq!((s.phase, s.foe(0).hp), (1, 0.0), "{mode}: the line stands while the chain runs");
            }
            s.local = None;
            s.settle();
            assert_eq!((s.phase, s.foe(0).hp, s.t.dealt - old), (2, line as f64, dealt), "{mode}");

            // a hit that leaves exactly 0: in a chain the minion stands, outside it falls at once
            let mut s = Sim::new(&card, Some(tab.index), false, 1, false, 0);
            s.begin(1);
            assert_eq!(s.adds.len(), 12);
            let (a, b) = (s.adds[0].0, s.adds[1].0);
            s.foe_mut(a).hp = 100.0;
            s.foe_mut(b).hp = 100.0;
            s.local = Some(BinaryHeap::new());
            s.credit_clip(a, 100, None, None);
            assert_eq!((s.adds.len(), s.foe(a).hp), (12, 0.0), "{mode}");
            s.local = None;
            s.credit_clip(b, 100, None, None);
            assert_eq!(s.adds.len(), 11, "{mode}");
            s.settle();
            assert_eq!(s.adds.len(), 10, "{mode}");
        }
    }

    #[test]
    fn enemy_defence_window() {
        let mut e = foe();
        let t = Dec::int;
        assert!(e.add(false, 300, t(0), t(10), false) && e.add(false, 200, t(5), t(15), true));
        assert_eq!([e.at(0, t(4)).0, e.at(0, t(5)).0, e.at(0, t(10)).0, e.at(0, t(15)).0], [18, 13, 21, 27]);
        assert!(e.add(true, 500, t(0), t(10), false) && !e.add(true, 400, t(1), t(20), false));
        assert!(e.add(true, 600, t(2), t(3), false));
        assert_eq!([e.at(0, t(1)).1, e.at(0, t(2)).1, e.at(0, t(3)).1], [500, 600, 0]);
        e.cleanse(t(1));
        assert_eq!(e.at(0, t(1)), (27, 0));
    }

    #[test]
    fn enemy_debuff_policy() {
        let t = Dec::int;
        let mut e = foe();
        let deb = |code, v, end, higher| Deb { code, v, end: t(end), token: 0, higher };
        e.debs = vec![deb(1, 30, 5, true), deb(1, 50, 9, true), deb(1, 40, 20, true), deb(2, 30, 5, false), deb(2, 50, 9, false)];
        assert_eq!([e.total(1, t(0)), e.total(1, t(9)), e.total(1, t(20))], [50, 40, 0]);
        assert_eq!([e.total(2, t(0)), e.total(2, t(5)), e.total(2, t(9))], [80, 50, 0]);
    }

    /// 202 raises and 203 lowers the weak-element factor. An ordinary hit ignores both.
    #[test]
    fn weak_factor() {
        assert_eq!(weak_factor_of(true, 100 - 40), 1.1 + 60.0 / 1000.0);
        assert_eq!(weak_factor_of(false, 60), 1.0);
    }

    #[test]
    fn key_text() {
        let mut x = Cast::plain(0);
        x.attempt = 4;
        let mut s = String::new();
        Ev::Clip(&x, "'a/b'").w(&mut s);
        assert_eq!(s, "(4, (), 'a/b')");
        (x.mode, x.lane) = (30, 1);
        s.clear();
        Ev::Clip(&x, "'a/b'").w(&mut s);
        assert_eq!(s, "(30, 'back', 4, (), 'a/b')");
    }
}
