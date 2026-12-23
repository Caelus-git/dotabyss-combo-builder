//! Decoder of the tagged export written by native_export.enc.
use crate::dec::Dec;

pub enum Val {
    None,
    Int(i64),
    Float(f64),
    Str(String),
    List(Vec<Val>),
}

pub type Res<T> = Result<T, String>;

fn take<'a>(b: &mut &'a [u8], n: usize) -> Res<&'a [u8]> {
    if b.len() < n {
        return Err("export truncated".into());
    }
    let (a, r) = b.split_at(n);
    *b = r;
    Ok(a)
}

fn one(b: &mut &[u8], depth: usize) -> Res<Val> {
    if depth > 32 {
        return Err("export depth".into());
    }
    let tag = take(b, 1)?[0];
    Ok(match tag {
        b'N' => Val::None,
        b'i' => Val::Int(i64::from_le_bytes(take(b, 8)?.try_into().unwrap())),
        b'f' => Val::Float(f64::from_le_bytes(take(b, 8)?.try_into().unwrap())),
        b's' | b'l' => {
            let n = u32::from_le_bytes(take(b, 4)?.try_into().unwrap()) as usize;
            if tag == b's' {
                Val::Str(String::from_utf8(take(b, n)?.to_vec()).map_err(|e| e.to_string())?)
            } else {
                let mut v = Vec::with_capacity(n.min(1 << 12));
                for _ in 0..n {
                    v.push(one(b, depth + 1)?);
                }
                Val::List(v)
            }
        }
        _ => return Err("export tag".into()),
    })
}

pub fn decode(mut b: &[u8]) -> Res<Val> {
    let v = one(&mut b, 0)?;
    if b.is_empty() {
        Ok(v)
    } else {
        Err("export tail".into())
    }
}

impl Val {
    pub fn none(&self) -> bool {
        matches!(self, Val::None)
    }
    pub fn i(&self) -> Res<i64> {
        match self {
            Val::Int(v) => Ok(*v),
            _ => Err("integer field".into()),
        }
    }
    pub fn u(&self) -> Res<usize> {
        usize::try_from(self.i()?).map_err(|_| "index field".into())
    }
    pub fn b(&self) -> Res<bool> {
        Ok(self.i()? != 0)
    }
    /// Python float arithmetic promotes int operands exactly.
    pub fn f(&self) -> Res<f64> {
        match self {
            Val::Float(v) => Ok(*v),
            Val::Int(v) if v.abs() < 1 << 53 => Ok(*v as f64),
            _ => Err("float field".into()),
        }
    }
    pub fn s(&self) -> Res<&str> {
        match self {
            Val::Str(v) => Ok(v),
            _ => Err("string field".into()),
        }
    }
    pub fn d(&self) -> Res<Dec> {
        match self {
            Val::Str(v) => Dec::parse(v).ok_or_else(|| format!("decimal field {v}")),
            Val::Int(v) => Ok(Dec::int(*v)),
            _ => Err("decimal field".into()),
        }
    }
    pub fn l(&self) -> Res<&[Val]> {
        match self {
            Val::List(v) => Ok(v),
            _ => Err("list field".into()),
        }
    }
    pub fn at(&self, k: usize) -> Res<&Val> {
        self.l()?.get(k).ok_or_else(|| format!("missing field {k}"))
    }
    pub fn opt<T>(&self, mut f: impl FnMut(&Val) -> Res<T>) -> Res<Option<T>> {
        if self.none() {
            Ok(None)
        } else {
            f(self).map(Some)
        }
    }
    pub fn map<T>(&self, f: impl FnMut(&Val) -> Res<T>) -> Res<Vec<T>> {
        self.l()?.iter().map(f).collect()
    }
}
