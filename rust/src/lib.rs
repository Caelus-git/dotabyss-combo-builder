//! Native battle simulator for the ON path. The Python reference (party_sim_ref_s6) defines every result.
//! This file is the C boundary: with pool.rs the only place with `unsafe`. A panic inside a fight becomes that fight's error.
pub mod data;
pub mod dec;
pub mod num;
pub mod pool;
pub mod sim;
pub mod val;

use data::{Card, Ctx, Profile};
use sim::{Outcome, Sim};
use std::cell::RefCell;
use std::panic::{catch_unwind, AssertUnwindSafe};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::{Arc, Once};
use val::{decode, Res, Val};

#[global_allocator]
static MEMORY: pool::Pool = pool::Pool;

thread_local! {
    static PANIC: RefCell<String> = const { RefCell::new(String::new()) };
    static ERROR: RefCell<String> = const { RefCell::new(String::new()) };
}
static HOOK: Once = Once::new();

/// Runs f and turns a panic into an error text with its source line.
pub fn guard<T>(f: impl FnOnce() -> Res<T>) -> Res<T> {
    HOOK.call_once(|| {
        std::panic::set_hook(Box::new(|info| {
            let p = info.payload();
            let text = p.downcast_ref::<String>().cloned().or_else(|| p.downcast_ref::<&str>().map(|s| s.to_string()));
            let at = info.location().map_or(String::new(), |l| format!(" ({}:{})", l.file(), l.line()));
            PANIC.with(|e| *e.borrow_mut() = text.unwrap_or_else(|| "panic".into()) + &at);
        }));
    });
    match catch_unwind(AssertUnwindSafe(f)) {
        Ok(r) => r,
        Err(_) => Err(PANIC.with(|e| e.borrow().clone())),
    }
}

/// One fight. pattern < 0 = generic stage.
#[repr(C)]
#[derive(Clone, Copy)]
pub struct Job {
    card: *const Arc<Card>,
    seed: i64,
    pattern: i32,
    hold: i32,
    /// Per mille in place of the card's own strength. 0: the card's.
    strength: i32,
}
struct Work {
    card: Arc<Card>,
    seed: i64,
    pattern: Option<usize>,
    hold: bool,
    strength: i64,
}
impl Work {
    fn run(&self, trace: bool) -> Res<Outcome> {
        guard(|| Ok(Sim::new(&self.card, self.pattern, self.hold, self.seed, trace, self.strength).run()))
    }
}

/// Eight-byte words, little-endian. Error: 1, byte length, padded UTF-8. Fight: 0, boss, total, both without the end window, overlap, n,
/// received[n*n], points[n], coefficients[n], press count, then (participants, size, ids...) per press.
/// A card of the boss tab adds: won, entry, broken, failed, lost (NaN = never), stage, dealt, barriers (count, then start and seconds),
/// fallen (count, then id, time, phase), down (count, ids).
fn pack(r: Res<Outcome>, out: &mut Vec<u8>) {
    let mut w = |v: i64| out.extend_from_slice(&v.to_le_bytes());
    match r {
        Ok(r) => {
            [0, r.boss.0, r.total.0, r.boss.1, r.total.1, r.overlap.to_bits() as i64, r.points.len() as i64].into_iter().for_each(&mut w);
            r.recv.iter().chain(&r.points).for_each(|v| w(*v));
            r.coeff.iter().for_each(|v| w(v.to_bits() as i64));
            w(r.presses.len() as i64);
            for (count, ids) in &r.presses {
                w(*count);
                w(ids.len() as i64);
                ids.iter().for_each(|v| w(*v));
            }
            if let Some(t) = &r.tab {
                let none = |x: Option<f64>| x.unwrap_or(f64::NAN).to_bits() as i64;
                [t.won, t.entry, t.broken, t.failed, t.lost].into_iter().for_each(|x| w(none(x)));
                [t.stage, t.dealt, t.barriers.len() as i64].into_iter().for_each(&mut w);
                t.barriers.iter().for_each(|b| [none(Some(b.0)), none(b.1)].into_iter().for_each(&mut w));
                w(t.fallen.len() as i64);
                t.fallen.iter().for_each(|x| [x.0, none(Some(x.1)), x.2].into_iter().for_each(&mut w));
                w(t.down.len() as i64);
                t.down.iter().for_each(|v| w(*v));
            }
        }
        Err(e) => {
            w(1);
            w(e.len() as i64);
            out.extend_from_slice(e.as_bytes());
            out.resize(out.len().next_multiple_of(8), 0);
        }
    }
}

/// Results are stored by job index, so the thread count never changes them.
fn run_all(jobs: &[Work], threads: usize) -> Vec<u8> {
    const CHUNK: usize = 8;
    let chunks = jobs.len().div_ceil(CHUNK);
    let next = AtomicUsize::new(0);
    let work = || {
        let _pool = pool::lease();
        let mut done = vec![];
        loop {
            let k = next.fetch_add(1, Ordering::Relaxed);
            if k >= chunks {
                return done;
            }
            let mut out = vec![];
            jobs[k * CHUNK..jobs.len().min((k + 1) * CHUNK)].iter().for_each(|j| pack(j.run(false), &mut out));
            done.push((k, out));
        }
    };
    let mut parts = if threads <= 1 {
        work()
    } else {
        std::thread::scope(|s| {
            let all: Vec<_> = (0..threads.min(chunks)).map(|_| s.spawn(work)).collect();
            all.into_iter().flat_map(|t| t.join().expect("worker")).collect()
        })
    };
    parts.sort_by_key(|p| p.0);
    parts.into_iter().flat_map(|p| p.1).collect()
}

