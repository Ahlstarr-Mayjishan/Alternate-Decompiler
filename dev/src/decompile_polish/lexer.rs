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
        if b == b'\n' && quote != b'`' {
            return i;
        }
        i += 1;
    }
    bytes.len()
}

/// Tokenize a Luau source string losslessly so concatenating all token slices
/// reproduces the exact input byte-for-byte.
pub fn tokenize(src: &str) -> Vec<Token> {
    let bytes = src.as_bytes();
    let mut tokens = Vec::with_capacity(src.len() / 4 + 8);
    let mut i = 0usize;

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

        // Quoted string or interpolated string literal
        if b == b'"' || b == b'\'' || b == b'`' {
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
            i += 1;
            while i < bytes.len()
                && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_' || bytes[i] == b'.')
            {
                if matches!(bytes[i], b'e' | b'E' | b'p' | b'P')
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
