//! Faithful binary Luau bytecode parser (versions 3..=14, following `luau-lang/luau`).

use super::container::is_valid_luau_version;

#[derive(Debug, Clone)]
pub enum LuauConst {
    Nil,
    Bool(bool),
    Number(f64),
    Integer(i64),
    String(String),
    Import(Vec<String>),
    Table(Vec<String>),
    Closure(u32),
    Vector(f64, f64, f64),
}

#[derive(Debug, Clone)]
pub struct LuauProto {
    pub index: usize,
    pub max_stack: u8,
    pub num_params: u8,
    pub nups: u8,
    pub is_vararg: u8,
    pub flags: u8,
    pub line_defined: u32,
    pub debug_name: Option<String>,
    pub instructions: Vec<u32>,
    pub constants: Vec<LuauConst>,
    pub child_protos: Vec<u32>,
    pub local_names: Vec<String>,
    pub upvalue_names: Vec<String>,
}

#[derive(Debug, Clone)]
pub struct LuauChunk {
    pub version: u8,
    pub types_version: u8,
    pub strings: Vec<String>,
    pub protos: Vec<LuauProto>,
    pub main_proto: u32,
}

struct Reader<'a> {
    data: &'a [u8],
    pos: usize,
}

impl<'a> Reader<'a> {
    fn new(data: &'a [u8]) -> Self {
        Self { data, pos: 0 }
    }

    fn remaining(&self) -> usize {
        self.data.len().saturating_sub(self.pos)
    }

    fn read_u8(&mut self) -> Result<u8, String> {
        let b = *self
            .data
            .get(self.pos)
            .ok_or_else(|| format!("Unexpected EOF at byte {}", self.pos))?;
        self.pos += 1;
        Ok(b)
    }

    fn read_bytes(&mut self, n: usize) -> Result<&'a [u8], String> {
        let end = self
            .pos
            .checked_add(n)
            .ok_or_else(|| "Bytecode offset overflow".to_owned())?;
        if end > self.data.len() {
            return Err(format!("Unexpected EOF reading {n} bytes at {}", self.pos));
        }
        let slice = &self.data[self.pos..end];
        self.pos = end;
        Ok(slice)
    }

    fn read_u32(&mut self) -> Result<u32, String> {
        let b = self.read_bytes(4)?;
        Ok(u32::from_le_bytes(b.try_into().unwrap()))
    }

    fn read_i32(&mut self) -> Result<i32, String> {
        let b = self.read_bytes(4)?;
        Ok(i32::from_le_bytes(b.try_into().unwrap()))
    }

    fn read_i64(&mut self) -> Result<i64, String> {
        let b = self.read_bytes(8)?;
        Ok(i64::from_le_bytes(b.try_into().unwrap()))
    }

    fn read_f32(&mut self) -> Result<f32, String> {
        let b = self.read_bytes(4)?;
        Ok(f32::from_le_bytes(b.try_into().unwrap()))
    }

    fn read_f64(&mut self) -> Result<f64, String> {
        let b = self.read_bytes(8)?;
        Ok(f64::from_le_bytes(b.try_into().unwrap()))
    }

    fn read_varint(&mut self) -> Result<u32, String> {
        let mut result = 0u32;
        let mut shift = 0u32;
        for _ in 0..5 {
            let byte = self.read_u8()?;
            result |= ((byte & 0x7f) as u32) << shift;
            if (byte & 0x80) == 0 {
                return Ok(result);
            }
            shift += 7;
        }
        Err("Varint exceeds 5 bytes".to_owned())
    }
}

fn resolve_string(strings: &[String], idx: u32) -> Option<String> {
    if idx == 0 {
        None
    } else {
        strings.get((idx - 1) as usize).cloned()
    }
}