fn failed<T>(r: Res<T>) -> Option<T> {
    r.map_err(|e| ERROR.with(|x| *x.borrow_mut() = e)).ok()
}
unsafe fn read(p: *const u8, n: usize) -> Res<Val> {
    if p.is_null() {
        return Err("null input".into());
    }
    decode(std::slice::from_raw_parts(p, n))
}
fn handle<T>(r: Res<T>) -> *const T {
    failed(r).map_or(std::ptr::null(), |v| Box::into_raw(Box::new(v)) as *const T)
}
unsafe fn buffer(r: Res<Vec<u8>>, len: *mut usize) -> *mut u8 {
    match failed(r) {
        Some(v) => {
            let b = v.into_boxed_slice();
            *len = b.len();
            Box::into_raw(b) as *mut u8
        }
        None => std::ptr::null_mut(),
    }
}
unsafe fn work(jobs: *const Job, n: usize) -> Res<Vec<Work>> {
    if jobs.is_null() {
        return Err("null jobs".into());
    }
    std::slice::from_raw_parts(jobs, n)
        .iter()
        .map(|j| {
            let card = j.card.as_ref().ok_or("null card")?.clone();
            Ok(Work { card, seed: j.seed, pattern: usize::try_from(j.pattern).ok(), hold: j.hold != 0, strength: j.strength as i64 })
        })
        .collect()
}

/// Copies the last error of this thread, returns its byte length.
/// # Safety
/// `out` must hold `cap` bytes.
#[no_mangle]
pub unsafe extern "C" fn abyss_error(out: *mut u8, cap: usize) -> usize {
    ERROR.with(|e| {
        let e = e.borrow();
        if !out.is_null() {
            std::ptr::copy_nonoverlapping(e.as_ptr(), out, e.len().min(cap));
        }
        e.len()
    })
}
/// # Safety
/// `p` must point to `n` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn abyss_context(p: *const u8, n: usize) -> *const Arc<Ctx> {
    handle(guard(|| Ctx::new(&read(p, n)?).map(Arc::new)))
}
/// # Safety
/// `ctx` must come from abyss_context, `p` must point to `n` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn abyss_profile(ctx: *const Arc<Ctx>, p: *const u8, n: usize) -> *const Arc<Profile> {
    handle(guard(|| Profile::new(ctx.as_ref().ok_or("null context")?, &read(p, n)?).map(Arc::new)))
}
/// # Safety
/// `ctx` and the `count` profiles must be live handles, `p` must point to `n` readable bytes.
#[no_mangle]
pub unsafe extern "C" fn abyss_card(
    ctx: *const Arc<Ctx>,
    profiles: *const *const Arc<Profile>,
    count: usize,
    p: *const u8,
    n: usize,
) -> *const Arc<Card> {
    handle(guard(|| {
        let ctx = ctx.as_ref().ok_or("null context")?.clone();
        if profiles.is_null() {
            return Err("null profiles".into());
        }
        let list = std::slice::from_raw_parts(profiles, count);
        let list = list.iter().map(|p| Ok(p.as_ref().ok_or("null profile")?.clone())).collect::<Res<Vec<_>>>()?;
        Card::new(ctx, list, &read(p, n)?).map(Arc::new)
    }))
}
/// # Safety
/// Handles must come from the matching constructor and be freed once.
#[no_mangle]
pub unsafe extern "C" fn abyss_free(kind: i32, p: *mut u8, n: usize) {
    if p.is_null() {
        return;
    }
    match kind {
        0 => drop(Box::from_raw(p as *mut Arc<Ctx>)),
        1 => drop(Box::from_raw(p as *mut Arc<Profile>)),
        2 => drop(Box::from_raw(p as *mut Arc<Card>)),
        _ => drop(Box::from_raw(std::ptr::slice_from_raw_parts_mut(p, n))),
    }
}
/// Runs all jobs. The returned buffer (format: `pack`) is freed with abyss_free(3, p, len).
/// # Safety
/// `jobs` must point to `n` jobs with live cards, `len` must be writable.
#[no_mangle]
pub unsafe extern "C" fn abyss_run(jobs: *const Job, n: usize, threads: usize, len: *mut usize) -> *mut u8 {
    buffer(guard(|| Ok(run_all(&work(jobs, n)?, threads))), len)
}
/// One fight with its event and note streams as text: events, a blank line, notes.
/// # Safety
/// As abyss_run with one job.
#[no_mangle]
pub unsafe extern "C" fn abyss_trace(job: *const Job, len: *mut usize) -> *mut u8 {
    let r = guard(|| {
        let r = work(job, 1)?[0].run(true)?;
        let (events, notes) = *r.trace.expect("trace");
        Ok((events.join("\n") + "\n\n" + &notes.join("\n")).into_bytes())
    });
    buffer(r, len)
}

#[cfg(test)]
mod tests;
