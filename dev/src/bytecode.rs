//! Pure-Rust Luau bytecode utilities (versions 3..=14):
//! - Automatic unpacking of Roblox `RSB1` (XXH32-scrambled & plain) and bare Zstd containers.
//! - Faithful binary parser following `luau-lang/luau` `VM/src/lvmload.cpp` (string table,
//!   userdata type remapping, v12+ `protoSize` prefixes, constants, imports, table templates,
//!   debug names, local/upvalue debug info).
//! - Automatic opcode decode-key detection (`203` Roblox client vs `1` unencoded Luau).
//! - Pass-4 Bytecode Intelligence & Disassembler fallback emitting valid Luau source comments
//!   when every external decompiler refuses a bytecode.

use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;
use std::io::Read;

const MAX_DECOMPRESSED_BYTES: usize = 64 * 1024 * 1024;
const RSB1_MAGIC: &[u8; 4] = b"RSB1";
const ZSTD_MAGIC: &[u8; 4] = &[0x28, 0xB5, 0x2F, 0xFD];

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BytecodeContainer {
    Raw,
    Zstd,
    Rsb1Plain,
    Rsb1Scrambled,
}

impl BytecodeContainer {
    pub fn as_str(self) -> &'static str {
        match self {
            Self::Raw => "raw",
            Self::Zstd => "zstd",
            Self::Rsb1Plain => "rsb1-plain",
            Self::Rsb1Scrambled => "rsb1-scrambled",
        }
    }
}

/// Standard XXHash32 implementation (verified against official test vectors).
pub fn xxh32(input: &[u8], seed: u32) -> u32 {
    const P1: u32 = 0x9E3779B1;
    const P2: u32 = 0x85EBCA77;
    const P3: u32 = 0xC2B2AE3D;
    const P4: u32 = 0x27D4EB2F;
    const P5: u32 = 0x165667B1;

    let mut pos = 0usize;
    let len = input.len();
    let mut h: u32;

    if len >= 16 {
        let mut v1 = seed.wrapping_add(P1).wrapping_add(P2);
        let mut v2 = seed.wrapping_add(P2);
        let mut v3 = seed;
        let mut v4 = seed.wrapping_sub(P1);
        while pos + 16 <= len {
            let r = |off: usize| u32::from_le_bytes(input[off..off + 4].try_into().unwrap());
            v1 = v1
                .wrapping_add(r(pos).wrapping_mul(P2))
                .rotate_left(13)
                .wrapping_mul(P1);
            v2 = v2
                .wrapping_add(r(pos + 4).wrapping_mul(P2))
                .rotate_left(13)
                .wrapping_mul(P1);
            v3 = v3
                .wrapping_add(r(pos + 8).wrapping_mul(P2))
                .rotate_left(13)
                .wrapping_mul(P1);
            v4 = v4
                .wrapping_add(r(pos + 12).wrapping_mul(P2))
                .rotate_left(13)
                .wrapping_mul(P1);
            pos += 16;
        }
        h = v1
            .rotate_left(1)
            .wrapping_add(v2.rotate_left(7))
            .wrapping_add(v3.rotate_left(12))
            .wrapping_add(v4.rotate_left(18));
    } else {
        h = seed.wrapping_add(P5);
    }

    h = h.wrapping_add(len as u32);

    while pos + 4 <= len {
        let lane = u32::from_le_bytes(input[pos..pos + 4].try_into().unwrap());
        h = h
            .wrapping_add(lane.wrapping_mul(P3))
            .rotate_left(17)
            .wrapping_mul(P4);
        pos += 4;
    }

    while pos < len {
        h = h
            .wrapping_add((input[pos] as u32).wrapping_mul(P5))
            .rotate_left(11)
            .wrapping_mul(P1);
        pos += 1;
    }

    h ^= h >> 15;
    h = h.wrapping_mul(P2);
    h ^= h >> 13;
    h = h.wrapping_mul(P3);
    h ^= h >> 16;
    h
}

pub fn is_valid_luau_version(version: u8) -> bool {
    (3..=14).contains(&version) || version == 100
}

