//! The pool by itself: real threads, every kind of block, and its memory afterwards.
use super::*;
use std::sync::{mpsc, Mutex, MutexGuard};

/// The slots are shared by the whole process: one of these tests at a time.
fn alone() -> MutexGuard<'static, ()> {
    static ONE: Mutex<()> = Mutex::new(());
    ONE.lock().unwrap_or_else(|e| e.into_inner())
}
fn used() -> usize {
    ALL.iter().map(|s| s.used.load(Relaxed)).sum()
}
fn busy() -> usize {
    ALL.iter().filter(|s| s.busy.load(Relaxed)).count()
}

/// A block filled with its own number. A second owner of the same memory would spoil it.
struct Block(*mut u8, Layout, u64);
unsafe impl Send for Block {}
impl Block {
    fn new(size: usize, align: usize, tag: u64) -> Block {
        let l = Layout::from_size_align(size, align).unwrap();
        let p = unsafe { if tag % 3 == 0 { Pool.alloc_zeroed(l) } else { Pool.alloc(l) } };
        assert!(!p.is_null() && p as usize % align == 0);
        if tag % 3 == 0 {
            assert!((0..size).all(|i| unsafe { *p.add(i) } == 0));
        }
        let b = Block(p, l, tag);
        b.fill();
        b
    }
    fn byte(&self, i: usize) -> u8 {
        (self.2.wrapping_mul(0x9e3779b97f4a7c15) >> (i % 8 * 8)) as u8
    }
    fn fill(&self) {
        (0..self.1.size()).for_each(|i| unsafe { *self.0.add(i) = self.byte(i) });
    }
    fn check(&self, n: usize) {
        assert!((0..n).all(|i| unsafe { *self.0.add(i) } == self.byte(i)), "{} bytes", self.1.size());
    }
    fn resize(&mut self, n: usize) {
        self.check(self.1.size());
        let p = unsafe { Pool.realloc(self.0, self.1, n) };
        assert!(!p.is_null() && p as usize % self.1.align() == 0);
        self.0 = p;
        self.check(n.min(self.1.size()));
        self.1 = Layout::from_size_align(n, self.1.align()).unwrap();
        self.fill();
    }
}
impl Drop for Block {
    fn drop(&mut self) {
        self.check(self.1.size());
        unsafe { Pool.dealloc(self.0, self.1) }
    }
}

struct Dice(u64);
impl Dice {
    fn roll(&mut self, n: usize) -> usize {
        self.0 = self.0.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        (self.0 >> 33) as usize % n
    }
    fn size(&mut self) -> usize {
        match self.roll(10) {
            0 => 1 + self.roll(9000),
            1 => [1, 15, 16, 17, 2047, 2048, 2049, 4096][self.roll(8)],
            _ => 1 + self.roll(400),
        }
    }
}

/// Generations of threads that allocate, resize, hand a part of their blocks to each other and end with blocks still alive.
/// One of six works without a lease.
#[test]
fn threads_that_share_and_end() {
    let _alone = alone();
    let mut left: Vec<Block> = vec![];
    let mut after = vec![];
    for generation in 0..60u64 {
        let (to, from): (Vec<_>, Vec<_>) = (0..6).map(|_| mpsc::channel::<Block>()).unzip();
        let old = std::mem::take(&mut left);
        let kept: Vec<Vec<Block>> = std::thread::scope(|s| {
            let mut old = old.into_iter();
            let threads: Vec<_> = from
                .into_iter()
                .enumerate()
                .map(|(k, inbox)| {
                    let to = to.clone();
                    let mut own: Vec<Block> = old.by_ref().take(40).collect();
                    s.spawn(move || {
                        let _lease = (k != 5).then(lease);
                        let mut r = Dice(generation * 6 + k as u64);
                        for step in 0..6000u64 {
                            match r.roll(8) {
                                0..=2 => own.push(Block::new(r.size(), 1 << r.roll(8), r.0 ^ step)),
                                3 | 4 if !own.is_empty() => drop(own.swap_remove(r.roll(own.len()))),
                                5 if !own.is_empty() => {
                                    let (at, n) = (r.roll(own.len()), r.size());
                                    own[at].resize(n)
                                }
                                6 if !own.is_empty() => {
                                    let b = own.swap_remove(r.roll(own.len()));
                                    let _ = to[r.roll(6)].send(b); // a thread that has ended drops it here
                                }
                                _ => own.extend(inbox.try_iter()),
                            }
                            if own.len() > 300 {
                                own.truncate(150);
                            }
                        }
                        own.truncate(40);
                        own
                    })
                })
                .collect();
            drop(to);
            threads.into_iter().map(|t| t.join().unwrap()).collect()
        });
        left.extend(kept.into_iter().flatten());
        after.push(used());
    }
    drop(left);
    assert_eq!(busy(), 0);
    // It may still find a new maximum now and then, but the threads that ended do not add up.
    assert!(after[59] < after[19] * 5 / 4, "{after:?}");
}

