//! Lossless Luau lexical scanner for safe, token-accurate decompiler post-processing.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum TokenKind {
    Ident,
    Keyword,
    String,
    Number,
    Comment,
    Punct,
    Whitespace,
}

#[derive(Debug, Clone)]
pub struct Token {
    pub kind: TokenKind,
    pub start: usize,
    pub end: usize,
}

impl Token {
    pub fn slice<'a>(&self, src: &'a str) -> &'a str {
        &src[self.start..self.end]
    }
}

pub const LUAU_KEYWORDS: &[&str] = &[
    "and", "break", "do", "else", "elseif", "end", "false", "for", "function", "if", "in", "local",
    "nil", "not", "or", "repeat", "return", "then", "true", "until", "while",
];

pub fn is_luau_keyword(s: &str) -> bool {
    LUAU_KEYWORDS.contains(&s)
}

pub fn is_ident_start(b: u8) -> bool {
    b.is_ascii_alphabetic() || b == b'_'
}

pub fn is_ident_continue(b: u8) -> bool {
    b.is_ascii_alphanumeric() || b == b'_'
}

/// Check for Lua/Luau long bracket opener `[===...=[` starting at `pos`.
/// Returns `Some((eq_count, content_start))`.
fn match_long_bracket(bytes: &[u8], pos: usize) -> Option<(usize, usize)> {
    if bytes.get(pos) != Some(&b'[') {
        return None;
    }
    let mut i = pos + 1;
    while bytes.get(i) == Some(&b'=') {
        i += 1;
    }
    if bytes.get(i) == Some(&b'[') {
        Some((i - pos - 1, i + 1))
    } else {
        None
    }
}

fn scan_long_bracket_body(bytes: &[u8], start: usize, eq_count: usize) -> usize {
    let mut i = start;
    while i < bytes.len() {
        if bytes[i] == b']' {
            let mut j = i + 1;
            let mut eq = 0;
            while eq < eq_count && bytes.get(j) == Some(&b'=') {
                j += 1;
                eq += 1;
            }
            if eq == eq_count && bytes.get(j) == Some(&b']') {
                return j + 1;
            }
        }
        i += 1;
    }
    bytes.len()
}

fn scan_quoted(bytes: &[u8], start: usize, quote: u8) -> usize {
    let mut i = start + 1;
    while i < bytes.len() {
        let b = bytes[i];
        if b == b'\\' {
            i = (i + 2).min(bytes.len());
            continue;
        }
        if b == quote {
            return i + 1;
        }
        if b == b'\n' {
            return i;
        }
        i += 1;
    }
    bytes.len()
}

/// Scan one literal segment of an interpolated (backtick) string, starting right after the
/// opening `` ` `` or the `}` that closes an expression. Returns `(end, opened_expression)`:
/// the segment ends after the closing `` ` `` (false) or after a `{` that opens an expression (true).
fn scan_interp_segment(bytes: &[u8], from: usize) -> (usize, bool) {
    let mut i = from;
    while i < bytes.len() {
        match bytes[i] {
            b'\\' => i = (i + 2).min(bytes.len()),
            b'`' => return (i + 1, false),
            b'{' => return (i + 1, true),
            _ => i += 1,
        }
    }
    (bytes.len(), false)
}