fn bounded_zstd_decompress(payload: &[u8]) -> Result<Vec<u8>, String> {
    let mut decoder = zstd::stream::read::Decoder::new(payload)
        .map_err(|e| format!("Zstd decoder init failed: {e}"))?;
    let mut out = Vec::new();
    let mut limited = (&mut decoder).take((MAX_DECOMPRESSED_BYTES as u64) + 1);
    limited
        .read_to_end(&mut out)
        .map_err(|e| format!("Zstd decompression failed: {e}"))?;
    if out.len() > MAX_DECOMPRESSED_BYTES {
        return Err("Decompressed bytecode exceeds 64 MiB safety limit".to_owned());
    }
    Ok(out)
}

fn try_unpack_rsb1_unscrambled(buf: &[u8]) -> Result<Vec<u8>, String> {
    if buf.len() < 9 || &buf[0..4] != RSB1_MAGIC {
        return Err("Missing RSB1 magic".to_owned());
    }
    // Standard RSB1 layout: [RSB1: 4B][uncompressed_size: u32 LE][zstd payload...]
    let expected = u32::from_le_bytes(buf[4..8].try_into().unwrap()) as usize;
    if expected > MAX_DECOMPRESSED_BYTES {
        return Err("RSB1 declared size exceeds 64 MiB safety limit".to_owned());
    }
    if buf.len() >= 12
        && &buf[8..12] == ZSTD_MAGIC
        && let Ok(out) = bounded_zstd_decompress(&buf[8..])
        && !out.is_empty()
        && is_valid_luau_version(out[0])
    {
        return Ok(out);
    }
    // Alternate layout: [RSB1: 4B][zstd payload...]
    if buf.len() >= 8
        && &buf[4..8] == ZSTD_MAGIC
        && let Ok(out) = bounded_zstd_decompress(&buf[4..])
        && !out.is_empty()
        && is_valid_luau_version(out[0])
    {
        return Ok(out);
    }
    Err("RSB1 container did not contain valid Zstd-compressed Luau bytecode".to_owned())
}

fn try_unpack_rsb1_scrambled(raw: &[u8]) -> Result<Vec<u8>, String> {
    if raw.len() < 12 {
        return Err("Buffer too short for scrambled RSB1".to_owned());
    }
    // Roblox RSB1 scrambling:
    //   hash_bytes[i] = raw[i] ^ RSB1_MAGIC[i] (i = 0..4)
    //   unscrambled[i] = raw[i] ^ (hash_bytes[i % 4].wrapping_add((i as u8).wrapping_mul(41)))
    //   xxh32(&unscrambled, 42) == u32::from_le_bytes(hash_bytes)
    let mut hash_bytes = [0u8; 4];
    for i in 0..4 {
        hash_bytes[i] = raw[i] ^ RSB1_MAGIC[i];
        // Undo the `(i * 41)` term for bytes 0..4:
        hash_bytes[i] = hash_bytes[i].wrapping_sub((i as u8).wrapping_mul(41));
    }
    let expected_hash = u32::from_le_bytes(hash_bytes);
    let mut unscrambled = vec![0u8; raw.len()];
    for (i, &b) in raw.iter().enumerate() {
        let mask = hash_bytes[i & 3].wrapping_add((i as u8).wrapping_mul(41));
        unscrambled[i] = b ^ mask;
    }
    if &unscrambled[0..4] != RSB1_MAGIC {
        return Err("Unscrambled header is not RSB1".to_owned());
    }
    let computed = xxh32(&unscrambled, 42);
    if computed != expected_hash {
        return Err("Scrambled RSB1 XXH32 checksum mismatch".to_owned());
    }
    try_unpack_rsb1_unscrambled(&unscrambled)
}

/// Normalizes raw, bare-Zstd, plain-RSB1, or XXH32-scrambled RSB1 bytecode into raw Luau bytecode.
pub fn normalize_bytecode(raw: &[u8]) -> Result<(Vec<u8>, BytecodeContainer), String> {
    if raw.len() < 4 {
        return Err("Bytecode too short (< 4 bytes)".to_owned());
    }
    if raw[0] == 0 {
        return Err("Luau bytecode error chunk (version byte 0)".to_owned());
    }
    // 1) Plain RSB1 container (`RSB1` + size + Zstd).
    if &raw[0..4] == RSB1_MAGIC {
        let unpacked = try_unpack_rsb1_unscrambled(raw)?;
        return Ok((unpacked, BytecodeContainer::Rsb1Plain));
    }
    // 2) Bare Zstd frame.
    if &raw[0..4] == ZSTD_MAGIC {
        let unpacked = bounded_zstd_decompress(raw)?;
        if unpacked.len() >= 4 && is_valid_luau_version(unpacked[0]) {
            return Ok((unpacked, BytecodeContainer::Zstd));
        }
        return Err("Zstd payload did not contain valid Luau bytecode".to_owned());
    }
    // 3) Scrambled RSB1 container (verified cryptographically by XXH32 seed=42).
    if let Ok(unpacked) = try_unpack_rsb1_scrambled(raw) {
        return Ok((unpacked, BytecodeContainer::Rsb1Scrambled));
    }
    // 4) Raw Luau bytecode (`LBC_VERSION` 3..=14 or WIP 100).
    if is_valid_luau_version(raw[0]) {
        return Ok((raw.to_vec(), BytecodeContainer::Raw));
    }
    Err(format!(
        "Unsupported Luau bytecode header byte 0x{:02x} (expected v3..v14 or RSB1/Zstd container)",
        raw[0]
    ))
}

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

