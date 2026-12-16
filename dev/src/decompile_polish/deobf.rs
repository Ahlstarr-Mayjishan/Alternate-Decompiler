//! Pragmatic, deterministic deobfuscation fingerprinting & safe literal decoding helpers.
//!
//! Intentionally stays strictly in reliable static analysis (zero brittle VM execution):
//! - Identifies common Luau obfuscator signatures (Luraph, MoonSec v2/v3, IronBrew/PSU,
//!   Prometheus, or custom byte-array/XOR wrappers).
//! - Safely annotates decimal/hex byte-escaped printable ASCII string literals
//!   (e.g. `"\072\101\108\108\111"` -> `"\072\101\108\108\111" --[[ "Hello" ]]`)
//!   and constant `bit32.bxor(a, b)` calls without modifying runtime semantics.

use super::cleanup::{block_comment, floor_char_boundary, starts_with_block_comment};
use super::lexer::{Token, TokenKind, unquote_simple_string};
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ObfuscationFingerprint {
    pub detected: bool,
    pub family: String,
    pub confidence: String,
    pub indicators: Vec<String>,
}

/// Detect common Roblox Luau obfuscator fingerprints deterministically.
pub fn detect_obfuscation_fingerprint(src: &str) -> ObfuscationFingerprint {
    let head = &src[..floor_char_boundary(src, 2000)];
    let mut indicators = Vec::new();
    let mut family = "none";
    let mut confidence = "none";

    if head.contains("Luraph") || head.contains("luraph") || src.contains("LPH_") {
        family = "Luraph";
        confidence = "high";
        indicators.push("Luraph banner or LPH_* macro marker".into());
    } else if head.contains("MoonSec")
        || head.contains("This file was protected using MoonSec")
        || (src.contains("bit32.bxor")
            && src.contains("getfenv")
            && src.contains("string.sub")
            && src.lines().count() <= 15
            && src.len() > 8000)
    {
        family = "MoonSec";
        confidence = if head.contains("MoonSec") {
            "high"
        } else {
            "medium"
        };
        indicators.push("MoonSec header or single-line VM loader signature".into());
    } else if head.contains("IronBrew") || head.contains("PSU") || src.contains("SynapseXen") {
        family = "IronBrew/PSU/Xen";
        confidence = "high";
        indicators.push("IronBrew/PSU/Xen signature".into());
    } else if head.contains("Prometheus") || head.contains("WeAreDevs Obfuscator") {
        family = "Prometheus";
        confidence = "high";
        indicators.push("Prometheus obfuscator marker".into());
    }

    // Generic heuristic signals even when banner is stripped
    let line_count = src.lines().count().max(1);
    let max_line = src.lines().map(str::len).max().unwrap_or(0);
    if max_line >= 4000 && line_count <= 25 {
        indicators.push(format!(
            "Minified/flattened single-line payload (max line {max_line} bytes)"
        ));
    }
    let esc_count =
        src.matches("\\0").count() + src.matches("\\1").count() + src.matches("\\x").count();
    if esc_count >= 24 {
        indicators.push(format!(
            "Heavy byte-escaped string literals ({esc_count} escapes)"
        ));
    }
    if src.contains("getfenv") && src.contains("bit32.bxor") && src.contains("string.char") {
        indicators.push(
            "Combines getfenv + bit32.bxor + string.char (typical string-table decryptor)".into(),
        );
    }

    if family == "none" && indicators.len() >= 2 {
        family = "Custom-Obfuscator";
        confidence = "medium";
    }

    ObfuscationFingerprint {
        detected: family != "none",
        family: family.to_owned(),
        confidence: confidence.to_owned(),
        indicators,
    }
}

