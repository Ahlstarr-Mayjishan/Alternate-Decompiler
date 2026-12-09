//! Roblox `RSB1` (plain & XXH32-scrambled) and bare `Zstd` bytecode container unpacking.

use std::io::Read;

const MAX_DECOMPRESSED_BYTES: usize = 64 * 1024 * 1024;
pub(crate) const RSB1_MAGIC: &[u8; 4] = b"RSB1";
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