const OPCODE_NAMES: &[&str] = &[
    "NOP",
    "BREAK",
    "LOADNIL",
    "LOADB",
    "LOADN",
    "LOADK",
    "MOVE",
    "GETGLOBAL",
    "SETGLOBAL",
    "GETUPVAL",
    "SETUPVAL",
    "CLOSEUPVALS",
    "GETIMPORT",
    "GETTABLE",
    "SETTABLE",
    "GETTABLEKS",
    "SETTABLEKS",
    "GETTABLEN",
    "SETTABLEN",
    "NEWCLOSURE",
    "NAMECALL",
    "CALL",
    "RETURN",
    "JUMP",
    "JUMPBACK",
    "JUMPIF",
    "JUMPIFNOT",
    "JUMPIFEQ",
    "JUMPIFLE",
    "JUMPIFLT",
    "JUMPIFNOTEQ",
    "JUMPIFNOTLE",
    "JUMPIFNOTLT",
    "ADD",
    "SUB",
    "MUL",
    "DIV",
    "MOD",
    "POW",
    "ADDK",
    "SUBK",
    "MULK",
    "DIVK",
    "MODK",
    "POWK",
    "AND",
    "OR",
    "ANDK",
    "ORK",
    "CONCAT",
    "NOT",
    "MINUS",
    "LENGTH",
    "NEWTABLE",
    "DUPTABLE",
    "SETLIST",
    "FORNPREP",
    "FORNLOOP",
    "FORGLOOP",
    "FORGPREP_INEXT",
    "FASTCALL3",
    "FORGPREP_NEXT",
    "NATIVECALL",
    "GETVARARGS",
    "DUPCLOSURE",
    "PREPVARARGS",
    "LOADKX",
    "JUMPX",
    "FASTCALL",
    "COVERAGE",
    "CAPTURE",
    "SUBRK",
    "DIVRK",
    "FASTCALL1",
    "FASTCALL2",
    "FASTCALL2K",
    "FORGPREP",
    "JUMPXEQKNIL",
    "JUMPXEQKB",
    "JUMPXEQKN",
    "JUMPXEQKS",
    "IDIV",
    "IDIVK",
];

fn op_has_aux(op: u8) -> bool {
    matches!(
        op,
        7  // GETGLOBAL
        | 8  // SETGLOBAL
        | 12 // GETIMPORT
        | 15 // GETTABLEKS
        | 16 // SETTABLEKS
        | 20 // NAMECALL
        | 27..=32 // JUMPIF*
        | 53 // NEWTABLE
        | 55 // SETLIST
        | 58 // FORGLOOP
        | 60 // FASTCALL3
        | 66 // LOADKX
        | 74 // FASTCALL2
        | 75 // FASTCALL2K
        | 77..=80 // JUMPXEQK*
    )
}

fn decode_opcode(word: u32, key: u16) -> u8 {
    ((word & 0xff).wrapping_mul(key as u32) & 0xff) as u8
}

/// Automatically detects whether a parsed Luau chunk uses Roblox client opcode encoding (`203`)
/// or unencoded Luau opcodes (`1`).
pub fn detect_decode_key(chunk: &LuauChunk, fallback_roblox_encoded: bool) -> u16 {
    let score_key = |key: u16| -> i64 {
        let mut score = 0i64;
        for proto in chunk.protos.iter().take(64) {
            let code = &proto.instructions;
            if code.is_empty() {
                continue;
            }
            if proto.is_vararg != 0 && decode_opcode(code[0], key) == 65 {
                // PREPVARARGS at pc=0 is a strong indicator.
                score += 8;
            }
            let mut pc = 0usize;
            let mut last_op = 0u8;
            while pc < code.len() {
                let op = decode_opcode(code[pc], key);
                last_op = op;
                if (op as usize) < OPCODE_NAMES.len() {
                    score += 1;
                } else {
                    score -= 6;
                }
                pc += if op_has_aux(op) { 2 } else { 1 };
            }
            if last_op == 22 {
                // RETURN at end of proto is almost universal.
                score += 6;
            }
        }
        score
    };
    let s203 = score_key(203);
    let s1 = score_key(1);
    if s203 > s1 {
        203
    } else if s1 > s203 {
        1
    } else if fallback_roblox_encoded {
        203
    } else {
        1
    }
}