/// Tokenize a Luau source string losslessly so concatenating all token slices
/// reproduces the exact input byte-for-byte.
pub fn tokenize(src: &str) -> Vec<Token> {
    let bytes = src.as_bytes();
    let mut tokens = Vec::with_capacity(src.len() / 4 + 8);
    let mut i = 0usize;
    // One entry per open interpolation expression `{ ... }` inside a backtick string: the
    // count of ordinary `{` braces still open inside that expression.
    let mut interp_braces: Vec<usize> = Vec::new();

    while i < bytes.len() {
        let start = i;
        let b = bytes[i];

        if b.is_ascii_whitespace() {
            while i < bytes.len() && bytes[i].is_ascii_whitespace() {
                i += 1;
            }
            tokens.push(Token {
                kind: TokenKind::Whitespace,
                start,
                end: i,
            });
            continue;
        }

        // Line or block comment: -- ... or --[=[ ... ]=]
        if b == b'-' && bytes.get(i + 1) == Some(&b'-') {
            i += 2;
            if let Some((eq, body)) = match_long_bracket(bytes, i) {
                i = scan_long_bracket_body(bytes, body, eq);
            } else {
                while i < bytes.len() && bytes[i] != b'\n' {
                    i += 1;
                }
            }
            tokens.push(Token {
                kind: TokenKind::Comment,
                start,
                end: i,
            });
            continue;
        }

        // Long string literal: [=[ ... ]=]
        if b == b'['
            && let Some((eq, body)) = match_long_bracket(bytes, i)
        {
            i = scan_long_bracket_body(bytes, body, eq);
            tokens.push(Token {
                kind: TokenKind::String,
                start,
                end: i,
            });
            continue;
        }

        // Interpolated string: each literal segment (`` `...{ ``, `` }...{ ``, `` }...` ``) is one
        // String token and the expressions between them are ordinary tokens, so renamers see
        // the identifiers inside `{...}`.
        if b == b'`' {
            let (end, opened) = scan_interp_segment(bytes, i + 1);
            i = end;
            if opened {
                interp_braces.push(0);
            }
            tokens.push(Token {
                kind: TokenKind::String,
                start,
                end: i,
            });
            continue;
        }
        if let Some(open) = interp_braces.last_mut() {
            if b == b'{' {
                *open += 1;
            } else if b == b'}' {
                if *open > 0 {
                    *open -= 1;
                } else {
                    interp_braces.pop();
                    let (end, opened) = scan_interp_segment(bytes, i + 1);
                    i = end;
                    if opened {
                        interp_braces.push(0);
                    }
                    tokens.push(Token {
                        kind: TokenKind::String,
                        start,
                        end: i,
                    });
                    continue;
                }
            }
        }

        // Quoted string literal
        if b == b'"' || b == b'\'' {
            i = scan_quoted(bytes, i, b);
            tokens.push(Token {
                kind: TokenKind::String,
                start,
                end: i,
            });
            continue;
        }

        // Identifier or keyword
        if is_ident_start(b) {
            i += 1;
            while i < bytes.len() && is_ident_continue(bytes[i]) {
                i += 1;
            }
            let text = &src[start..i];
            let kind = if is_luau_keyword(text) {
                TokenKind::Keyword
            } else {
                TokenKind::Ident
            };
            tokens.push(Token {
                kind,
                start,
                end: i,
            });
            continue;
        }

        // Number literal
        if b.is_ascii_digit() || (b == b'.' && bytes.get(i + 1).is_some_and(u8::is_ascii_digit)) {
            // In hex literals `e`/`E` is a digit, so only `p`/`P` takes a sign (`0x1E+v1` is
            // `0x1E + v1`); binary literals take no exponent at all.
            let radix = if b == b'0' {
                bytes.get(i + 1).map(u8::to_ascii_lowercase)
            } else {
                None
            };
            let exponent: &[u8] = match radix {
                Some(b'x') => b"pP",
                Some(b'b') => b"",
                _ => b"eE",
            };
            i += 1;
            while i < bytes.len()
                && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_' || bytes[i] == b'.')
            {
                if exponent.contains(&bytes[i])
                    && matches!(bytes.get(i + 1), Some(b'+') | Some(b'-'))
                {
                    i += 2;
                    continue;
                }
                i += 1;
            }
            tokens.push(Token {
                kind: TokenKind::Number,
                start,
                end: i,
            });
            continue;
        }

        // Multi-char punctuation
        let two = bytes.get(i..i + 2);
        let three = bytes.get(i..i + 3);
        if three == Some(b"...") {
            i += 3;
        } else if matches!(
            two,
            Some(b"==")
                | Some(b"~=")
                | Some(b"<=")
                | Some(b">=")
                | Some(b"..")
                | Some(b"::")
                | Some(b"+=")
                | Some(b"-=")
                | Some(b"*=")
                | Some(b"/=")
                | Some(b"%=")
                | Some(b"^=")
                | Some(b"//")
        ) {
            i += 2;
        } else {
            // Advance one UTF-8 scalar safely for any non-ASCII punctuation.
            let ch_len = src[i..].chars().next().map_or(1, char::len_utf8);
            i += ch_len;
        }
        tokens.push(Token {
            kind: TokenKind::Punct,
            start,
            end: i,
        });
    }

    tokens
}

/// Unquote a simple single-line Luau string literal (`"foo"` or `'foo'`).
pub fn unquote_simple_string(raw: &str) -> Option<String> {
    let bytes = raw.as_bytes();
    if bytes.len() < 2 {
        return None;
    }
    let q = bytes[0];
    if (q != b'"' && q != b'\'') || bytes[bytes.len() - 1] != q {
        return None;
    }
    let inner = &raw[1..raw.len() - 1];
    if inner.contains('\\') {
        return None;
    }
    Some(inner.to_owned())
}

#[cfg(test)]
mod tests {
    use super::*;

    fn kinds_and_text(src: &str) -> Vec<(TokenKind, &str)> {
        tokenize(src)
            .into_iter()
            .filter(|t| t.kind != TokenKind::Whitespace)
            .map(|t| (t.kind, &src[t.start..t.end]))
            .collect()
    }

    fn lossless(src: &str) {
        let joined: String = tokenize(src).iter().map(|t| t.slice(src)).collect();
        assert_eq!(joined, src);
    }

    #[test]
    fn hex_e_is_a_digit_not_an_exponent() {
        let toks = kinds_and_text("x = 0x1E+v1 + 1e+5 + 0x1p+4 + 0b10+v2");
        assert!(toks.contains(&(TokenKind::Number, "0x1E")));
        assert!(toks.contains(&(TokenKind::Ident, "v1")));
        assert!(toks.contains(&(TokenKind::Number, "1e+5")));
        assert!(toks.contains(&(TokenKind::Number, "0x1p+4")));
        assert!(toks.contains(&(TokenKind::Number, "0b10")));
        assert!(toks.contains(&(TokenKind::Ident, "v2")));
    }

    #[test]
    fn interpolated_string_expressions_are_tokens() {
        let src = "print(`count {#v1:GetPlayers()} in {v1.Name} {{}} {f({a = 1})}`)";
        lossless(src);
        let toks = kinds_and_text(src);
        assert_eq!(
            toks.iter()
                .filter(|t| *t == &(TokenKind::Ident, "v1"))
                .count(),
            2
        );
        assert!(toks.contains(&(TokenKind::String, "`count {")));
        assert!(toks.contains(&(TokenKind::String, "} in {")));
        assert!(toks.contains(&(TokenKind::Ident, "a")));
        assert_eq!(toks.last(), Some(&(TokenKind::Punct, ")")));
    }

    #[test]
    fn nested_interpolation_and_escapes_stay_lossless() {
        for src in [
            "x = `a {`b {c}`} d`",
            "x = `\\{not {y}\\``",
            "x = `{ \"}\" }` .. v1",
            "x = `unterminated {v1",
            "x = `{--[[ } ]] v1}`",
        ] {
            lossless(src);
        }
        let toks = kinds_and_text("x = `{ \"}\" }` .. v1");
        assert_eq!(toks.last(), Some(&(TokenKind::Ident, "v1")));
    }
}
