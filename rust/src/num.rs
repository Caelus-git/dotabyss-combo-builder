//! BLAKE2b-64 draws and CPython's hypot / divmod.

const IV: [u64; 8] = [
    0x6a09e667f3bcc908, 0xbb67ae8584caa73b, 0x3c6ef372fe94f82b, 0xa54ff53a5f1d36f1,
    0x510e527fade682d1, 0x9b05688c2b3e6c1f, 0x1f83d9abfb41bd6b, 0x5be0cd19137e2179,
];
/// Mixes four local words with two message words.
macro_rules! mix {
    ($a:ident $b:ident $c:ident $d:ident $x:expr, $y:expr) => {
        $a = $a.wrapping_add($b).wrapping_add($x);
        $d = ($d ^ $a).rotate_right(32);
        $c = $c.wrapping_add($d);
        $b = ($b ^ $c).rotate_right(24);
        $a = $a.wrapping_add($b).wrapping_add($y);
        $d = ($d ^ $a).rotate_right(16);
        $c = $c.wrapping_add($d);
        $b = ($b ^ $c).rotate_right(63);
    };
}

/// The twelve rounds are written out, so the sixteen words are plain locals and need no index.
fn compress(h: &mut [u64; 8], block: &[u8; 128], t: u64, last: bool) {
    let mut m = [0u64; 16];
    for (w, b) in m.iter_mut().zip(block.chunks_exact(8)) {
        *w = u64::from_le_bytes(b.try_into().unwrap());
    }
    let [mut v0, mut v1, mut v2, mut v3, mut v4, mut v5, mut v6, mut v7] = *h;
    let [mut v8, mut v9, mut v10, mut v11, mut v12, mut v13, mut v14, mut v15] = IV;
    v12 ^= t;
    if last {
        v14 = !v14;
    }
    // Each line is one row of the BLAKE2 message schedule; rounds 11 and 12 repeat the first two.
    macro_rules! rounds {
        ($([$a:literal $b:literal $c:literal $d:literal $e:literal $f:literal $g:literal $h:literal $i:literal $j:literal
            $k:literal $l:literal $n:literal $o:literal $p:literal $q:literal])*) => {$(
            mix!(v0 v4 v8 v12 m[$a], m[$b]);
            mix!(v1 v5 v9 v13 m[$c], m[$d]);
            mix!(v2 v6 v10 v14 m[$e], m[$f]);
            mix!(v3 v7 v11 v15 m[$g], m[$h]);
            mix!(v0 v5 v10 v15 m[$i], m[$j]);
            mix!(v1 v6 v11 v12 m[$k], m[$l]);
            mix!(v2 v7 v8 v13 m[$n], m[$o]);
            mix!(v3 v4 v9 v14 m[$p], m[$q]);
        )*};
    }
    rounds! {
        [0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15]
        [14 10 4 8 9 15 13 6 1 12 0 2 11 7 5 3]
        [11 8 12 0 5 2 15 13 10 14 3 6 7 1 9 4]
        [7 9 3 1 13 12 11 14 2 6 5 10 4 0 15 8]
        [9 0 5 7 2 4 10 15 14 1 11 12 6 8 3 13]
        [2 12 6 10 0 11 8 3 4 13 7 5 15 14 1 9]
        [12 5 1 15 14 13 4 10 0 7 6 3 9 2 8 11]
        [13 11 7 14 12 1 3 9 5 0 15 4 8 6 2 10]
        [6 15 14 9 11 3 0 8 12 2 13 7 1 4 10 5]
        [10 2 8 4 7 6 1 5 15 11 9 14 3 12 13 0]
        [0 1 2 3 4 5 6 7 8 9 10 11 12 13 14 15]
        [14 10 4 8 9 15 13 6 1 12 0 2 11 7 5 3]
    }
    for (h, v) in h.iter_mut().zip([v0 ^ v8, v1 ^ v9, v2 ^ v10, v3 ^ v11, v4 ^ v12, v5 ^ v13, v6 ^ v14, v7 ^ v15]) {
        *h ^= v;
    }
}

/// int.from_bytes(blake2b(data, digest_size=8).digest(), 'big')
pub fn word(data: &[u8]) -> u64 {
    let mut h = IV;
    h[0] ^= 0x0101_0000 ^ 8;
    let (mut at, n) = (0, data.len());
    while n - at > 128 {
        compress(&mut h, data[at..at + 128].try_into().unwrap(), (at + 128) as u64, false);
        at += 128;
    }
    let mut b = [0u8; 128];
    b[..n - at].copy_from_slice(&data[at..]);
    compress(&mut h, &b, n as u64, true);
    h[0].swap_bytes()
}

/// Draws.random from the 64-bit word.
pub fn unit(w: u64) -> f64 {
    (w >> 11) as f64 / (1u64 << 53) as f64
}

fn dl_mul(x: f64, y: f64) -> (f64, f64) {
    // Error-free product (Dekker / Veltkamp). |x|,|y| <= 1 in hypot, so no overflow.
    fn split(a: f64) -> (f64, f64) {
        let t = a * 134217729.0;
        let hi = t - (t - a);
        (hi, a - hi)
    }
    let z = x * y;
    let ((xh, xl), (yh, yl)) = (split(x), split(y));
    (z, ((xh * yh - z) + xh * yl + xl * yh) + xl * yl)
}

/// CPython 3.12 math.hypot for two finite arguments (vector_norm with differential correction).
pub fn hypot(a: f64, b: f64) -> f64 {
    let (a, b) = (a.abs(), b.abs());
    let max = a.max(b);
    if max == 0.0 {
        return max;
    }
    assert!(max.is_normal(), "hypot range");
    // scale = ldexp(1, -frexp exponent)
    let me = ((max.to_bits() >> 52) & 0x7ff) as i64 - 1022;
    let scale = f64::from_bits(((1023 - me) as u64) << 52);
    let (mut csum, mut frac1, mut frac2) = (1.0f64, 0.0f64, 0.0f64);
    for v in [a, b] {
        let x = v * scale;
        let (hi, lo) = dl_mul(x, x);
        let s = csum + hi;
        frac2 += (csum - s) + hi;
        frac1 += lo;
        csum = s;
    }
    let mut h = (csum - 1.0 + (frac1 + frac2)).sqrt();
    let (hi, lo) = dl_mul(-h, h);
    let s = csum + hi;
    frac2 += (csum - s) + hi;
    frac1 += lo;
    csum = s;
    let x = csum - 1.0 + (frac1 + frac2);
    h += x / (2.0 * h);
    h / scale
}

/// Python float divmod for positive arguments.
pub fn divmod(v: f64, w: f64) -> (f64, f64) {
    let m = v % w;
    let div = (v - m) / w;
    let mut q = div.floor();
    if div - q > 0.5 {
        q += 1.0;
    }
    (q, m)
}