/// Many short calls from fresh threads, results freed by the caller: the pattern of run_all.
#[test]
fn ended_threads_leave_nothing() {
    let _alone = alone();
    let round = || {
        std::thread::scope(|s| {
            let all: Vec<_> = (0..4)
                .map(|_| {
                    s.spawn(|| {
                        let _lease = lease();
                        (0..200).map(|i| vec![i as u8; 8 + i * 9]).collect::<Vec<_>>()
                    })
                })
                .collect();
            all.into_iter().for_each(|t| t.join().unwrap().iter().enumerate().for_each(|(i, v)| assert!(v.iter().all(|x| *x == i as u8))));
        })
    };
    (0..50).for_each(|_| round());
    // The number of threads that fight at the same moment varies, their sum over all slots has a limit of four full sets.
    let limit = 4 * (0..200).map(|i| (8 + i * 9 + 15) / 16 * 16).sum::<usize>() + 4 * 200 * 64 + used();
    (0..3000).for_each(|_| round());
    assert!(used() < limit, "{} {limit}", used());
    assert_eq!(busy(), 0);
}

#[test]
fn full_range_falls_back_and_is_used_again() {
    let _alone = alone();
    let _lease = lease();
    let l = Layout::from_size_align(2048, 16).unwrap();
    let mut inside = vec![];
    for _ in 0..2 {
        let all: Vec<*mut u8> = (0..RANGE / 2048 + 500).map(|_| unsafe { Pool.alloc(l) }).collect();
        assert!(all.iter().all(|p| !p.is_null()));
        inside.push(all.iter().filter(|p| owner(**p).is_some()).count());
        all.iter().enumerate().for_each(|(i, p)| unsafe { *(*p as *mut usize) = i });
        all.iter().enumerate().for_each(|(i, p)| unsafe { assert_eq!(*(*p as *mut usize), i) });
        all.iter().for_each(|p| unsafe { Pool.dealloc(*p, l) });
    }
    assert!(inside[0] <= RANGE / 2048 && inside[0] > RANGE / 2048 * 9 / 10 && inside[0] == inside[1], "{inside:?}");
    assert!(ALL.iter().all(|s| s.committed.load(Relaxed) <= RANGE && s.used.load(Relaxed) <= s.committed.load(Relaxed)));
}

#[test]
fn more_threads_than_slots() {
    let _alone = alone();
    let gate = std::sync::Barrier::new(SLOTS + 6);
    let without: usize = std::thread::scope(|s| {
        let all: Vec<_> = (0..SLOTS + 6)
            .map(|k| {
                let gate = &gate;
                s.spawn(move || {
                    let l = lease();
                    gate.wait();
                    let b = Block::new(100, 8, k as u64);
                    gate.wait();
                    // A slot that the test above filled with blocks of one size may have to pass, too.
                    assert!(l.0.is_some() || owner(b.0).is_none());
                    l.0.is_none() as usize
                })
            })
            .collect();
        all.into_iter().map(|t| t.join().unwrap()).sum()
    });
    assert_eq!((without, busy()), (6, 0));
}

#[test]
fn lease_ends_with_a_panic_and_does_not_nest() {
    let _alone = alone();
    for _ in 0..200 {
        let r = crate::guard::<()>(|| {
            let _outer = lease();
            let inner = lease();
            assert!(inner.0.is_none() && busy() == 1);
            drop(inner);
            assert!(!here().is_null());
            let _kept = vec![1u8; 100];
            panic!("unsupported {}", "x".repeat(50))
        });
        assert!(r.unwrap_err().starts_with(&format!("unsupported {} (", "x".repeat(50))));
        assert!(here().is_null() && busy() == 0);
    }
    // Without a lease the system allocator serves.
    let b = Block::new(64, 8, 1);
    assert!(owner(b.0).is_none());
}

#[test]
fn classes() {
    assert_eq!([0, 1, 16, 17, 2048, 2049, usize::MAX].map(class), [None, Some(0), Some(0), Some(1), Some(127), None, None]);
    assert_eq!(owner(null_mut()), None);
}