/// Decode a Luau string literal containing >= 3 decimal (`\072`) or hex (`\x48`) byte escapes
/// into printable ASCII if and only if the full decoded string is clean printable ASCII.
fn decode_escaped_string_literal(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    if bytes.len() < 8 {
        return None;
    }
    let q = bytes[0];
    if (q != b'"' && q != b'\'') || bytes[bytes.len() - 1] != q {
        return None;
    }
    let inner = &bytes[1..bytes.len() - 1];
    let mut out = Vec::with_capacity(inner.len());
    let mut escape_hits = 0usize;
    let mut i = 0usize;
    while i < inner.len() {
        if inner[i] == b'\\' && i + 1 < inner.len() {
            let nxt = inner[i + 1];
            if nxt == b'x' && i + 3 < inner.len() {
                let hex_str = std::str::from_utf8(&inner[i + 2..i + 4]).ok()?;
                let val = u8::from_str_radix(hex_str, 16).ok()?;
                if !(32..=126).contains(&val) {
                    return None;
                }
                out.push(val);
                escape_hits += 1;
                i += 4;
                continue;
            } else if nxt.is_ascii_digit() {
                let mut end = i + 2;
                while end < inner.len() && end < i + 4 && inner[end].is_ascii_digit() {
                    end += 1;
                }
                let dec_str = std::str::from_utf8(&inner[i + 1..end]).ok()?;
                let val = dec_str.parse::<u16>().ok()?;
                if !(32..=126).contains(&val) {
                    return None;
                }
                out.push(val as u8);
                escape_hits += 1;
                i = end;
                continue;
            } else {
                return None;
            }
        }
        if !(32..=126).contains(&inner[i]) {
            return None;
        }
        out.push(inner[i]);
        i += 1;
    }
    if escape_hits >= 3 && (3..=96).contains(&out.len()) {
        String::from_utf8(out).ok()
    } else {
        None
    }
}

fn parse_luau_u32(s: &str) -> Option<u32> {
    let cleaned = s.replace('_', "");
    if let Some(hex) = cleaned
        .strip_prefix("0x")
        .or_else(|| cleaned.strip_prefix("0X"))
    {
        u32::from_str_radix(hex, 16).ok()
    } else if let Some(bin) = cleaned
        .strip_prefix("0b")
        .or_else(|| cleaned.strip_prefix("0B"))
    {
        u32::from_str_radix(bin, 2).ok()
    } else {
        cleaned.parse::<u32>().ok()
    }
}