fn parse_single_proto(
    index: usize,
    version: u8,
    types_version: u8,
    strings: &[String],
    r: &mut Reader<'_>,
) -> Result<LuauProto, String> {
    let max_stack = r.read_u8()?;
    let num_params = r.read_u8()?;
    let nups = r.read_u8()?;
    let is_vararg = r.read_u8()?;
    let flags = if version >= 4 { r.read_u8()? } else { 0 };

    if version >= 4 && (1..=3).contains(&types_version) {
        let type_size = r.read_varint()? as usize;
        let _ = r.read_bytes(type_size)?;
    }

    let size_code = r.read_varint()? as usize;
    if size_code > 4_000_000 {
        return Err(format!("Proto {index} instruction count too large"));
    }
    let mut instructions = Vec::with_capacity(size_code.min(65536));
    for _ in 0..size_code {
        instructions.push(r.read_u32()?);
    }

    let size_k = r.read_varint()? as usize;
    if size_k > 1_000_000 {
        return Err(format!("Proto {index} constant count too large"));
    }
    let mut constants = Vec::with_capacity(size_k.min(4096));
    for _ in 0..size_k {
        let tag = r.read_u8()?;
        let c = match tag {
            0 => LuauConst::Nil,
            1 => LuauConst::Bool(r.read_u8()? != 0),
            2 => LuauConst::Number(r.read_f64()?),
            3 => {
                let si = r.read_varint()?;
                LuauConst::String(
                    resolve_string(strings, si).unwrap_or_else(|| format!("<str#{si}>")),
                )
            }
            4 => {
                let iid = r.read_u32()?;
                let count = (iid >> 30) as usize;
                let mut parts = Vec::with_capacity(count);
                for shift in [20u32, 10u32, 0u32].into_iter().take(count) {
                    let ki = ((iid >> shift) & 0x3ff) as usize;
                    let part = match constants.get(ki) {
                        Some(LuauConst::String(s)) => s.clone(),
                        _ => format!("k{ki}"),
                    };
                    parts.push(part);
                }
                LuauConst::Import(parts)
            }
            5 => {
                let nkeys = r.read_varint()? as usize;
                let mut keys = Vec::with_capacity(nkeys.min(64));
                for _ in 0..nkeys {
                    let ki = r.read_varint()? as usize;
                    if keys.len() < 64
                        && let Some(LuauConst::String(s)) = constants.get(ki)
                    {
                        keys.push(s.clone());
                    }
                }
                LuauConst::Table(keys)
            }
            6 => LuauConst::Closure(r.read_varint()?),
            7 => {
                let x = r.read_f32()? as f64;
                let y = r.read_f32()? as f64;
                let z = r.read_f32()? as f64;
                let _w = r.read_f32()?;
                LuauConst::Vector(x, y, z)
            }
            8 => {
                // LBC_CONSTANT_TABLE_WITH_CONSTANTS (v7+)
                let nkeys = r.read_varint()? as usize;
                let mut keys = Vec::with_capacity(nkeys.min(64));
                for _ in 0..nkeys {
                    let ki = r.read_varint()? as usize;
                    let _val_idx = r.read_i32()?;
                    if keys.len() < 64
                        && let Some(LuauConst::String(s)) = constants.get(ki)
                    {
                        keys.push(s.clone());
                    }
                }
                LuauConst::Table(keys)
            }
            9 => LuauConst::Integer(r.read_i64()?),
            10 => {
                // LBC_CONSTANT_VECTORD (v13+)
                let x = r.read_f64()?;
                let y = r.read_f64()?;
                let z = r.read_f64()?;
                let _w = r.read_f64()?;
                LuauConst::Vector(x, y, z)
            }
            other => {
                return Err(format!(
                    "Unknown Luau constant tag {other} in proto {index}"
                ));
            }
        };
        constants.push(c);
    }

    let size_p = r.read_varint()? as usize;
    let mut child_protos = Vec::with_capacity(size_p.min(1024));
    for _ in 0..size_p {
        child_protos.push(r.read_varint()?);
    }

    let line_defined = r.read_varint()?;
    let debug_name_idx = r.read_varint()?;
    let debug_name = resolve_string(strings, debug_name_idx);

    let has_lineinfo = r.read_u8()?;
    if has_lineinfo != 0 {
        let linegaplog2 = r.read_u8()? as usize;
        let intervals = if size_code == 0 {
            0
        } else {
            ((size_code - 1) >> linegaplog2.min(24)) + 1
        };
        let _ = r.read_bytes(size_code)?;
        let _ = r.read_bytes(intervals * 4)?;
    }

    let mut local_names = Vec::new();
    let mut upvalue_names = Vec::new();
    let has_debuginfo = r.read_u8()?;
    if has_debuginfo != 0 {
        let nloc = r.read_varint()? as usize;
        for _ in 0..nloc {
            let name_idx = r.read_varint()?;
            let _startpc = r.read_varint()?;
            let _endpc = r.read_varint()?;
            let _reg = r.read_u8()?;
            if let Some(name) = resolve_string(strings, name_idx)
                && local_names.len() < 64
            {
                local_names.push(name);
            }
        }
        let nup = r.read_varint()? as usize;
        for _ in 0..nup {
            let name_idx = r.read_varint()?;
            if let Some(name) = resolve_string(strings, name_idx)
                && upvalue_names.len() < 64
            {
                upvalue_names.push(name);
            }
        }
    }

    Ok(LuauProto {
        index,
        max_stack,
        num_params,
        nups,
        is_vararg,
        flags,
        line_defined,
        debug_name,
        instructions,
        constants,
        child_protos,
        local_names,
        upvalue_names,
    })
}

/// Parses a raw Luau bytecode chunk (versions 3..=14).
pub fn parse_chunk(data: &[u8]) -> Result<LuauChunk, String> {
    let mut r = Reader::new(data);
    let version = r.read_u8()?;
    if !is_valid_luau_version(version) {
        return Err(format!("Unsupported Luau bytecode version {version}"));
    }
    let types_version = if version >= 4 { r.read_u8()? } else { 0 };
    let string_count = r.read_varint()? as usize;
    if string_count > 2_000_000 {
        return Err("String table exceeds safety limit".to_owned());
    }
    let mut strings = Vec::with_capacity(string_count.min(16384));
    for _ in 0..string_count {
        let slen = r.read_varint()? as usize;
        let bytes = r.read_bytes(slen)?;
        strings.push(String::from_utf8_lossy(bytes).into_owned());
    }
    if types_version == 3 {
        while r.remaining() > 0 {
            let idx = r.read_u8()?;
            if idx == 0 {
                break;
            }
            let _name_ref = r.read_varint()?;
        }
    }

    let proto_count = r.read_varint()? as usize;
    if proto_count > 500_000 {
        return Err("Proto count exceeds safety limit".to_owned());
    }
    let mut protos = Vec::with_capacity(proto_count.min(4096));
    for idx in 0..proto_count {
        if version >= 12 {
            // Luau v12+ prepends exact byte length for each serialized proto, allowing
            // resilient isolation even if a single proto carries an experimental tail.
            let proto_size = r.read_varint()? as usize;
            let slice = r.read_bytes(proto_size)?;
            let mut pr = Reader::new(slice);
            if let Ok(proto) = parse_single_proto(idx, version, types_version, &strings, &mut pr) {
                protos.push(proto);
            }
        } else {
            let proto = parse_single_proto(idx, version, types_version, &strings, &mut r)?;
            protos.push(proto);
        }
    }
    let main_proto = if r.remaining() > 0 {
        r.read_varint().unwrap_or(0)
    } else {
        0
    };
    Ok(LuauChunk {
        version,
        types_version,
        strings,
        protos,
        main_proto,
    })
}
