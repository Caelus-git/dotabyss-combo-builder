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
    pub trace: Option<Box<(Vec<String>, Vec<String>)>>,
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
    debs: Vec<Deb>,
    spans: Vec<Span>,
    hp: f64,
    hp_max: f64,
    body: Body,
    enemy: i64,
    loc: (f64, f64, f64),
    /// Attacks started, for the keys of an add's draws, and repeats in a row.
    acts: i64,
    repeats: i64,
    pt: (u32, (f64, f64)),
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
    place: Option<(f64, f64)>,
    epoch: u32,
    mode: u8,
    lane: u8,
    /// STACKS, then code 170
    snapshot: [i64; NSTACK + 1],
    spent: Vec<(usize, i64, bool)>,
    done: Rc<Done>,
}
impl Cast {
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
            place: None,
            epoch: 0,
            mode: 0,
            lane: 2,
            snapshot: [0; NSTACK + 1],
            spent: vec![],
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
    Create(Rc<str>, u8, Vec<i64>),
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
}
const DIRECT: u8 = 0;
const SKILL: u8 = 1;
const WITHDRAWAL: u8 = 2;
const NIGHTMARE: u8 = 3;
const SUMMON_KIND: [&str; 4] = ["direct", "skill", "withdrawal", "nightmare"];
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
    AddBlow(Id, u32, i64, usize),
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

const P_SYNC: i32 = -8;
const P_ASSAULT: i32 = -4;
const P_END: i32 = 0;
const P_PHASE: i32 = 2;
const P_CLOCK: i32 = 4;
const P_AUTO: i32 = 8;
const P_READY: i32 = 10;
const P_NORMAL: i32 = 12;
const P_CLIP: i32 = 16;
const P_FINISH: i32 = 20;
const P_LATE: i32 = 396;
const P_ENTRY: i32 = 404;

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

pub struct Outcome {
    /// Weighted over the end window, and the plain sum up to the length of the fight.
    pub boss: (i64, i64),
    pub total: (i64, i64),
    pub recv: Vec<i64>,
    pub points: Vec<i64>,
    pub coeff: Vec<f64>,
    pub presses: Vec<(i64, Vec<i64>)>,
    pub overlap: f64,
    pub trace: Option<Box<(Vec<String>, Vec<String>)>>,
}

