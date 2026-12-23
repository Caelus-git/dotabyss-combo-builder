//! Reuses small memory blocks inside fights. Everything else goes to the system allocator, as before.
//!
//! A thread borrows one of 64 slots with `lease` while it runs fights. A slot owns a fixed 16 MB address range, committed in
//! steps, and one free list per size class. The address alone tells which slot a block belongs to:
//! * freed by the thread that holds the slot: onto the slot's own list;
//! * freed by any other thread, or outside a lease: onto the slot's `away` list, an atomic stack that the holder empties whole.
//!
//! So a block always returns to its slot, a thread that ends leaves nothing behind (the next lease takes the slot as it is),
//! and the pool can never hold more than 16 MB per thread that fights at the same time. What does not fit, a failed
//! reservation and a missing slot all fall back to the system allocator. Nothing here runs at thread or process end.
use std::alloc::{GlobalAlloc, Layout, System};
use std::ptr::{null_mut, NonNull};
use std::sync::atomic::{AtomicBool, AtomicPtr, AtomicU32, AtomicUsize, Ordering::*};
use std::sync::Once;

#[link(name = "kernel32")]
extern "system" {
    fn TlsAlloc() -> u32;
    fn TlsGetValue(i: u32) -> *mut u8;
    fn TlsSetValue(i: u32, p: *mut u8) -> i32;
    fn VirtualAlloc(at: *mut u8, n: usize, kind: u32, protect: u32) -> *mut u8;
}
const RESERVE: u32 = 0x2000;
const COMMIT: u32 = 0x1000;
const READWRITE: u32 = 4;

const SLOTS: usize = 64;
/// Address range of one slot.
const RANGE: usize = 1 << 24;
/// Memory a slot asks the system for at a time.
const STEP: usize = 1 << 16;
/// Largest pooled block. Classes are 16 bytes apart, so every block is aligned to 16.
const LARGEST: usize = 2048;
const CLASSES: usize = LARGEST / 16;

/// All fields but `away` are only touched by the thread that holds `busy`, whose release and acquire hand them over.
#[repr(align(128))]
struct Slot {
    busy: AtomicBool,
    /// Bytes handed out and bytes committed, from the start of the range.
    used: AtomicUsize,
    committed: AtomicUsize,
    free: [AtomicPtr<u8>; CLASSES],
    away: [AtomicPtr<u8>; CLASSES],
}
static ALL: [Slot; SLOTS] = [const {
    Slot {
        busy: AtomicBool::new(false),
        used: AtomicUsize::new(0),
        committed: AtomicUsize::new(0),
        free: [const { AtomicPtr::new(null_mut()) }; CLASSES],
        away: [const { AtomicPtr::new(null_mut()) }; CLASSES],
    }
}; SLOTS];

const NO_KEY: u32 = u32::MAX;
/// Holds the leased slot of each thread. Set once, before the first lease.
static KEY: AtomicU32 = AtomicU32::new(NO_KEY);
/// Start of the reserved range. An address no user block can have until then.
static BASE: AtomicUsize = AtomicUsize::new(1 << 63);
static START: Once = Once::new();

/// The slot leased by this thread, or null.
#[inline(always)]
fn here() -> *const Slot {
    match KEY.load(Acquire) {
        NO_KEY => null_mut(),
        k => unsafe { TlsGetValue(k) as *const Slot },
    }
}

/// Class of a size the pool serves.
#[inline(always)]
fn class(size: usize) -> Option<usize> {
    let c = size.wrapping_sub(1) >> 4; // size 0 becomes huge
    (c < CLASSES).then_some(c)
}

/// Slot number of a pooled address.
#[inline(always)]
fn owner(p: *mut u8) -> Option<usize> {
    let k = (p as usize).wrapping_sub(BASE.load(Relaxed)) / RANGE;
    (k < SLOTS).then_some(k)
}

