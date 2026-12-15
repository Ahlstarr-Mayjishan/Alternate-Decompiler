//! Non-destructive readability annotations (e.g. `string.char(...)` decoding comments)
//! and source quality / provenance metrics.

use super::lexer::{Token, TokenKind};
use serde::Serialize;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct SourceQualityMetrics {
    pub provenance: String,
    pub total_lines: usize,
    pub anon_local_decls: usize,
    pub renamed_count: usize,
    pub decoded_string_chars: usize,
    pub readability_score: u8,
}

/// Wraps `body` in a Luau block comment whose long-bracket level does not occur
/// inside `body`, so decoded text such as `]]` or `]]]` cannot close the comment
/// early and turn the rest of the line into code. Plain `--[[ ... ]]` is kept
/// whenever it is safe, so ordinary annotations look the same as before.
pub(crate) fn block_comment(body: &str) -> String {
    let mut level = 0usize;
    while body.contains(&format!("]{}]", "=".repeat(level))) {
        level += 1;
    }
    let eq = "=".repeat(level);
    format!("--[{eq}[ {body} ]{eq}]")
}

/// True when `trailing` (the text right after a token) already starts with a
/// block comment of any long-bracket level (`--[[`, `--[=[`, `--[==[`, ...).
/// Keeps the annotation passes idempotent for leveled comments too.
pub(crate) fn starts_with_block_comment(trailing: &str) -> bool {
    trailing
        .trim_start()
        .strip_prefix("--[")
        .is_some_and(|rest| rest.trim_start_matches('=').starts_with('['))
}

pub(crate) fn floor_char_boundary(src: &str, max_bytes: usize) -> usize {
    let mut end = max_bytes.min(src.len());
    while end > 0 && !src.is_char_boundary(end) {
        end -= 1;
    }
    end
}

/// O(N) precomputed newline index with O(log N) byte-offset -> 1-based line lookup.
/// Prevents O(N^2) line scans on multi-megabyte generated/obfuscated Luau scripts.
pub(crate) struct LineIndex {
    newlines: Vec<usize>,
}

impl LineIndex {
    pub(crate) fn from_source(src: &str) -> Self {
        let newlines = src
            .as_bytes()
            .iter()
            .enumerate()
            .filter_map(|(idx, &b)| (b == b'\n').then_some(idx))
            .collect();
        Self { newlines }
    }

    #[inline]
    pub(crate) fn line_of(&self, byte_offset: usize) -> usize {
        self.newlines.partition_point(|&nl| nl < byte_offset) + 1
    }
}

/// Detect which decompiler or source origin produced a Luau file.
pub fn detect_provenance(src: &str) -> &'static str {
    let head = &src[..floor_char_boundary(src, 600)];
    if head.contains("Pass 4 Disassembler")
        || head.contains("Potassium Bytecode Intelligence Fallback")
    {
        "pass4-bytecode-disasm"
    } else if head.contains("Decompiled with Tovek") || head.contains("Tovek") {
        "tovek"
    } else if head.contains("Decompiled with Potassium") {
        "native-potassium"
    } else if head.contains("Decompiled with Medal") {
        "medal"
    } else if head.contains("Decompiled with Konstant") {
        "konstant"
    } else if head.contains("Decompiled with Oracle") {
        "oracle"
    } else if head.contains("Source unavailable in export")
        || head.contains("DECOMPILE FAILED")
        || src.trim().is_empty()
    {
        "missing-source"
    } else if head.contains("-- Decompiled") {
        "external-decompiler"
    } else {
        "clean-or-studio"
    }
}

/// Annotate pure numeric `string.char(72, 101, 108, 108, 111)` expressions with a
/// non-destructive inline comment `string.char(...) --[[ "Hello" ]]` when the decoded
/// payload is 3..=96 printable ASCII characters and no annotation is already present.
pub fn annotate_string_char_calls(src: &str, tokens: &[Token]) -> (String, usize) {
    let sig: Vec<usize> = tokens
        .iter()
        .enumerate()
        .filter(|(_, t)| !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment))
        .map(|(i, _)| i)
        .collect();

    let mut insertions: Vec<(usize, String)> = Vec::new();
    let mut i = 0usize;
    while i + 5 < sig.len() {
        let t0 = tokens[sig[i]].slice(src);
        let t1 = tokens[sig[i + 1]].slice(src);
        let t2 = tokens[sig[i + 2]].slice(src);
        let t3 = tokens[sig[i + 3]].slice(src);
        if t0 == "string" && t1 == "." && t2 == "char" && t3 == "(" {
            let mut p = i + 4;
            let mut bytes = Vec::new();
            let mut valid = true;
            while p < sig.len() {
                let tok = &tokens[sig[p]];
                let s = tok.slice(src);
                if s == ")" {
                    break;
                }
                if tok.kind == TokenKind::Number {
                    if let Ok(v) = s.parse::<u16>()
                        && (32..=126).contains(&v)
                    {
                        bytes.push(v as u8);
                    } else {
                        valid = false;
                        break;
                    }
                    p += 1;
                    if p < sig.len() && tokens[sig[p]].slice(src) == "," {
                        p += 1;
                    }
                } else {
                    valid = false;
                    break;
                }
            }
            if valid
                && p < sig.len()
                && tokens[sig[p]].slice(src) == ")"
                && bytes.len() >= 3
                && bytes.len() <= 96
            {
                let close_end = tokens[sig[p]].end;
                let trailing = &src[close_end..floor_char_boundary(src, close_end + 12)];
                if !starts_with_block_comment(trailing) {
                    let decoded = String::from_utf8_lossy(&bytes).replace('"', "\\\"");
                    insertions.push((
                        close_end,
                        format!(" {}", block_comment(&format!("\"{decoded}\""))),
                    ));
                }
                i = p + 1;
                continue;
            }
        }
        i += 1;
    }

    if insertions.is_empty() {
        return (src.to_owned(), 0);
    }

    let count = insertions.len();
    let mut out = String::with_capacity(src.len() + count * 24);
    let mut cursor = 0usize;
    for (pos, snippet) in insertions {
        out.push_str(&src[cursor..pos]);
        out.push_str(&snippet);
        cursor = pos;
    }
    out.push_str(&src[cursor..]);
    (out, count)
}

pub fn compute_readability_score(
    provenance: &str,
    total_lines: usize,
    remaining_anon_locals: usize,
) -> u8 {
    if provenance == "missing-source" {
        return 0;
    }
    if provenance == "pass4-bytecode-disasm" {
        return 35;
    }
    if total_lines == 0 {
        return 0;
    }
    let density = (remaining_anon_locals as f64) / ((total_lines as f64).max(10.0) / 10.0);
    let penalty = (density * 14.0).min(55.0);
    (100.0 - penalty).round().clamp(30.0, 100.0) as u8
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::decompile_polish::deobf::detect_obfuscation_fingerprint;

    #[test]
    fn handles_multibyte_utf8_across_slice_boundaries() {
        let mut src = "-- ".to_owned();
        src.push_str(&"a".repeat(596));
        src.push('\u{e31}'); // 3-byte Thai mark straddling byte 600
        src.push_str(&"b".repeat(1397));
        src.push('\u{1f525}'); // 4-byte emoji straddling byte 2000
        src.push_str("\nreturn string.char(65, 66, 67) .. \"ไทย\"\n");

        assert_eq!(detect_provenance(&src), "clean-or-studio");
        let fp = detect_obfuscation_fingerprint(&src);
        assert!(!fp.detected);
    }
}
