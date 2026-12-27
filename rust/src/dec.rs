//! Python `decimal` semantics needed by the simulator: 28 significant digits, ROUND_HALF_EVEN.
//! Only the numeric value is kept. Trailing zeros of the Python representation carry no meaning here.
use std::cmp::Ordering;

#[derive(Clone, Copy, Debug, Default)]
pub struct Dec {
    pub c: i128,
    pub e: i32,
}

const fn pows() -> [i128; 39] {
    let mut p = [1i128; 39];
    let mut i = 1;
    while i < 39 {
        p[i] = p[i - 1] * 10;
        i += 1;
    }
    p
}
pub const P10: [i128; 39] = pows();
const LIM: i128 = P10[28];
const F10: [f64; 23] = [
    1e0, 1e1, 1e2, 1e3, 1e4, 1e5, 1e6, 1e7, 1e8, 1e9, 1e10, 1e11, 1e12, 1e13, 1e14, 1e15, 1e16, 1e17,
    1e18, 1e19, 1e20, 1e21, 1e22,
];

fn digits(v: i128) -> i32 {
    // v >= 0
    if v == 0 {
        return 1;
    }
    let bits = 128 - v.leading_zeros() as i32;
    let g = ((bits * 1233) >> 12) as usize;
    if g < 39 && v >= P10[g] {
        g as i32 + 1
    } else {
        g as i32
    }
}

fn pow(k: i32) -> i128 {
    if !(0..39).contains(&k) {
        panic!("decimal exponent range");
    }
    P10[k as usize]
}

/// Round |c| * 10^e (plus a non-zero remainder when `sticky`) to 28 digits, half to even.
fn fin(c: i128, e: i32, sticky: bool) -> Dec {
    let a = c.abs();
    if a < LIM && !sticky {
        return Dec { c, e };
    }
    let k = digits(a) - 28;
    assert!(k > 0 || !sticky, "sticky without guard digits");
    if k <= 0 {
        return Dec { c, e };
    }
    let p = pow(k);
    let (mut q, r) = (a / p, a % p);
    let half = p / 2;
    if r > half || r == half && (sticky || q & 1 == 1) {
        q += 1;
    }
    let mut e = e + k;
    if q == LIM {
        q /= 10;
        e += 1;
    }
    Dec { c: if c < 0 { -q } else { q }, e }
}