/// Non-destructively annotate byte-escaped string literals (`"\072\101\108\108\111"` -> `--[[ "Hello" ]]`)
/// and constant `bit32.bxor(a, b)` calls (`--[[ 97 ]]`) so obfuscated constants become readable
/// without altering runtime execution.
pub fn annotate_obfuscated_literals(src: &str, tokens: &[Token]) -> (String, usize) {
    let sig: Vec<usize> = tokens
        .iter()
        .enumerate()
        .filter(|(_, t)| !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment))
        .map(|(i, _)| i)
        .collect();

    let mut insertions: Vec<(usize, String)> = Vec::new();
    let mut i = 0usize;
    while i < sig.len() && insertions.len() < 200 {
        let tok = &tokens[sig[i]];
        if tok.kind == TokenKind::String
            && let Some(decoded) = decode_escaped_string_literal(tok.slice(src))
        {
            let trailing = &src[tok.end..floor_char_boundary(src, tok.end + 12)];
            if !starts_with_block_comment(trailing) {
                let safe = decoded.replace('"', "\\\"");
                insertions.push((
                    tok.end,
                    format!(" {}", block_comment(&format!("\"{safe}\""))),
                ));
            }
            i += 1;
            continue;
        }
        // Constant `bit32.bxor(num1, num2)` folding annotation
        if i + 7 < sig.len()
            && tokens[sig[i]].slice(src) == "bit32"
            && tokens[sig[i + 1]].slice(src) == "."
            && tokens[sig[i + 2]].slice(src) == "bxor"
            && tokens[sig[i + 3]].slice(src) == "("
            && tokens[sig[i + 4]].kind == TokenKind::Number
            && tokens[sig[i + 5]].slice(src) == ","
            && tokens[sig[i + 6]].kind == TokenKind::Number
            && tokens[sig[i + 7]].slice(src) == ")"
            && let (Some(a), Some(b)) = (
                parse_luau_u32(tokens[sig[i + 4]].slice(src)),
                parse_luau_u32(tokens[sig[i + 6]].slice(src)),
            )
        {
            let end_pos = tokens[sig[i + 7]].end;
            let trailing = &src[end_pos..floor_char_boundary(src, end_pos + 12)];
            if !starts_with_block_comment(trailing) {
                let val = a ^ b;
                let char_hint = if (32..=126).contains(&val) {
                    format!(" '{}'", (val as u8) as char)
                } else {
                    String::new()
                };
                insertions.push((
                    end_pos,
                    format!(" {}", block_comment(&format!("{val}{char_hint}"))),
                ));
            }
            i += 8;
            continue;
        }
        // Static `table.concat({"a", "b", "c"})` folding annotation
        if i + 6 < sig.len()
            && tokens[sig[i]].slice(src) == "table"
            && tokens[sig[i + 1]].slice(src) == "."
            && tokens[sig[i + 2]].slice(src) == "concat"
            && tokens[sig[i + 3]].slice(src) == "("
            && tokens[sig[i + 4]].slice(src) == "{"
        {
            let mut p = i + 5;
            let mut parts: Vec<String> = Vec::new();
            let mut ok = true;
            while p < sig.len() && tokens[sig[p]].slice(src) != "}" {
                if tokens[sig[p]].kind == TokenKind::String
                    && let Some(part) = unquote_simple_string(tokens[sig[p]].slice(src))
                {
                    parts.push(part);
                    p += 1;
                    if p < sig.len() && matches!(tokens[sig[p]].slice(src), "," | ";") {
                        p += 1;
                    }
                } else {
                    ok = false;
                    break;
                }
            }
            if ok
                && parts.len() >= 2
                && p + 1 < sig.len()
                && tokens[sig[p]].slice(src) == "}"
                && tokens[sig[p + 1]].slice(src) == ")"
            {
                let joined = parts.concat();
                if joined.len() >= 3
                    && joined.len() <= 96
                    && joined.bytes().all(|b| (32..=126).contains(&b))
                {
                    let end_pos = tokens[sig[p + 1]].end;
                    let trailing = &src[end_pos..floor_char_boundary(src, end_pos + 12)];
                    if !starts_with_block_comment(trailing) {
                        let safe = joined.replace('"', "\\\"");
                        insertions.push((
                            end_pos,
                            format!(" {}", block_comment(&format!("\"{safe}\""))),
                        ));
                    }
                }
                i = p + 2;
                continue;
            }
        }
        // Multi-piece string literal concatenation `"Re" .. "mo" .. "tes"` (3+ pieces or obfuscated split)
        if tok.kind == TokenKind::String
            && i + 2 < sig.len()
            && tokens[sig[i + 1]].slice(src) == ".."
            && tokens[sig[i + 2]].kind == TokenKind::String
        {
            let mut p = i;
            let mut parts: Vec<String> = Vec::new();
            let mut last_idx = i;
            while p < sig.len() && tokens[sig[p]].kind == TokenKind::String {
                if let Some(part) = unquote_simple_string(tokens[sig[p]].slice(src)) {
                    parts.push(part);
                    last_idx = p;
                } else {
                    break;
                }
                if p + 2 < sig.len()
                    && tokens[sig[p + 1]].slice(src) == ".."
                    && tokens[sig[p + 2]].kind == TokenKind::String
                {
                    p += 2;
                } else {
                    break;
                }
            }
            if parts.len() >= 3 {
                let joined = parts.concat();
                if joined.len() >= 3
                    && joined.len() <= 96
                    && joined.bytes().all(|b| (32..=126).contains(&b))
                {
                    let end_pos = tokens[sig[last_idx]].end;
                    let trailing = &src[end_pos..floor_char_boundary(src, end_pos + 12)];
                    if !starts_with_block_comment(trailing) {
                        let safe = joined.replace('"', "\\\"");
                        insertions.push((
                            end_pos,
                            format!(" {}", block_comment(&format!("\"{safe}\""))),
                        ));
                    }
                }
                i = last_idx + 1;
                continue;
            }
        }
        i += 1;
    }

    if insertions.is_empty() {
        return (src.to_owned(), 0);
    }
    let count = insertions.len();
    let mut out = String::with_capacity(src.len() + count * 20);
    let mut cursor = 0usize;
    for (pos, snippet) in insertions {
        out.push_str(&src[cursor..pos]);
        out.push_str(&snippet);
        cursor = pos;
    }
    out.push_str(&src[cursor..]);
    (out, count)
}
