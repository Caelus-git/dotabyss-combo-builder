//! Expected values were produced by Python 3.12 (decimal, hashlib.blake2b, math.hypot).
use crate::data::{ix, BASE, NSTACK, NTOPIC, TOPICS};
use crate::dec::Dec;
use crate::num::{divmod, hypot, unit, word};

fn d(s: &str) -> Dec {
    Dec::parse(s).unwrap()
}

#[test]
fn decimal_rounds_half_even_at_28_digits() {
    assert_eq!(Dec::int(1).div(Dec::int(3)).text(), "0.3333333333333333333333333333");
    assert_eq!(Dec::int(2).div(Dec::int(3)).text(), "0.6666666666666666666666666667");
    assert_eq!(d("1").add(d("0.00000000000000000000000000050")).text(), "1");
    assert_eq!(d("1").add(d("0.00000000000000000000000000150")).text(), "1.000000000000000000000000002");
    assert_eq!(Dec::int(7).divi(60).muli(60).text(), "7.000000000000000000000000002");
    assert_eq!(d("0.1").add(d("0.2")).text(), "0.3");
    assert!(d("1.50").eq(d("1.5")) && d("1.4999").lt(d("1.5")) && d("-1").lt(Dec::ZERO));
    assert_eq!(d("-0.5").floor(), -1);
    assert_eq!(d("33.331").ceil2().text(), "33.34");
    assert_eq!(Dec::of_f64(0.1 + 0.2).text(), "0.30000000000000004");
    assert_eq!(Dec::int(1).div(Dec::int(3)).f64(), 1.0 / 3.0);
}

/// Python float.hex()
fn hex(s: &str) -> f64 {
    let (neg, s) = s.strip_prefix('-').map_or((false, s), |r| (true, r));
    let (m, p) = s.strip_prefix("0x").unwrap().split_once('p').unwrap();
    let (a, b) = m.split_once('.').unwrap_or((m, ""));
    let v = i64::from_str_radix(&format!("{a}{b}"), 16).unwrap() as f64;
    let v = v * 2f64.powi(p.parse::<i32>().unwrap() - 4 * b.len() as i32);
    if neg { -v } else { v }
}

/// Random vectors written by tools/vectors.py.
#[test]
fn python_vectors() {
    let mut seen = [0; 4];
    for line in include_str!("vectors.txt").lines() {
        let f: Vec<&str> = line.split(' ').collect();
        match f[0] {
            "D" => {
                seen[0] += 1;
                let (a, b) = (d(f[1]), d(f[2]));
                assert_eq!([a.add(b).text(), a.sub(b).text(), a.mul(b).text(), a.div(b).text()], f[3..7], "{line}");
                assert_eq!(a.cmp(b) as i32, f[7].parse::<i32>().unwrap(), "{line}");
                assert_eq!(a.floor(), f[8].parse::<i64>().unwrap(), "{line}");
                assert_eq!(a.f64(), hex(f[9]), "{line}");
                assert_eq!(a.ceil2().text(), f[10], "{line}");
            }
            "H" => {
                seen[1] += 1;
                let h = hypot(hex(f[1]), hex(f[2]));
                assert_eq!(h.to_bits(), hex(f[3]).to_bits(), "{line}");
                assert_eq!(Dec::of_f64(h).text(), f[4], "{line}");
            }
            "M" => {
                seen[2] += 1;
                assert_eq!(divmod(hex(f[1]), hex(f[2])), (hex(f[3]), hex(f[4])), "{line}");
            }
            _ => {
                seen[3] += 1;
                let w = word(f[1].strip_suffix('|').unwrap().as_bytes());
                assert_eq!(w, f[2].parse::<u64>().unwrap(), "{line}");
                assert_eq!(unit(w), hex(f[3]), "{line}");
            }
        }
    }
    assert!(seen.iter().all(|n| *n > 300), "{seen:?}");
}

#[test]
fn hypot_exact() {
    assert_eq!(hypot(3.0, 4.0), 5.0);
    assert_eq!(hypot(0.0, 0.0), 0.0);
}

#[test]
fn tables() {
    assert_eq!(BASE[ix(701)], 701);
    assert_eq!(&BASE[..NSTACK], &[10000001, 10000002, 1000001, 1000002, 1000003, 1000004, 1000005]);
    for (k, (name, t)) in TOPICS.iter().enumerate() {
        assert_eq!(*t as usize, k, "{name}");
    }
    assert_eq!(TOPICS.len(), NTOPIC);
}

/// ix() panics at run time for an unlisted code, which would only show as a fallback.
#[test]
fn fixed_codes_are_listed() {
    let text = include_str!("sim.rs");
    let mut n = 0;
    for part in text.split("ix(").skip(1) {
        if let Ok(code) = part.split(')').next().unwrap().parse::<i64>() {
            assert!(crate::data::BASE.contains(&code), "{code}");
            n += 1;
        }
    }
    assert!(n > 50);
}

#[test]
fn round_is_half_to_even() {
    for (x, want) in [("2.5", 2), ("3.5", 4), ("-2.5", -2), ("-3.5", -4), ("2.4999999999999999999999999", 2), ("2.500000000000001", 3), ("7", 7), ("0", 0), ("1E+3", 1000)] {
        assert_eq!(Dec::parse(x).unwrap().round(), want, "{x}");
    }
}

/// Every length from 0 to 2100 bytes in three fillings, written by tools/hashes.py from hashlib.blake2b.
#[test]
fn hash_of_every_length() {
    let mut n = 0;
    for line in include_str!("hashes.txt").lines() {
        let f: Vec<u64> = line.split(' ').map(|x| x.parse().unwrap()).collect();
        let mut x = f[0];
        let mut noise = || {
            x = x.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
            (x >> 56) as u8
        };
        let size = f[0] as usize;
        let data: [Vec<u8>; 3] = [vec![0; size], vec![255; size], (0..size).map(|_| noise()).collect()];
        for (d, want) in data.iter().zip(&f[1..]) {
            assert_eq!(word(d), *want, "{size}");
            n += 1;
        }
    }
    assert_eq!(n, 3 * 2101);
}