/// combat.damage
#[allow(clippy::too_many_arguments)]
fn damage(atk: i64, defense: i64, coef: f64, crit: f64, weak: f64, bucket: f64, content: f64) -> i64 {
    (atk.max(1) as f64 / (defense.max(1) as f64).sqrt() * coef * crit * weak * bucket.max(0.0) * content.max(0.0)).floor() as i64
}
/// combat.damage on a member. A halved DEF stays a float.
fn enemy_damage(atk: i64, defense: f64, rate: i64, bucket: f64, content: f64) -> i64 {
    (atk.max(1) as f64 / defense.max(1.0).sqrt() * (rate as f64 / 1000.0) * bucket.max(0.0) * content.max(0.0)).floor() as i64
}
fn weak_factor_of(weak: &[bool], j: Id, bonus: i64) -> f64 {
    if !weak.is_empty() && weak[j as usize] { 1.1 + bonus as f64 / 1000.0 } else { 1.0 }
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
        live.fold(0, |a, d| if d.higher { a.max(d.v) } else { a + d.v })
    }
    fn rejection(&self, t: Dec) -> i64 {
        (self.total(ix(200), t) - self.total(ix(201), t) + 50 * self.fire.min(10)).clamp(0, 1000)
    }
    /// crystal.Enemy.at -> raw defence, void per mille
    fn at(&self, base: i64, t: Dec) -> (i64, i64) {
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
        (fdiv(base * (1000 - down), 1000).max(0), void)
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

    pub fn new(c: &'c Card, pattern: Option<usize>, hold: bool, seed: i64, trace: bool) -> Sim<'c> {
        assert!(c.patterned == pattern.is_some(), "card and pattern");
        let pat = pattern.map(|p| &c.ctx.patterns[p]);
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
        };
        let mut s = Sim {
            c,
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
            faith: 0,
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
            trace: trace.then(Default::default),
        };
        for i in 0..if c.follow { c.field } else { 0 } {
            if c.prof[i].plan.healer {
                let x = s.priority(c.ids[i], "'follow'", &Ev::Text("'interval'"), c.ids[i], "select");
                s.m[i].every = Some(Dec::int(800 + (401.0 * x) as i64).divi(1000));
            }
        }
        // Measuring changes nothing in the fight, so only a trace runs it.
        if c.incoming.is_some() && (!s.measure || trace) {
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
            let body = c.ctx.foes[&p.instance].body;
            s.put_foe(0, format!("('{}', 'body')", p.name).into(), p.ep, c.line, body, p.instance);
            s.live = Ids::one(0);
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
        Outcome {
            boss: self.boss.close(c),
            total: self.total.close(c),
            recv: self.recv,
            points: self.points,
            coeff: self.coeff,
            presses: self.presses,
            overlap,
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
            E::AddBlow(n, uid, serial, k) => self.add_land(n, uid, serial, k),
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
        let (p, own) = (&self.c.prof[i], &self.c.party[i]);
        let b = |k: usize| self.vals[i * self.nc + k];
        let d = fdiv(own[1] * (1000 + b(ix(20)) - b(ix(21))), 1000);
        let st = &self.m[i].stacks;
        let s = Stats {
            atk: fdiv(own[0] * (1000 + b(ix(10)) - b(ix(11)) + b(ix(14))), 1000) + fdiv(d * b(ix(160)), 1000),
            defence: d,
            hp: fdiv(own[2] * (1000 + b(ix(80)) - b(ix(81))), 1000).max(1),
            crit: p.crit + b(ix(30)) - b(ix(31)),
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
                self.m[i].gauge = self.m[i].gauge.add(base.muli(1000 + eff).divi(1000));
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
        self.entered = true;
        let (now, line, cleanse) = (self.now, self.c.line, self.c.entry_cleanse);
        let f = self.foe_mut(0);
        f.hp = line;
        if cleanse {
            f.cleanse(now);
        }
        note!(self, "assault_entry", "{}", cleanse as u8);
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
            debs: vec![],
            spans: vec![],
            hp,
            hp_max: hp,
            body,
            enemy,
            loc: (0.0, 0.0, 0.0),
            acts: 0,
            repeats: 0,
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
        let a = (base + self.v(i, ix(1001)) - self.v(i, ix(1002)) + self.v(i, c[0]) - self.v(i, c[1])).max(0);
        let r = (e.ep[s - 1] + e.acc[s] + e.total(ix(1003), t) - e.total(ix(1004), t) + e.total(c[2], t) - e.total(c[3], t)).max(0);
        let p = (a - r).clamp(0, 1000);
        let key = self.key(j);
        if !self.chance(self.c.ids[i], k, src, ev, "status", &*key, p) {
            return "resisted";
        }
        if k != 101 {
            let e = self.foe_mut(j);
            e.until[s] = until;
            e.any_until = true;
            e.acc[s] += 200;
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
        self.cand_at.0 = NEVER;
        self.adds.retain(|a| a.0 != n);
        self.foes[n as usize] = None;
        self.set_live(self.live.keep(|j| j != n));
        if kill {
            self.check_clear(false);
        }
    }
    fn credit_clip(&mut self, n: Id, value: i64, actor: Option<usize>, ev: Option<&Ev>) {
        if n != 0 && self.pat.is_none() {
            self.total.add(value, self.now, self.c);
            return;
        }
        if n == 0 && self.ice != 0 {
            self.ice = (self.ice - value.div_euclid(ICE_HP)).max(0);
        }
        let e = self.foe_mut(n);
        let credited = if n != 0 { value.min(e.hp as i64) } else { value };
        e.hp -= value as f64;
        let left = e.hp;
        self.total.add(credited, self.now, self.c);
        if n != 0 {
            if left <= 0.0 {
                let victim = self.key(n);
                self.remove_add(n, true);
                let cause = Ev::Death(&victim, ev);
                if let Some(i) = actor {
                    self.notify(Topic::DestroyEnemy, Who::M(i), &cause, Note::default());
                }
                self.notify(Topic::DeadEnemy, actor.map_or(Who::None, Who::M), &cause, Note::default());
            }
        } else {
            self.boss.add(value, self.now, self.c);
            if self.phase == 1 && left <= 0.0 {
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
        }
    }

    // ---- SP46 (sp46.Patterns, spatial.Spatial, db_contract) -------------------------------------

    fn later(&mut self, delay: Dec, p: P) {
        self.at(self.now.add(delay), P_PHASE, E::Phase(self.phase, p));
    }
    fn begin(&mut self, phase: u8) {
        self.begin_pattern(phase);
        if self.raid.is_some() {
            (self.idle, self.normal_end) = (Dec::ZERO, self.now);
            self.step(false, 0);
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
                if self.trace.is_some() {
                    let word = |s: &str| word(format!("('combat/{}', ('boss', 'revelation', 0, '{s}'), 0)", self.seed).as_bytes());
                    let (a, b) = (word("PeaceMind"), word("Critical"));
                    note!(self, "revelation", "{}", if (b, "Critical") < (a, "PeaceMind") { "Critical" } else { "PeaceMind" });
                }
                self.later(d(5376, -2), P::Gospel);
            }
            _ => self.summon(2, DIRECT, Some(12), None),
        }
    }
    fn pattern_call(&mut self, p: P) {
        let c = self.c;
        let d = |c: i64, e: i32| Dec::new(c, e);
        match p {
            P::Summon(cmd, kind, r, delay) => self.summon(cmd, kind, r, delay),
            P::Create(key, kind, roster) => self.create(&key, kind, &roster),
            P::Predation => {
                if c.reactions {
                    self.satiety += 3 + self.adds.len() as i64;
                    note!(self, "predation", "{}|{}", self.adds.len(), self.satiety);
                    for (n, _) in self.adds.clone() {
                        self.remove_add(n, false);
                    }
                }
            }
            P::Hide(kind) => self.hide(kind),
            P::Wait(timeout) => {
                self.waiting = true;
                note!(self, "wait", "{}|{timeout}", self.eligible_adds().len());
                self.at(self.now.addi(timeout), P_LATE, E::Check);
                self.check_clear(false);
            }
            P::Burn => {
                self.set_fire(self.hellfire + c.burn_gain);
                note!(self, "burn", "{}", self.hellfire);
            }
            P::Resume => self.resume_boss(),
            P::Appeal(a) => {
                if c.reactions && !self.live.is_empty() {
                    self.later(d(5, 0), P::Bless(a, self.faith));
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
                note!(self, "faith", "{count}|{}", self.faith);
            }
            P::AngelSkill => self.summon(1, SKILL, Some(c.ctx.faith[self.faith]), Some(d(713, -2))),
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
            P::Pulsation => self.resonate(if c.barrier_survives { 50 } else { fdiv(self.resonance, 2) - self.resonance }),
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
                note!(self, "comet_absorb", "{}", all.len());
                for n in all {
                    self.remove_add(n, false);
                }
            }
            P::Gospel => {
                self.summon(1, SKILL, Some(12), Some(d(46667, -4)));
                self.later(d(5778, -2), P::Gospel);
            }
        }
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
        for &(_, n) in ids.iter().take(if a { 1 + level } else { usize::MAX }) {
            self.heal_enemy(n, BLESS[level]);
        }
    }
    fn heal_enemy(&mut self, n: Id, rate: i64) {
        let e = self.foe_mut(n);
        e.hp = e.hp_max.min(e.hp + divmod(e.hp_max * rate as f64, 1000.0).0);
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
        self.adds.iter().filter(|a| self.held_kind == WITHDRAWAL || a.1 == SOUL).map(|a| a.0).collect()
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
        if let Some(raid) = self.raid {
            let first = &raid.scripts[self.phase as usize - 1].0;
            self.step(false, first.iter().position(|s| matches!(s, Step::Hide)).expect("hidden step") + 1);
        }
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
        match delay {
            Some(t) => self.later(t, P::Create(key.into(), kind, roster)),
            None => self.create(&key, kind, &roster),
        }
    }
    fn create(&mut self, key: &str, kind: u8, roster: &[i64]) {
        let c = self.c;
        let pat = self.pat.expect("pattern");
        for (j, &enemy) in roster.iter().enumerate() {
            let n = (1..).find(|n| !self.adds.iter().any(|a| a.0 == *n)).unwrap();
            self.adds.push((n, enemy));
            let mut hp = c.add;
            if c.one_strong {
                hp += if j == 0 { hp / 2 * (roster.len() as i64 - 1) } else { -(hp / 2) };
            }
            let body = c.ctx.foes.get(&enemy).unwrap_or_else(|| panic!("unsupported: enemy {enemy}")).body;
            self.put_foe(n, format!("{key}, {j})").into(), pat.ep_add, hp as f64, body, enemy);
            let (x, z) = self.point(0);
            let (dx, dz) = if kind != DIRECT {
                c.ctx.summon[j]
            } else {
                let (x, z) = c.ctx.set[j];
                (x + if self.kind == GIA || self.kind == ANGEL { 10.0 } else { 0.0 } + if c.review43c { 3.0 } else { 0.0 }, z)
            };
            let t = self.nowf;
            self.foe_mut(n).loc = (x + dx, z + dz, t);
        }
        let mut live = Ids::new();
        self.adds.iter().for_each(|a| live.push(a.0));
        if self.boss_in {
            live.push(0);
        }
        self.set_live(live);
        note!(self, "spawn", "{key})|{}", roster.len());
        if self.raid.is_some() {
            let k = self.adds.len() - roster.len();
            for (n, enemy) in self.adds[k..].to_vec() {
                self.add_walk(n, enemy);
            }
        }
    }

    /// spatial.pose / point / face / candidates / ranked
    fn pose(&mut self) -> (f64, f64, bool) {
        if self.pose_at == (self.now_id, self.pose_gen) {
            return self.pose_v;
        }
        let t = self.nowf - self.move_start;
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
        let p = if self.hold_adds || e.enemy == SOUL {
            (x, z)
        } else {
            let (width, [typ, reach, depth, low, high]) = (e.body.b[2], e.body.attack);
            let speed = self.c.ctx.foes[&e.enemy].speed;
            let bx = self.pose().0;
            let stop = if typ == 1.0 {
                (if reach != 0.0 { reach } else { high }) * 0.8
            } else {
                low.max(high * 0.8)
            };
            let goal = bx - 5.5 + width / 2.0 + stop;
            let length = (x - goal).max(0.0);
            let dz = (z.abs() - depth / 2.0).max(0.0);
            let far = hypot(length, dz);
            let ratio = ((self.nowf - t).max(0.0) * speed / if far != 0.0 { far } else { 1.0 }).max(0.0).min(1.0);
            (x - length * ratio, z - (if z > 0.0 { dz } else { -dz }) * ratio)
        };
        let id = self.now_id;
        self.foe_mut(n).pt = (id, p);
        p
    }
    fn face(&mut self, n: Id) -> (f64, f64) {
        let (x, z) = self.point(n);
        (x - self.foe(n).body.b[2] / 2.0, z)
    }
    fn size(&self, n: Id) -> (f64, f64) {
        let b = &self.foe(n).body.b;
        (b[0], b[1])
    }
    /// Pattern: near the boss face. Generic stage: everything alive.
    fn candidates(&mut self) -> Ids {
        if self.pat.is_none() || self.adds.is_empty() {
            return self.live;
        }
        let stamp = (self.now_id, self.live_ver, self.pose_gen);
        if self.cand_at != stamp {
            let (x, z) = self.face(0);
            let live = self.live;
            self.cand = live.keep(|n| {
                n == 0 || {
                    let p = self.point(n);
                    hypot(p.0 - x, p.1 - z) <= 10.0
                }
            });
            self.cand_at = stamp;
        }
        self.cand
    }
    fn lane(&self, i: usize) -> f64 {
        if i < self.c.field {
            self.c.ctx.set[i].1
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
        let base = if order == Order::Distance { self.face(0).0 - 1.5 } else { 0.0 };
        ids.by(
            |n| {
                let (x, y) = self.point(n);
                let hate = 5.0 * x + 7.5 * (y - z).abs() - push(n);
                let e = self.foe(n);
                let (hp, max) = (e.hp, e.hp_max);
                match order {
                    Order::HighHp => (-hp, hate),
                    Order::LowHp => (hp, hate),
                    Order::HighRatio => (-hp / max, hate),
                    Order::LowRatio => (hp / max, hate),
                    Order::Attack => (-self.c.ctx.foes[&e.enemy].attack, hate),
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
    fn cursor_take(&mut self, i: usize) -> Option<bool> {
        let b = &self.c.prof[i].plan.branches[self.m[i].cur.active];
        if b.steps.get(self.m[i].cur.count as usize - 1).is_none_or(|s| *s == b'N') {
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

    /// run_script: one row of the boss's action list. The phase token drops it when the phase changes.
    fn step(&mut self, mut looped: bool, mut n: usize) {
        let s = &self.raid.expect("raid").scripts[self.phase as usize - 1];
        if n == if looped { s.1.len() } else { s.0.len() } {
            (looped, n) = (true, 0);
        }
        let span = match if looped { s.1[n] } else { s.0[n] } {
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
        let raid = self.raid.expect("raid");
        let every = raid.interval[self.phase as usize - 1];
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
        let serial = self.acts[a];
        self.acts[a] += 1;
        for (n, h) in self.raid.expect("raid").acts[a].hits.iter().enumerate() {
            if h.aim != Aim::Counted {
                self.later(start.add(h.t).sub(self.now), P::Blow(a, serial, n));
            }
        }
    }
    fn blow(&mut self, a: usize, serial: i64, n: usize) {
        let act = &self.raid.expect("raid").acts[a];
        let h = &act.hits[n];
        let open = format!("('enemy', {}, {serial}, {n}", act.name_r);
        match h.aim {
            Aim::Ice => self.ice += h.n,
            Aim::Own | Aim::State => {}
            Aim::Heal if self.measure => {}
            Aim::Heal => self.heal_side(h),
            _ => self.boss_hit(act, h, (a as i64, serial), &format!("('enemy', {}, {serial})", act.name_r), &open, n),
        }
    }

    /// Field members hit, in order, with the projectile's number where the event carries it.
    /// `whole`: repr of the action's event without the hit number, `open`: of the hit's event without its last bracket.
    fn group(&mut self, h: &Blow, whole: &str, open: &str, n: usize) -> Vec<(usize, Option<usize>)> {
        let c = self.c;
        let modes = c.incoming.expect("enemy ATK")[3];
        let ids: Vec<usize> = (0..c.field).filter(|&i| self.present(i)).collect();
        let name = self.raid.expect("raid").name_r.as_str();
        let resonance = if h.res { (self.resonance / 10).min(5) } else { 0 };
        let faith = if h.faith.is_some() { self.faith as i64 } else { 0 };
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
                v.sort_by(|a, b| self.m[*b].hp.cmp(self.m[*a].hp).then_with(|| self.nearer(*a, *b)));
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
                    v.push((self.priority(name, "'enemy_target'", &Ev::Text(whole), c.ids[i], "select"), i));
                }
                v.sort_by(|a, b| fcmp(&a.0, &b.0));
                let first = v.first().map(|x| x.1);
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
        (stand[i] - stand[x]).abs() <= half && (set[i].1 - set[x].1).abs() <= half
    }

    fn boss_hit(&mut self, act: &'c Act, h: &'c Blow, using: (i64, i64), whole: &str, open: &str, n: usize) {
        let raid = self.raid.expect("raid");
        let attack = self.c.incoming.expect("enemy ATK")[usize::from(self.phase > 1)];
        for (i, shot) in self.group(h, whole, open, n) {
            let text = shot.map_or_else(|| format!("{open})"), |k| format!("{open}, {k})"));
            let rate = h.rate + h.ice * self.ice + h.faith.unwrap_or(0) * self.faith as i64;
            if !self.enemy_hit(i, attack, rate, !act.normal, &act.name, using, whole, &Ev::Text(&text), raid.crit, raid.crit_damage, true) {
                continue;
            }
            if self.kind == COMET && act.normal && !self.measure {
                self.resonate(1);
            }
        }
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
        if rate == 0 {
            return true;
        }
        let id = self.c.ids[i];
        let src = format!("'{name}'");
        let st = self.stats(i);
        let (up, down) = if skill { (ix(55), ix(56)) } else { (ix(53), ix(54)) };
        let mut taken = 1000 + self.v(i, ix(51)) - self.v(i, ix(52)) + self.v(i, up) - self.v(i, down);
        if boss {
            taken += self.v(i, ix(57)) - self.v(i, ix(58));
        }
        let mut roll = if self.c.damage_roll { 0.95 + 0.1 * self.priority(src.as_str(), "'incoming'", ev, id, "damage") } else { 1.0 };
        if self.priority(src.as_str(), "'incoming'", ev, id, "crit") * 1000.0 < crit as f64 {
            roll *= crit_damage as f64 / 1000.0;
        }
        let damage = enemy_damage(attack, st.defence as f64, rate, taken.max(0) as f64 / 1000.0, roll);
        self.hurt(i, damage, name, ev, true);
        true
    }
    /// One roll and one reward per use of an attack and target, kept for every hit. `whole`: event of the use.
    fn avoids(&mut self, i: usize, name: &str, using: (i64, i64), whole: &str, ev: &Ev) -> bool {
        let bit = 1u16 << i;
        let known = self.rolled.get(&using).copied().unwrap_or_default();
        if known.0 & bit != 0 {
            return known.1 & bit != 0;
        }
        let id = self.c.ids[i];
        let dodge = self.stats(i).dodge - self.v(i, ix(71));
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
        if damage <= 0 || !self.present(i) {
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

    /// Adds walk up, then attack as long as that generation lives.
    fn add_walk(&mut self, n: Id, enemy: i64) {
        let c = self.c;
        if c.ctx.raiders.get(&enemy).is_none_or(|r| r.hits.is_empty()) {
            return;
        }
        let (x, z) = self.point(n);
        let goal = self.pose().0 - 5.5;
        let t = (hypot((x - goal).max(0.0), z) - 1.5).max(0.0) / c.ctx.foes[&enemy].speed;
        // The timer of the first attack starts when the unit is made. Shortest text, as str(round(x, 3)).
        let t = format!("{:.3}", t.max(c.ctx.raiders[&enemy].interval.f64()));
        let t = t.trim_end_matches('0');
        let t = Dec::parse(&if t.ends_with('.') { format!("{t}0") } else { t.into() }).expect("walk time");
        let uid = self.foe(n).uid;
        self.at(self.now.add(t), P_AUTO, E::AddAct(n, uid));
    }
    fn attacker(&self, n: Id, uid: u32) -> Option<&'c Raider> {
        let e = self.foes.get(n as usize)?.as_ref()?;
        (e.uid == uid).then(|| &self.c.ctx.raiders[&e.enemy])
    }
    /// An add that holds strikes only what its own attack box covers from the spawn point, one that advances has walked up.
    fn reaches(&mut self, n: Id) -> bool {
        if !self.hold_adds {
            return true;
        }
        let (x, z) = self.point(n);
        let body = &self.foe(n).body;
        let [typ, reach, depth, _, high] = body.attack;
        let gap = x - body.b[2] / 2.0 - (self.pose().0 - 5.5);
        if typ == 1.0 {
            gap <= if reach != 0.0 { reach } else { high } && z.abs() <= depth / 2.0 + 0.5
        } else {
            gap <= high
        }
    }
    fn add_attack(&mut self, n: Id, uid: u32) {
        let Some(row) = self.attacker(n, uid) else { return };
        if !self.reaches(n) {
            self.at(self.now.add(row.interval), P_AUTO, E::AddAct(n, uid));
            return;
        }
        let serial = self.foe(n).acts;
        self.foe_mut(n).acts += 1;
        for (k, h) in row.hits.iter().enumerate() {
            self.at(self.now.add(h.0), P_AUTO, E::AddBlow(n, uid, serial, k));
        }
        // UnitAttackContinuous: the chance drops by 100 per mille per success, a failure starts over.
        let key = self.key(n);
        let p = (row.combo - 100 * self.foe(n).repeats).max(0);
        let again = self.chance("'add'", "'combo'", &key, &Ev::Text(&serial.to_string()), "combo", n as i64, p);
        let e = self.foe_mut(n);
        e.repeats = if again { e.repeats + 1 } else { 0 };
        let wait = if again { REPEAT_WAIT } else { row.interval };
        self.at(self.now.add(row.length).add(wait), P_AUTO, E::AddAct(n, uid));
    }
    fn add_land(&mut self, n: Id, uid: u32, serial: i64, k: usize) {
        let c = self.c;
        let Some(row) = self.attacker(n, uid) else { return };
        let ids: Vec<usize> = (0..c.field).filter(|&i| self.present(i)).collect();
        if ids.is_empty() {
            return;
        }
        let whole = format!("('add', {}, {serial})", self.key(n));
        let text = format!("{}, {k})", &whole[..whole.len() - 1]);
        let ev = Ev::Text(&text);
        let i = match row.who {
            Reach::Far => ids.into_iter().max_by(|&a, &b| fcmp(&c.stand[a], &c.stand[b]).then_with(|| c.ids[a].cmp(&c.ids[b]))).unwrap(),
            Reach::Random => {
                let mut v = vec![];
                for i in ids {
                    v.push((self.priority("'add'", "'enemy_target'", &ev, c.ids[i], "select"), i));
                }
                v.into_iter().min_by(|a, b| fcmp(&a.0, &b.0)).unwrap().1
            }
            Reach::Near => {
                let z = self.point(n).1;
                let far = |i: usize| 5.0 * c.stand[i] + 7.5 * (self.lane(i) - z).abs();
                let order = |a: usize, b: usize| (a >= c.nf).cmp(&(b >= c.nf)).then_with(|| fcmp(&far(a), &far(b)));
                ids.into_iter().min_by(|&a, &b| order(a, b).then_with(|| c.ids[a].cmp(&c.ids[b]))).unwrap()
            }
        };
        let attack = c.incoming.expect("enemy ATK")[2];
        self.enemy_hit(i, attack, row.hits[k].1, false, "잡몹 평타", (-1 - uid as i64, serial), &whole, &ev, row.crit, row.crit_damage, false);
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
    fn begin_actions(&mut self) {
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
        let targets = self.cast_targets(i);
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
        let cast = Rc::new(Cast {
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
        let value = base.muli((1000 + eff).max(0)).divi(1000);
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
        let c = self.c;
        let t = &op.tgt;
        let mut ids = match t.mode {
            1 => return self.retain(&x.hits),
            3 => return self.retain(&x.targets),
            4 => return Ids::new(),
            2 => self.retain(&x.hits),
            _ if t.side == 3 => return Ids::one(mid(x.actor)),
            _ if t.side == 1 => self.candidates(),
            _ => {
                let mut a = Ids::new();
                (0..c.n).for_each(|i| a.push(mid(i)));
                a
            }
        };
        if ids.is_empty() {
            return ids;
        }
        if ids[0] < 0 {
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
            if let Do::Check(own) = &op.what {
                if self.pat.is_none() {
                    if let (false, Some((h, anchor)), false) = (c.boss1, own, ids.is_empty()) {
                        if h[0] != 2.0 {
                            let p = self.point(ids[0]);
                            let origin = x.point.unwrap_or(if *anchor { p } else { (p.0 - h[1].max(0.5), 0.0) });
                            ids = ids.keep(|j| intersects(h, origin, self.point(j), (1.0, 1.0)));
                        }
                    }
                } else {
                    let k = match x.mode {
                        20 => 2,
                        30 => 3,
                        _ => usize::from(x.special),
                    };
                    let (rule, reach) = &c.prof[x.actor].rules[k];
                    if let (Some((h, _)), false) = (rule, ids.is_empty()) {
                        let origin = match (x.point, x.place) {
                            (Some(p), _) => p,
                            (None, Some(p)) => self.box_origin(x, p),
                            (None, None) => {
                                let mut face = f64::INFINITY;
                                for &j in ids.iter() {
                                    face = face.min(self.face(j).0);
                                }
                                let back = x.actor >= c.nf && x.actor < c.field;
                                let gap = 0.8 * (reach * if back { 2.0 } else { 1.0 }).min((h[1] + h[2] * 0.5).max(0.5));
                                (face - gap, self.lane(x.actor))
                            }
                        };
                        ids = ids.keep(|j| intersects(h, origin, self.point(j), self.size(j)));
                    }
                }
            }
            if self.pat.is_some() && t.order != Order::Random {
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
        let Do::Fire { delay, time, amount, missing, count, spacing } = &op.what else { unreachable!() };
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
        let stamp = j.map_or(vec![], |j| self.stamp(&[j]));
        let dest = j.map_or_else(|| missing.as_ref().unwrap().2.to_string(), |j| self.logical(j));
        let mut end_x = point.0;
        for shot in 0..*count {
            end_x += (shot as f64 - (count - 1) as f64 / 2.0) * spacing;
            let travel =
                if *time { *amount } else { Dec::of_f64(hypot(end_x - start.0, point.1 - start.1)).div(*amount) };
            let mut parent = String::with_capacity(x.parent.len() + op.tag.owner_r.len() + dest.len() + 12);
            if x.parent.len() == 2 {
                parent.push('(');
            } else {
                parent.push_str(&x.parent[..x.parent.len() - 1]);
                parent.push_str(", ");
            }
            parent.push_str(&op.tag.owner_r);
            parent.push_str(", ");
            if *count == 1 {
                parent.push_str(&dest);
            } else {
                parent.push('(');
                parent.push_str(&dest);
                parent.push_str(", ");
                shot.w(&mut parent);
                parent.push(')');
            }
            parent.push(')');
            let flight = Rc::new(Cast {
                targets: RefCell::new(stamp.clone()),
                hits: RefCell::new(stamp.clone()),
                parent: parent.into(),
                point: Some((end_x, point.1)),
                done: x.done.clone(),
                spent: x.spent.clone(),
                ..**x
            });
            ev!(self, "fire", c.ids[i], "{}|{dest}|{}|{shot}", op.tag.owner, self.now.add(*delay).add(travel));
            for child in &op.kids {
                x.done.pending.set(x.done.pending.get() + 1);
                self.queue_clip(delay.add(travel).add(child.off), E::Land(flight.clone(), child));
            }
        }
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
        let mut b = self.v(i, ix(41)) - self.v(i, ix(42)) - self.v(i, ix(43)) - e.total(ix(52), now);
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
    /// Factor of a weak-element hit. bonus per mille.
    fn weak(&self, j: Id, bonus: i64) -> f64 {
        weak_factor_of(&self.c.weak, j, bonus)
    }
    fn deal_clip(&mut self, x: &Rc<Cast>, op: &'c Op, ev: &Ev, j: Id, split: Option<f64>) {
        let c = self.c;
        let i = x.actor;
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
        let (defense, void) = self.foe(j).at(c.defense, self.now);
        let crit = if x.critical { self.stats(i).crit_damage as f64 / 1000.0 } else { 1.0 };
        let key = self.key(j);
        let roll = self.roll(c.ids[i], &op.tag.key_r, ev, &key, "damage");
        let weak = self.weak(j, self.v(i, ix(202)) - self.v(i, ix(203)));
        let bucket = 1.0 + bonus as f64 / 1000.0 + void as f64 / 1000.0;
        let atk = self.attack_stat(i);
        let value = damage(atk, defense, rate, crit, weak, bucket, roll);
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
                let power = fdiv(
                    (c.party[i][0] + self.v(i, ix(12)) - self.v(i, ix(13))) * (1000 + self.v(i, ix(110)) - self.v(i, ix(111))),
                    1000,
                )
                .max(1) as f64;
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
        let Some(m) = member(j) else {
            if c.flags[b.code].strategy == 0 || b.dur.is_zero() {
                return; // reported as an issue by the reference
            }
            let (r, _) = self.debuff(j, b.code, b.v, b.dur, c.ids[i], &tag.key_r, ev, false);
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
        }
        let mut snapshot = [0; NSTACK + 1];
        snapshot[..NSTACK].copy_from_slice(&self.m[i].stacks);
        snapshot[NSTACK] = self.v(i, ix(170));
        let mut spent: Vec<(usize, i64, bool)> = vec![];
        for &(k, n) in &plan.costs {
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
            ..Cast::plain(i)
        };
        let mut ids = match &plan.search {
            Some(op) => self.choose_targets(&x, op, &ev),
            None => {
                let ids = self.candidates();
                if self.pat.is_some() { self.ranked(ids, Order::Hate, i) } else { ids }.cut(1)
            }
        };
        let mut moved = String::new();
        if self.pat.is_some() && c.place[usize::from(kind == 30)] {
            let (place, target) = self.cast_place(i, kind, &ids);
            x.place = place;
            if let Some(j) = target {
                ids = Ids::one(j);
            }
            if self.trace.is_some() {
                let place = place.map_or(String::new(), |p| format!("{} {}", F(p.0), F(p.1)));
                moved = format!("|{place}|{}", target.map_or("None".into(), |j| j.to_string()));
            }
        }
        *x.targets.borrow_mut() = self.stamp(&ids);
        let x = Rc::new(x);
        ev!(self, action, id, "{attempt}|{}|{:?}|{}|{}{}", LANE[lane as usize], self.names(&ids), self.anim, plan.context, moved);
        if kind == 20 {
            self.reset_combo(i);
            let until = self.now.add(plan.prep).add(plan.body);
            self.m[i].action_until = until;
            self.m[i].busy = until.add(c.prof[i].plan.wait);
        }
        for op in &plan.roots {
            self.queue_clip(plan.prep.add(op.off), E::Clip(x.clone(), op));
        }
        self.queue_clip(plan.prep.add(plan.body), E::SkillEnd(x));
    }
    /// fc_place.py. Where the caster stands, and the enemy it jumps to instead of its targets.
    fn cast_place(&mut self, i: usize, kind: u8, ids: &[Id]) -> (Option<(f64, f64)>, Option<Id>) {
        let c = self.c;
        let Some(who) = &c.caster[i] else { return (None, None) };
        let Some(rule) = &who.range[usize::from(kind == 30)] else { return (None, None) };
        let own = (self.face(0).0 - who.stand, self.lane(i));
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
        // The last enemy of the list, not the nearest one.
        let last = self.adds.iter().rev().map(|a| a.0).find(|&j| self.live.contains(&j) && self.foe(j).flags & 1 == 0);
        let Some(j) = last.or_else(|| self.live.contains(&0).then_some(0)) else { return (Some(own), None) };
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
    fn box_origin(&mut self, x: &Cast, place: (f64, f64)) -> (f64, f64) {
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
            self.mana_delta(v, who, src);
        } else if self.mana.lt(D10) {
            self.at(self.now.add(self.c.orb_delay), P_CLOCK, E::Orb(v, who, src));
        } else {
            ev!(self, "orb_blocked", who, "{v}|{src}");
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
        if self.live.is_empty() || self.now.lt(self.cooldown) || self.now.eq(c.limit) && !c.press_at_end {
            return;
        }
        let front = if c.idle { self.live.len() >= 3 && c.wind_auto } else { self.front_due != 0 && !self.second };
        let back = self.second || c.tap || self.mana.ge(c.gems[1].as_ref().unwrap().mana_min);
        for lane in if c.idle && !c.front_first { [1, 0] } else { [0, 1] } {
            if [front, back][lane] && self.press(lane) {
                break;
            }
        }
    }
    fn press(&mut self, lane: usize) -> bool {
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
            s.present(i) && s.m[i].action_until.gt(now) || c.idle && within(&c.positioning, i)
        };
        if (c.block == 1 || c.block == 0 && c.idle) && order.iter().any(|&i| moving(self, i)) {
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
        ev!(self, "fc_end", LANE[lane as usize], "{key}");
        self.notify(Topic::ActivateForceChain, Who::Lane(lane), &Ev::Text(key), Note::default());
        for i in 0..self.c.n {
            if self.c.prof[i].gauge.is_some() {
                self.check_ready(i);
            }
        }
    }
    fn wind_append(&mut self, key: &str, atk: i64) {
        let live = self.live;
        for &j in live.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let target = self.key(j);
            let roll = self.roll("'열풍'", key, &Ev::Text("'append'"), &target, "rank");
            let value = crystal_damage(atk, self.foe(j).at(self.c.defense, self.now).0, 1.25, roll);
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
        let live = self.live;
        let mut text = String::new();
        n.w(&mut text);
        for &j in live.iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let target = self.key(j);
            let roll = self.roll(gem.name_r.as_str(), key, &Ev::Text(&text), &target, "rank");
            let value = crystal_damage(base + step * rank, self.foe(j).at(self.c.defense, self.now).0, gem.hits[n as usize], roll);
            ev!(self, "crystal_strike", gem.name, "{value}|{target}");
            self.credit_clip(j, value, None, None);
        }
    }
    fn crystal_buff(&mut self, gem: &Gem, key: &str, count: usize) {
        let rate = gem.rates[count];
        let ruin = gem.name == "붕괴";
        let live = self.live;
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
            Do::Cleanse => {} // only external inputs and boss states (db_boss_buffs) put ailments on members
            Do::Cancel(code) => self.cancel_code(member(j).expect("unsupported: cancel on an enemy"), *code),
            Do::Dot { code, v, span, period } => {
                let (r, token) = self.debuff(j, *code, *v, *span, c.ids[i], &op.tag.key_r, ev, false);
                let key = self.key(j);
                ev!(self, "debuff", c.ids[i], "{key}|{}|{r}", op.tag.owner);
                if r == "applied" {
                    let (defense, void) = self.foe(j).at(c.defense, self.now);
                    let b = self.v(i, ix(41)) - self.v(i, ix(42)) - self.foe(j).total(ix(52), self.now);
                    let bucket = 1.0 + b as f64 / 1000.0 + void as f64 / 1000.0;
                    let atk = self.attack_stat(i);
                    let value = damage(atk, defense, *v as f64 / 1000.0, 1.0, 1.0, bucket, 1.0);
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
        self.end_servant(i, None);
        let nc = self.nc;
        let now = self.now;
        let m = &mut self.m[i];
        self.once -= m.timed.iter().filter(|t| t.once).count();
        m.timed.clear();
        self.temp[i * nc..(i + 1) * nc].fill(0);
        m.busy = now;
        m.action_until = now;
        m.tail = now;
        m.stacks = [0; NSTACK];
        for k in 0..nc {
            self.merge(i, k);
        }
        self.refresh();
        self.cursor_reset(i);
        if self.raid.is_some() {
            self.at(self.now, P_ENTRY, E::Lost);
        }
    }
    /// Front and back count, not the assists. The fight ends at once.
    fn check_defeat(&mut self) {
        if !self.measure && self.m[..self.c.field].iter().all(|m| m.hp.is_zero()) {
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
        let ids = self.candidates();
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
            let (defense, void) = self.foe(j).at(c.defense, self.now);
            let bucket = 1.0 + bonus as f64 / 1000.0 + void as f64 / 1000.0;
            let target = self.key(j);
            let roll = self.roll(c.ids[i], key, &event, &target, "roll");
            let atk = self.attack_stat(i);
            let weak = self.weak(j, self.v(i, ix(202)) - self.v(i, ix(203)));
            let value = damage(atk, defense, a.rate, 1.0, weak, bucket, roll);
            ev!(self, "gear_hit", c.ids[i], "{target}|{value}|{}", F(a.rate));
            self.credit_clip(j, value, Some(i), Some(&Ev::Gear(key, ev, &target)));
        }
    }

    // ---- summons.py ----------------------------------------------------------------------------

    fn summon_clip(&mut self, x: &Cast, op: &'c Op, s: &'c SummonSpec) {
        let c = self.c;
        let i = x.actor;
        if !self.present(i) || self.m[i].epoch != x.epoch {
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
        let serial = Rc::new(Serial { uid: self.uid, text: text.clone(), spec: s, end });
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
        } else if let Some(h) = &s.shot {
            self.at(self.now.add(h.0), P_CLIP, E::ServantFire(i, serial, pos, 0));
        }
    }
    fn serves(&self, i: usize, s: &Serial) -> bool {
        self.m[i].servant.as_ref().is_some_and(|x| x.uid == s.uid) && self.present(i)
    }
    fn servant_fire(&mut self, i: usize, s: Rc<Serial<'c>>, mut pos: (f64, f64), shot: i64) {
        if !self.serves(i, &s) {
            return;
        }
        let (_, step, speed, delay, _) = s.spec.shot.as_ref().unwrap();
        if self.pat.is_some() {
            pos.0 = self.face(0).0 - 4.0 + s.spec.off.0;
        }
        let ids = self.reached(&self.c.ctx.scan, pos);
        if !ids.is_empty() {
            let far = |s: &mut Self, j: Id| {
                let p = s.point(j);
                hypot(p.0 - pos.0, p.1 - pos.1)
            };
            let j = ids.by(|j| far(self, j), fcmp)[0];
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
        let ids = self.candidates();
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
        for &j in self.reached(&c.ctx.impact, point).iter() {
            let e = self.foe(j);
            if x.seen.contains(&e.uid) || e.flags & 1 != 0 {
                continue;
            }
            x.seen.push(e.uid);
            let key = self.key(j);
            let ev = Ev::Shot(&x.serial.text, x.shot);
            let s = x.serial.spec;
            let atk = fdiv(c.party[i][0] * s.ratio, 1000);
            let (defense, void) = self.foe(j).at(c.defense, self.now);
            let roll = self.roll(c.ids[i], CANNON_SRC, &ev, &key, "damage");
            let bucket = 1.0 + void as f64 / 1000.0;
            let value = damage(atk, defense, s.shot.as_ref().unwrap().4 / 100.0, 1.0, self.weak(j, 0), bucket, roll);
            ev!(self, "servant_hit", c.ids[i], "{key}|{value}");
            self.credit_clip(j, value, Some(i), Some(&ev));
        }
        if self.now.lt(x.start.addi(5).min(x.arrival)) {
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
        if uid.is_some() && self.auto && c.prof[i].gauge.is_some() {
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
        let atk = fdiv(c.party[i][0] * ratio, 1000);
        let ev = Ev::Shot(&s.text, shot);
        let crit = c.procs && self.crit(i, &s.text, shot, fdiv((p.crit + c.gear[i].1) * ratio, 1000));
        let mult = if crit { fdiv(p.crit_damage * ratio, 1000) as f64 / 1000.0 } else { 1.0 };
        for &j in self.candidates().iter() {
            if self.foe(j).flags & 1 != 0 {
                continue;
            }
            let (defense, void) = self.foe(j).at(c.defense, self.now);
            let bucket = 1.0 + void as f64 / 1000.0;
            let key = self.key(j);
            let roll = self.roll(c.ids[i], owner, &ev, &key, "damage");
            let value = damage(atk, defense, rate / 100.0, mult, self.weak(j, 0), bucket, roll);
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
            debs: vec![], spans: vec![], hp: 1.0, hp_max: 1.0,
            body: Body { b: [1.0; 3], attack: [0.0; 5] }, enemy: 0, loc: (0.0, 0.0, 0.0), acts: 0, repeats: 0, pt: (NEVER, (0.0, 0.0)),
        }
    }

    #[test]
    fn enemy_defence_window() {
        let mut e = foe();
        let t = Dec::int;
        assert!(e.add(false, 300, t(0), t(10), false) && e.add(false, 200, t(5), t(15), true));
        assert_eq!([e.at(27, t(4)).0, e.at(27, t(5)).0, e.at(27, t(10)).0, e.at(27, t(15)).0], [18, 13, 21, 27]);
        assert!(e.add(true, 500, t(0), t(10), false) && !e.add(true, 400, t(1), t(20), false));
        assert!(e.add(true, 600, t(2), t(3), false));
        assert_eq!([e.at(27, t(1)).1, e.at(27, t(2)).1, e.at(27, t(3)).1], [500, 600, 0]);
        e.cleanse(t(1));
        assert_eq!(e.at(27, t(1)), (27, 0));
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
        assert_eq!(weak_factor_of(&[], 0, 500), 1.0);
        assert_eq!(weak_factor_of(&[true, false], 0, 100 - 40), 1.1 + 60.0 / 1000.0);
        assert_eq!(weak_factor_of(&[true, false], 1, 60), 1.0);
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
