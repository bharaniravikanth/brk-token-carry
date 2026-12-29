// Minimal pure-std RFC 8259 JSON parser and serializer.
use std::collections::BTreeMap;

#[derive(Clone, Debug, PartialEq)]
pub enum Val {
    Null,
    Bool(bool),
    Num(f64),
    Str(String),
    Arr(Vec<Val>),
    Obj(BTreeMap<String, Val>),
}

impl Val {
    pub fn as_str(&self) -> Option<&str> {
        if let Val::Str(s) = self { Some(s) } else { None }
    }
    pub fn as_f64(&self) -> Option<f64> {
        if let Val::Num(n) = self { Some(*n) } else { None }
    }
    pub fn as_bool(&self) -> Option<bool> {
        if let Val::Bool(b) = self { Some(*b) } else { None }
    }
    pub fn as_obj(&self) -> Option<&BTreeMap<String, Val>> {
        if let Val::Obj(m) = self { Some(m) } else { None }
    }
    pub fn as_obj_mut(&mut self) -> Option<&mut BTreeMap<String, Val>> {
        if let Val::Obj(m) = self { Some(m) } else { None }
    }
    pub fn as_arr(&self) -> Option<&Vec<Val>> {
        if let Val::Arr(a) = self { Some(a) } else { None }
    }
    pub fn get(&self, k: &str) -> Option<&Val> {
        self.as_obj().and_then(|m| m.get(k))
    }
    pub fn str_or<'a>(&'a self, k: &str, def: &'a str) -> &'a str {
        self.get(k).and_then(|v| v.as_str()).filter(|s| !s.is_empty()).unwrap_or(def)
    }
    pub fn i64_or(&self, k: &str, def: i64) -> i64 {
        self.get(k).and_then(|v| v.as_f64()).map(|n| n as i64).unwrap_or(def)
    }
    pub fn bool_or(&self, k: &str, def: bool) -> bool {
        self.get(k).and_then(|v| v.as_bool()).unwrap_or(def)
    }
}

struct Parser<'a> {
    b: &'a [u8],
    pos: usize,
}

impl<'a> Parser<'a> {
    fn skip_ws(&mut self) {
        while self.pos < self.b.len() && matches!(self.b[self.pos], b' ' | b'\t' | b'\r' | b'\n') {
            self.pos += 1;
        }
    }
    fn parse_val(&mut self) -> Result<Val, String> {
        self.skip_ws();
        let ch = *self.b.get(self.pos).ok_or("unexpected EOF")?;
        match ch {
            b'{' => self.parse_obj(),
            b'[' => self.parse_arr(),
            b'"' => self.parse_str().map(Val::Str),
            b't' => self.lit("true", Val::Bool(true)),
            b'f' => self.lit("false", Val::Bool(false)),
            b'n' => self.lit("null", Val::Null),
            b'-' | b'0'..=b'9' => self.parse_num(),
            _ => Err(format!("unexpected char at {}", self.pos)),
        }
    }
    fn lit(&mut self, s: &str, v: Val) -> Result<Val, String> {
        if self.b[self.pos..].starts_with(s.as_bytes()) {
            self.pos += s.len();
            Ok(v)
        } else {
            Err(format!("expected {s} at {}", self.pos))
        }
    }
    fn parse_obj(&mut self) -> Result<Val, String> {
        self.pos += 1;
        let mut map = BTreeMap::new();
        self.skip_ws();
        if self.b.get(self.pos) == Some(&b'}') {
            self.pos += 1;
            return Ok(Val::Obj(map));
        }
        loop {
            self.skip_ws();
            let k = self.parse_str()?;
            self.skip_ws();
            if self.b.get(self.pos) != Some(&b':') {
                return Err("expected ':'".into());
            }
            self.pos += 1;
            let v = self.parse_val()?;
            map.insert(k, v);
            self.skip_ws();
            match self.b.get(self.pos) {
                Some(b',') => self.pos += 1,
                Some(b'}') => { self.pos += 1; return Ok(Val::Obj(map)); }
                _ => return Err("expected ',' or '}'".into()),
            }
        }
    }
    fn parse_arr(&mut self) -> Result<Val, String> {
        self.pos += 1;
        let mut arr = Vec::new();
        self.skip_ws();
        if self.b.get(self.pos) == Some(&b']') {
            self.pos += 1;
            return Ok(Val::Arr(arr));
        }
        loop {
            arr.push(self.parse_val()?);
            self.skip_ws();
            match self.b.get(self.pos) {
                Some(b',') => self.pos += 1,
                Some(b']') => { self.pos += 1; return Ok(Val::Arr(arr)); }
                _ => return Err("expected ',' or ']'".into()),
            }
        }
    }
    fn parse_str(&mut self) -> Result<String, String> {
        if self.b.get(self.pos) != Some(&b'"') {
            return Err("expected '\"'".into());
        }
        self.pos += 1;
        let mut out = String::new();
        while self.pos < self.b.len() {
            let c = self.b[self.pos];
            self.pos += 1;
            if c == b'"' { return Ok(out); }
            if c == b'\\' {
                let e = *self.b.get(self.pos).ok_or("bad escape")?;
                self.pos += 1;
                match e {
                    b'"' => out.push('"'),
                    b'\\' => out.push('\\'),
                    b'/' => out.push('/'),
                    b'b' => out.push('\u{0008}'),
                    b'f' => out.push('\u{000c}'),
                    b'n' => out.push('\n'),
                    b'r' => out.push('\r'),
                    b't' => out.push('\t'),
                    b'u' => {
                        let hex = std::str::from_utf8(self.b.get(self.pos..self.pos + 4).ok_or("bad \\u")?)
                            .map_err(|_| "bad utf8")?;
                        self.pos += 4;
                        let code = u32::from_str_radix(hex, 16).map_err(|_| "bad hex")?;
                        if let Some(ch) = char::from_u32(code) { out.push(ch); }
                    }
                    _ => out.push(e as char),
                }
            } else {
                // Consume UTF-8 sequence starting at self.pos - 1
                let start = self.pos - 1;
                let width = if c < 0x80 { 1 } else if c & 0xE0 == 0xC0 { 2 } else if c & 0xF0 == 0xE0 { 3 } else { 4 };
                let end = (start + width).min(self.b.len());
                let s = std::str::from_utf8(&self.b[start..end]).map_err(|_| "invalid utf8")?;
                out.push_str(s);
                self.pos = end;
            }
        }
        Err("unterminated string".into())
    }
    fn parse_num(&mut self) -> Result<Val, String> {
        let start = self.pos;
        if self.b.get(self.pos) == Some(&b'-') { self.pos += 1; }
        while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() { self.pos += 1; }
        if self.b.get(self.pos) == Some(&b'.') {
            self.pos += 1;
            while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() { self.pos += 1; }
        }
        if matches!(self.b.get(self.pos), Some(b'e' | b'E')) {
            self.pos += 1;
            if matches!(self.b.get(self.pos), Some(b'+' | b'-')) { self.pos += 1; }
            while self.pos < self.b.len() && self.b[self.pos].is_ascii_digit() { self.pos += 1; }
        }
        let s = std::str::from_utf8(&self.b[start..self.pos]).map_err(|_| "bad num")?;
        s.parse::<f64>().map(Val::Num).map_err(|_| "invalid number".into())
    }
}