impl Slot {
    /// A block of class c, or null when the range is full. Only for the thread that holds the slot.
    #[inline(always)]
    unsafe fn take(&self, c: usize) -> *mut u8 {
        let p = self.free[c].load(Relaxed);
        if p.is_null() {
            return self.refill(c);
        }
        self.free[c].store(*(p as *const *mut u8), Relaxed);
        p
    }
    #[inline(never)]
    unsafe fn refill(&self, c: usize) -> *mut u8 {
        let p = self.away[c].swap(null_mut(), Acquire);
        if !p.is_null() {
            self.free[c].store(*(p as *const *mut u8), Relaxed);
            return p;
        }
        let k = (self as *const Slot as usize - ALL.as_ptr() as usize) / size_of::<Slot>();
        let start = (BASE.load(Relaxed) + k * RANGE) as *mut u8;
        let (at, have) = (self.used.load(Relaxed), self.committed.load(Relaxed));
        let end = at + (c + 1) * 16;
        if end > have {
            if have == RANGE || VirtualAlloc(start.add(have), STEP, COMMIT, READWRITE).is_null() {
                return null_mut();
            }
            self.committed.store(have + STEP, Relaxed);
        }
        self.used.store(end, Relaxed);
        start.add(at)
    }
    #[inline(always)]
    unsafe fn give(&self, p: *mut u8, c: usize) {
        *(p as *mut *mut u8) = self.free[c].load(Relaxed);
        self.free[c].store(p, Relaxed);
    }
    /// From any thread. The holder only ever takes the whole stack, so a block cannot reappear under a waiting push.
    #[inline(never)]
    unsafe fn give_away(&self, p: *mut u8, c: usize) {
        let mut top = self.away[c].load(Relaxed);
        loop {
            *(p as *mut *mut u8) = top;
            match self.away[c].compare_exchange_weak(top, p, Release, Relaxed) {
                Ok(_) => return,
                Err(now) => top = now,
            }
        }
    }
}

/// Gives the slot back when dropped, also while a panic unwinds.
pub struct Lease(Option<&'static Slot>);
/// Lets this thread use the pool until the result is dropped. Without a free slot, and inside another lease, it does nothing.
pub fn lease() -> Lease {
    START.call_once(|| unsafe {
        let p = VirtualAlloc(null_mut(), SLOTS * RANGE, RESERVE, READWRITE);
        let k = TlsAlloc();
        if !p.is_null() && k != NO_KEY {
            BASE.store(p as usize, Relaxed);
            KEY.store(k, Release);
        }
    });
    let k = KEY.load(Acquire);
    if k == NO_KEY || !here().is_null() {
        return Lease(None);
    }
    let slot = ALL.iter().find(|s| s.busy.compare_exchange(false, true, Acquire, Relaxed).is_ok());
    Lease(slot.filter(|s| {
        let set = unsafe { TlsSetValue(k, *s as *const Slot as *mut u8) } != 0;
        if !set {
            s.busy.store(false, Release);
        }
        set
    }))
}
impl Drop for Lease {
    fn drop(&mut self) {
        if let Some(s) = self.0 {
            unsafe { TlsSetValue(KEY.load(Relaxed), null_mut()) };
            s.busy.store(false, Release);
        }
    }
}

pub struct Pool;
/// # Safety
/// Blocks of the pool never overlap: `used` only grows, and a block is on one list or in use. No method panics or allocates.
unsafe impl GlobalAlloc for Pool {
    #[inline]
    unsafe fn alloc(&self, l: Layout) -> *mut u8 {
        if let (Some(c), true) = (class(l.size()), l.align() <= 16) {
            if let Some(s) = here().as_ref() {
                if let Some(p) = NonNull::new(s.take(c)) {
                    return p.as_ptr();
                }
            }
        }
        System.alloc(l)
    }
    #[inline]
    unsafe fn alloc_zeroed(&self, l: Layout) -> *mut u8 {
        if class(l.size()).is_none() || l.align() > 16 {
            return System.alloc_zeroed(l);
        }
        let p = self.alloc(l);
        if !p.is_null() {
            p.write_bytes(0, l.size());
        }
        p
    }
    #[inline]
    unsafe fn dealloc(&self, p: *mut u8, l: Layout) {
        let (Some(k), Some(c)) = (owner(p), class(l.size())) else {
            return System.dealloc(p, l);
        };
        let s = &ALL[k];
        if std::ptr::eq(here(), s) {
            s.give(p, c)
        } else {
            s.give_away(p, c)
        }
    }
    #[inline]
    unsafe fn realloc(&self, p: *mut u8, l: Layout, n: usize) -> *mut u8 {
        if owner(p).is_none() {
            return System.realloc(p, l, n);
        }
        if class(l.size()) == class(n) {
            return p;
        }
        let q = self.alloc(Layout::from_size_align_unchecked(n, l.align()));
        if !q.is_null() {
            std::ptr::copy_nonoverlapping(p, q, l.size().min(n));
            self.dealloc(p, l);
        }
        q
    }
}

#[cfg(test)]
#[path = "pool_tests.rs"]
mod tests;