impl Dec {
    pub const ZERO: Dec = Dec { c: 0, e: 0 };
    pub const fn int(v: i64) -> Dec {
        Dec { c: v as i128, e: 0 }
    }
    pub const fn new(c: i64, e: i32) -> Dec {
        Dec { c: c as i128, e }
    }
    pub fn is_zero(self) -> bool {
        self.c == 0
    }
    fn align(a: Dec, b: Dec) -> (i128, i128, i32) {
        if a.e == b.e {
            return (a.c, b.c, a.e);
        }
        // Exponents follow Python's: event keys can hold the text of a time (see `repr`).
        if a.c == 0 || b.c == 0 {
            let (v, z) = if a.c == 0 { (b, a) } else { (a, b) };
            let k = (v.e - z.e).min(28 - digits(v.c.abs())).max(0);
            let c = v.c * pow(k);
            return if a.c == 0 { (0, c, v.e - k) } else { (c, 0, v.e - k) };
        }
        if a.e > b.e {
            (a.c.checked_mul(pow(a.e - b.e)).expect("decimal overflow"), b.c, b.e)
        } else {
            (a.c, b.c.checked_mul(pow(b.e - a.e)).expect("decimal overflow"), a.e)
        }
    }
    pub fn add(self, o: Dec) -> Dec {
        let (a, b, e) = Dec::align(self, o);
        fin(a.checked_add(b).expect("decimal overflow"), e, false)
    }
    pub fn sub(self, o: Dec) -> Dec {
        self.add(Dec { c: -o.c, e: o.e })
    }
    pub fn mul(self, o: Dec) -> Dec {
        match self.c.checked_mul(o.c) {
            Some(c) => fin(c, self.e + o.e, false),
            None => self.wide(o),
        }
    }
    /// Product of two operands below 10^28 whose exact value needs more than 128 bits.
    fn wide(self, o: Dec) -> Dec {
        let (a, b) = (self.c.abs(), o.c.abs());
        assert!(a <= LIM && b <= LIM, "decimal overflow");
        let (a1, a0, b1, b0) = (a / P10[14], a % P10[14], b / P10[14], b % P10[14]);
        let low = a0 * b0 + (a1 * b0 + a0 * b1) % P10[14] * P10[14];
        let high = a1 * b1 + (a1 * b0 + a0 * b1) / P10[14] + low / LIM;
        let low = low % LIM;
        // high has at least 10 digits here: keep 38 digits and a sticky bit.
        let g = 38 - digits(high);
        let cut = pow(28 - g);
        let c = high * pow(g) + low / cut;
        fin(if (self.c < 0) != (o.c < 0) { -c } else { c }, self.e + o.e + 28 - g, low % cut != 0)
    }
    pub fn muli(self, v: i64) -> Dec {
        self.mul(Dec::int(v))
    }
    pub fn addi(self, v: i64) -> Dec {
        self.add(Dec::int(v))
    }
    pub fn divi(self, v: i64) -> Dec {
        self.div(Dec::int(v))
    }
    pub fn div(self, o: Dec) -> Dec {
        assert!(o.c != 0, "decimal division by zero");
        if self.c == 0 {
            return Dec::ZERO;
        }
        let neg = (self.c < 0) != (o.c < 0);
        let (n, d) = (self.c.abs(), o.c.abs());
        let dd = digits(d);
        let e = self.e - o.e;
        let sign = |q: i128| if neg { -q } else { q };
        if d == P10[(dd - 1) as usize] {
            let mut x = Dec { c: n, e: e - (dd - 1) };
            while x.e < e && x.c % 10 == 0 {
                x.c /= 10;
                x.e += 1;
            }
            return fin(sign(x.c), x.e, false);
        }
        if n % d == 0 {
            return fin(sign(n / d), e, false);
        }
        let s = (29 + dd - digits(n)).max(0);
        let (mut q, mut r) = (0i128, n);
        let mut left = s;
        if digits(n) + s <= 38 {
            let m = n * pow(s);
            q = m / d;
            r = m % d;
        } else {
            q += r / d;
            r %= d;
            while left > 0 {
                let k = left.min(38 - dd);
                let m = r * pow(k);
                q = q.checked_mul(pow(k)).expect("decimal overflow") + m / d;
                r = m % d;
                left -= k;
            }
        }
        if r == 0 {
            let mut x = Dec { c: q, e: e - s };
            for k in [16usize, 8, 4, 2, 1] {
                while x.c % P10[k] == 0 {
                    x.c /= P10[k];
                    x.e += k as i32;
                }
            }
            return fin(sign(x.c), x.e, false);
        }
        fin(sign(q), e - s, true)
    }
    pub fn cmp(self, o: Dec) -> Ordering {
        if self.e == o.e {
            return self.c.cmp(&o.c);
        }
        let (sa, sb) = (self.c.signum(), o.c.signum());
        if sa != sb || sa == 0 {
            return sa.cmp(&sb);
        }
        let (hi, lo, swap) = if self.e > o.e { (self, o, false) } else { (o, self, true) };
        let k = hi.e - lo.e;
        let r = if k < 39 {
            match hi.c.checked_mul(P10[k as usize]) {
                Some(v) => v.cmp(&lo.c),
                None => hi.c.cmp(&0),
            }
        } else {
            hi.c.cmp(&0)
        };
        if swap {
            r.reverse()
        } else {
            r
        }
    }
    pub fn eq(self, o: Dec) -> bool {
        self.cmp(o) == Ordering::Equal
    }
    pub fn lt(self, o: Dec) -> bool {
        self.cmp(o) == Ordering::Less
    }
    pub fn le(self, o: Dec) -> bool {
        self.cmp(o) != Ordering::Greater
    }
    pub fn gt(self, o: Dec) -> bool {
        self.cmp(o) == Ordering::Greater
    }
    pub fn ge(self, o: Dec) -> bool {
        self.cmp(o) != Ordering::Less
    }
    /// Python max(a,b): the first argument wins a tie (same value either way).
    pub fn max(self, o: Dec) -> Dec {
        if o.gt(self) {
            o
        } else {
            self
        }
    }
    pub fn min(self, o: Dec) -> Dec {
        if o.lt(self) {
            o
        } else {
            self
        }
    }
    /// Correctly rounded, as float(Decimal).
    pub fn f64(self) -> f64 {
        if self.c == 0 {
            return 0.0;
        }
        if self.c.unsigned_abs() <= 1 << 53 && (-22..=22).contains(&self.e) {
            let v = self.c as f64;
            return if self.e < 0 { v / F10[-self.e as usize] } else { v * F10[self.e as usize] };
        }
        format!("{}e{}", self.c, self.e).parse().unwrap()
    }
    /// Fast, not correctly rounded. Ordering prefilter only.
    pub fn approx(self) -> f64 {
        let v = self.c as f64;
        if self.e >= 0 {
            v * P10[self.e as usize] as f64
        } else {
            v / P10[(-self.e).min(38) as usize] as f64
        }
    }
    /// Python round(): nearest integer, ties to even.
    pub fn round(self) -> i64 {
        let low = self.floor();
        match self.sub(Dec::int(low)).cmp(Dec { c: 5, e: -1 }) {
            Ordering::Less => low,
            Ordering::Greater => low + 1,
            Ordering::Equal => low + (low & 1),
        }
    }
    pub fn ceil(self) -> i64 {
        let f = self.floor();
        f + Dec::int(f).lt(self) as i64
    }
    pub fn floor(self) -> i64 {
        if self.e >= 0 {
            return (self.c * pow(self.e)) as i64;
        }
        if -self.e > 38 {
            return if self.c < 0 { -1 } else { 0 };
        }
        self.c.div_euclid(pow(-self.e)) as i64
    }
    /// quantize(D('.01'), ROUND_CEILING)
    pub fn ceil2(self) -> Dec {
        if self.e >= -2 {
            return self;
        }
        let p = pow(-self.e - 2);
        let q = self.c.div_euclid(p) + i128::from(self.c.rem_euclid(p) != 0);
        Dec { c: q, e: -2 }
    }
    /// D(str(x)) through the shortest round-trip digits, as Python's repr.
    pub fn of_f64(x: f64) -> Dec {
        assert!(x.is_finite(), "finite number expected");
        Dec::parse(&format!("{:e}", x)).unwrap()
    }
    pub fn parse(s: &str) -> Option<Dec> {
        let s = s.trim();
        let (m, x) = match s.find(['e', 'E']) {
            Some(k) => (&s[..k], s[k + 1..].trim_start_matches('+').parse::<i32>().ok()?),
            None => (s, 0),
        };
        let (neg, m) = match m.strip_prefix('-') {
            Some(r) => (true, r),
            None => (false, m.strip_prefix('+').unwrap_or(m)),
        };
        let (mut c, mut e, mut dot, mut any) = (0i128, x, false, false);
        for b in m.bytes() {
            match b {
                b'0'..=b'9' => {
                    any = true;
                    c = c.checked_mul(10)?.checked_add((b - b'0') as i128)?;
                    if dot {
                        e -= 1;
                    }
                }
                b'.' if !dot => dot = true,
                _ => return None,
            }
        }
        any.then_some(Dec { c: if neg { -c } else { c }, e })
    }
    /// repr(Decimal) in Python, trailing zeros included.
    pub fn repr(self) -> String {
        let s = self.c.unsigned_abs().to_string();
        let left = self.e + s.len() as i32;
        let point = if self.e <= 0 && left > -6 { left } else { 1 };
        let mut t = if point <= 0 {
            format!("0.{}{s}", "0".repeat(-point as usize))
        } else if point as usize >= s.len() {
            format!("{s}{}", "0".repeat(point as usize - s.len()))
        } else {
            format!("{}.{}", &s[..point as usize], &s[point as usize..])
        };
        if left != point {
            t += &format!("E{:+}", left - point);
        }
        format!("Decimal('{}{t}')", if self.c < 0 { "-" } else { "" })
    }
    /// Plain notation without trailing zeros, for the event trace.
    pub fn text(self) -> String {
        if self.c == 0 {
            return "0".into();
        }
        let (mut c, mut e) = (self.c.abs(), self.e);
        while c % 10 == 0 {
            c /= 10;
            e += 1;
        }
        let mut s = c.to_string();
        if e >= 0 {
            s.extend(std::iter::repeat('0').take(e as usize));
        } else {
            let k = -e as usize;
            if s.len() <= k {
                s = "0".repeat(k + 1 - s.len()) + &s;
            }
            s.insert(s.len() - k, '.');
        }
        if self.c < 0 {
            s.insert(0, '-');
        }
        s
    }
}