pub fn parse(s: &str) -> Result<Val, String> {
    let mut p = Parser { b: s.as_bytes(), pos: 0 };
    p.parse_val()
}

pub fn escape_str(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '"' => out.push_str("\\\""),
            '\\' => out.push_str("\\\\"),
            '\u{0008}' => out.push_str("\\b"),
            '\u{000c}' => out.push_str("\\f"),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if (c as u32) < 0x20 => out.push_str(&format!("\\u{:04x}", c as u32)),
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

pub fn stringify(v: &Val) -> String {
    let mut out = String::new();
    write_val(&mut out, v, None, 0);
    out
}

pub fn stringify_pretty(v: &Val) -> String {
    let mut out = String::new();
    write_val(&mut out, v, Some(2), 0);
    out
}

fn write_val(out: &mut String, v: &Val, indent: Option<usize>, depth: usize) {
    match v {
        Val::Null => out.push_str("null"),
        Val::Bool(b) => out.push_str(if *b { "true" } else { "false" }),
        Val::Num(n) => {
            if n.fract() == 0.0 && n.abs() < 9e15 {
                out.push_str(&format!("{}", *n as i64));
            } else {
                out.push_str(&format!("{n}"));
            }
        }
        Val::Str(s) => out.push_str(&escape_str(s)),
        Val::Arr(arr) => {
            if arr.is_empty() { out.push_str("[]"); return; }
            out.push('[');
            for (i, it) in arr.iter().enumerate() {
                if i > 0 { out.push(','); }
                if let Some(sp) = indent { out.push('\n'); out.push_str(&" ".repeat(sp * (depth + 1))); }
                write_val(out, it, indent, depth + 1);
            }
            if let Some(sp) = indent { out.push('\n'); out.push_str(&" ".repeat(sp * depth)); }
            out.push(']');
        }
        Val::Obj(map) => {
            if map.is_empty() { out.push_str("{}"); return; }
            out.push('{');
            for (i, (k, val)) in map.iter().enumerate() {
                if i > 0 { out.push(','); }
                if let Some(sp) = indent { out.push('\n'); out.push_str(&" ".repeat(sp * (depth + 1))); }
                out.push_str(&escape_str(k));
                out.push_str(if indent.is_some() { ": " } else { ":" });
                write_val(out, val, indent, depth + 1);
            }
            if let Some(sp) = indent { out.push('\n'); out.push_str(&" ".repeat(sp * depth)); }
            out.push('}');
        }
    }
}

pub fn obj(pairs: Vec<(&str, Val)>) -> Val {
    let mut m = BTreeMap::new();
    for (k, v) in pairs { m.insert(k.to_string(), v); }
    Val::Obj(m)
}