fn sanitize_comment_line(text: &str, max_len: usize) -> String {
    let mut out = String::with_capacity(text.len().min(max_len));
    for ch in text.chars() {
        if out.len() >= max_len {
            out.push_str("...");
            break;
        }
        match ch {
            '\r' | '\n' => out.push(' '),
            c if c.is_control() => {}
            c => out.push(c),
        }
    }
    out
}

/// Pass 4 Fallback: Generates a valid, AI-readable Luau Bytecode Intelligence & Disassembly file
/// when every external decompiler refuses the bytecode.
pub fn render_disasm_fallback(
    chunk: &LuauChunk,
    container: BytecodeContainer,
    decode_key: u16,
    failure_reason: &str,
) -> String {
    let mut out = String::with_capacity(4096);
    let total_insns: usize = chunk.protos.iter().map(|p| p.instructions.len()).sum();

    let _ = writeln!(out, "--!nocheck");
    let _ = writeln!(
        out,
        "-- [Potassium Bytecode Intelligence Fallback — Pass 4 Disassembler]"
    );
    let _ = writeln!(
        out,
        "-- Decompiler refusal: {}",
        sanitize_comment_line(failure_reason, 220)
    );
    let _ = writeln!(
        out,
        "-- Bytecode: v{} (types v{}), container={}, key={}, protos={}, main=proto#{}, insns={}, strings={}",
        chunk.version,
        chunk.types_version,
        container.as_str(),
        decode_key,
        chunk.protos.len(),
        chunk.main_proto,
        total_insns,
        chunk.strings.len()
    );

    // Aggregate imports, Roblox services, asset IDs, and notable strings.
    let mut imports = BTreeSet::new();
    let mut asset_ids = BTreeSet::new();
    let mut services = BTreeSet::new();
    let mut remote_hints = BTreeSet::new();
    let mut table_schemas: BTreeMap<String, usize> = BTreeMap::new();

    const KNOWN_SERVICES: &[&str] = &[
        "ReplicatedStorage",
        "Players",
        "Workspace",
        "RunService",
        "UserInputService",
        "ContextActionService",
        "TweenService",
        "CollectionService",
        "SoundService",
        "Debris",
        "HttpService",
        "MarketplaceService",
        "TeleportService",
        "DataStoreService",
        "ProximityPromptService",
        "Lighting",
        "StarterGui",
        "StarterPlayer",
        "PhysicsService",
        "PathfindingService",
        "TextChatService",
        "GuiService",
    ];
    const REMOTE_KEYWORDS: &[&str] = &[
        "FireServer",
        "InvokeServer",
        "FireClient",
        "FireAllClients",
        "OnClientEvent",
        "OnServerEvent",
        "OnClientInvoke",
        "OnServerInvoke",
    ];

    for s in &chunk.strings {
        if s.contains("rbxassetid://") || s.contains("http://") || s.contains("https://") {
            asset_ids.insert(sanitize_comment_line(s, 96));
        }
        if KNOWN_SERVICES.contains(&s.as_str()) {
            services.insert(s.as_str());
        }
        if REMOTE_KEYWORDS.contains(&s.as_str())
            || (s.len() <= 48 && (s.ends_with("Event") || s.ends_with("Remote")))
        {
            remote_hints.insert(sanitize_comment_line(s, 64));
        }
    }

    for proto in &chunk.protos {
        for c in &proto.constants {
            match c {
                LuauConst::Import(parts) if !parts.is_empty() => {
                    imports.insert(parts.join("."));
                }
                LuauConst::Table(keys) if !keys.is_empty() => {
                    let key_sig = keys
                        .iter()
                        .take(8)
                        .map(|k| sanitize_comment_line(k, 24))
                        .collect::<Vec<_>>()
                        .join(", ");
                    *table_schemas.entry(key_sig).or_insert(0) += 1;
                }
                _ => {}
            }
        }
    }

    if !services.is_empty() {
        let _ = writeln!(out, "--");
        let _ = writeln!(
            out,
            "-- Services referenced ({}): {}",
            services.len(),
            services.into_iter().collect::<Vec<_>>().join(", ")
        );
    }
    if !remote_hints.is_empty() {
        let _ = writeln!(
            out,
            "-- Remote/Event hints ({}): {}",
            remote_hints.len(),
            remote_hints
                .iter()
                .take(40)
                .cloned()
                .collect::<Vec<_>>()
                .join(", ")
        );
    }
    if !imports.is_empty() {
        let _ = writeln!(
            out,
            "-- Global imports ({}): {}",
            imports.len(),
            imports
                .iter()
                .take(60)
                .cloned()
                .collect::<Vec<_>>()
                .join(", ")
        );
    }
    if !asset_ids.is_empty() {
        let _ = writeln!(out, "-- Asset/URL literals ({}):", asset_ids.len());
        for a in asset_ids.iter().take(30) {
            let _ = writeln!(out, "--   {a}");
        }
    }
    if !table_schemas.is_empty() {
        let _ = writeln!(
            out,
            "-- Table templates ({} unique shapes):",
            table_schemas.len()
        );
        for (shape, cnt) in table_schemas.iter().take(20) {
            let _ = writeln!(out, "--   [{cnt}x] {{{shape}}}");
        }
    }

    // Readable string constants preview (skipping huge binary blobs).
    let printable_strings: Vec<String> = chunk
        .strings
        .iter()
        .filter(|s| !s.is_empty() && s.len() <= 96 && !s.chars().any(|c| c.is_control()))
        .take(120)
        .map(|s| sanitize_comment_line(s, 80))
        .collect();
    if !printable_strings.is_empty() {
        let _ = writeln!(out, "--");
        let _ = writeln!(
            out,
            "-- String constants ({} shown / {} total): {}",
            printable_strings.len(),
            chunk.strings.len(),
            printable_strings.join(" | ")
        );
    }

    // Prototype map & compact disassembly for up to 32 protos.
    let _ = writeln!(out, "--");
    let _ = writeln!(
        out,
        "-- Prototypes ({} shown / {} total):",
        chunk.protos.len().min(32),
        chunk.protos.len()
    );
    for proto in chunk.protos.iter().take(32) {
        let name = proto.debug_name.as_deref().unwrap_or("<anonymous>");
        let native_tag = if (proto.flags & 0x01) != 0 {
            " @native"
        } else {
            ""
        };
        let main_tag = if proto.index == chunk.main_proto as usize {
            " [MAIN]"
        } else {
            ""
        };
        let _ = writeln!(
            out,
            "--   proto#{} `{}`{}{} line={} params={} nups={} stack={} insns={} consts={}",
            proto.index,
            sanitize_comment_line(name, 48),
            native_tag,
            main_tag,
            proto.line_defined,
            proto.num_params,
            proto.nups,
            proto.max_stack,
            proto.instructions.len(),
            proto.constants.len()
        );
        if !proto.local_names.is_empty() {
            let _ = writeln!(
                out,
                "--     locals: {}",
                proto
                    .local_names
                    .iter()
                    .take(16)
                    .map(|s| sanitize_comment_line(s, 24))
                    .collect::<Vec<_>>()
                    .join(", ")
            );
        }
        if !proto.upvalue_names.is_empty() {
            let _ = writeln!(
                out,
                "--     upvalues: {}",
                proto
                    .upvalue_names
                    .iter()
                    .take(16)
                    .map(|s| sanitize_comment_line(s, 24))
                    .collect::<Vec<_>>()
                    .join(", ")
            );
        }
        // Emit compact decoded disassembly for first 24 instructions of each shown proto.
        let mut pc = 0usize;
        let mut emitted = 0usize;
        while pc < proto.instructions.len() && emitted < 24 {
            let word = proto.instructions[pc];
            let op = decode_opcode(word, decode_key);
            let op_name = OPCODE_NAMES.get(op as usize).copied().unwrap_or("OP_UNK");
            let a = (word >> 8) & 0xff;
            let b = (word >> 16) & 0xff;
            let c = (word >> 24) & 0xff;
            let d = (word >> 16) as i16;
            let has_aux = op_has_aux(op) && pc + 1 < proto.instructions.len();
            let aux_str = if has_aux {
                let aux = proto.instructions[pc + 1];
                let k_hint = match op {
                    12 => match proto.constants.get(d as usize) {
                        Some(LuauConst::Import(parts)) => format!(" ; {}", parts.join(".")),
                        _ => String::new(),
                    },
                    7 | 8 | 15 | 16 | 20 => match proto.constants.get(aux as usize) {
                        Some(LuauConst::String(s)) => {
                            format!(" ; \"{}\"", sanitize_comment_line(s, 36))
                        }
                        _ => String::new(),
                    },
                    _ => String::new(),
                };
                format!(" aux=0x{aux:08x}{k_hint}")
            } else {
                String::new()
            };
            let _ = writeln!(
                out,
                "--     {pc:04}: {op_name:<14} A={a} B={b} C={c} D={d}{aux_str}"
            );
            pc += if has_aux { 2 } else { 1 };
            emitted += 1;
        }
    }

    let _ = writeln!(out, "return nil");
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn xxh32_matches_official_reference_vectors() {
        assert_eq!(xxh32(b"", 0), 0x02CC5D05);
        assert_eq!(xxh32(b"abc", 0), 0x32D153FF);
        assert_eq!(
            xxh32(b"Nobody inspects the spammish repetition", 0),
            0xE2293B2F
        );
    }

    #[test]
    fn unpacks_plain_rsb1_scrambled_rsb1_and_zstd() {
        let smoke_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/native-export-smoke/bytecode/smoke2.bin");
        let raw = std::fs::read(&smoke_path).unwrap();

        // 1) Raw passthrough
        let (norm, kind) = normalize_bytecode(&raw).unwrap();
        assert_eq!(kind, BytecodeContainer::Raw);
        assert_eq!(norm, raw);

        // 2) Bare Zstd
        let zstd_blob = zstd::bulk::compress(&raw, 1).unwrap();
        let (norm_z, kind_z) = normalize_bytecode(&zstd_blob).unwrap();
        assert_eq!(kind_z, BytecodeContainer::Zstd);
        assert_eq!(norm_z, raw);

        // 3) Plain RSB1
        let mut rsb1 = Vec::new();
        rsb1.extend_from_slice(RSB1_MAGIC);
        rsb1.extend_from_slice(&(raw.len() as u32).to_le_bytes());
        rsb1.extend_from_slice(&zstd_blob);
        let (norm_p, kind_p) = normalize_bytecode(&rsb1).unwrap();
        assert_eq!(kind_p, BytecodeContainer::Rsb1Plain);
        assert_eq!(norm_p, raw);

        // 4) XXH32-scrambled RSB1 (exact Roblox client format)
        let hash = xxh32(&rsb1, 42);
        let hash_bytes = hash.to_le_bytes();
        let mut scrambled = vec![0u8; rsb1.len()];
        for (i, &b) in rsb1.iter().enumerate() {
            let mask = hash_bytes[i & 3].wrapping_add((i as u8).wrapping_mul(41));
            scrambled[i] = b ^ mask;
        }
        let (norm_s, kind_s) = normalize_bytecode(&scrambled).unwrap();
        assert_eq!(kind_s, BytecodeContainer::Rsb1Scrambled);
        assert_eq!(norm_s, raw);
    }

    #[test]
    fn parses_real_luau_v14_fixture_and_renders_pass4_disasm() {
        let smoke_path = std::path::Path::new(env!("CARGO_MANIFEST_DIR"))
            .join("tests/fixtures/native-export-smoke/bytecode/smoke2.bin");
        let raw = std::fs::read(&smoke_path).unwrap();
        let chunk = parse_chunk(&raw).unwrap();
        assert_eq!(chunk.version, 14);
        assert_eq!(chunk.types_version, 3);
        assert_eq!(chunk.protos.len(), 5);
        assert!(chunk.strings.contains(&"ipairs".to_owned()));
        assert!(chunk.strings.contains(&"print".to_owned()));

        let key = detect_decode_key(&chunk, true);
        let disasm =
            render_disasm_fallback(&chunk, BytecodeContainer::Raw, key, "simulated refusal");
        assert!(disasm.contains("--!nocheck"));
        assert!(disasm.contains("Pass 4 Disassembler"));
        assert!(disasm.contains("ipairs"));
        assert!(disasm.contains("proto#0"));
        assert!(disasm.ends_with("return nil\n"));
    }
}
