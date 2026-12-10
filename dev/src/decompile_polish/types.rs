//! Hex-Rays / Binary Ninja-inspired backward usage-driven parameter type & shape inference.
//!
//! Decompiled Luau strips parameter types (`function CreateButton(u4, p5, p6, p7)`).
//! This pass inspects how each untyped parameter is used inside its function body
//! (field accesses `p5.ID`, arithmetic `p5.Tokens > 0`, Roblox methods `p7:WaitForChild`,
//! Remote methods `p6:FireServer`, table calls `table.insert(p1, ...)`) and infers
//! concise, deterministic Luau type/shape annotations without altering runtime code.

use super::lexer::{Token, TokenKind};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InferredParam {
    pub name: String,
    pub inferred_type: String,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct InferredFunctionSig {
    pub name: String,
    pub line: usize,
    pub params: Vec<InferredParam>,
}

#[derive(Default)]
struct ParamEvidence {
    fields: BTreeSet<String>,
    numeric: bool,
    string_like: bool,
    instance_like: bool,
    remote_event: bool,
    remote_func: bool,
    table_list: bool,
    callable: bool,
}

impl ParamEvidence {
    fn to_type_string(&self) -> Option<String> {
        if self.remote_event {
            return Some("RemoteEvent".to_owned());
        }
        if self.remote_func {
            return Some("RemoteFunction".to_owned());
        }
        if self.instance_like && self.fields.is_empty() {
            return Some("Instance".to_owned());
        }
        if !self.fields.is_empty() {
            let fields: Vec<String> = self.fields.iter().take(6).cloned().collect();
            let more = if self.fields.len() > 6 { ", ..." } else { "" };
            let prefix = if self.instance_like {
                "Instance & "
            } else {
                ""
            };
            return Some(format!("{prefix}{{ {}{more} }}", fields.join(", ")));
        }
        if self.table_list {
            return Some("{ any }".to_owned());
        }
        if self.callable {
            return Some("(...any) -> ...any".to_owned());
        }
        if self.string_like && !self.numeric {
            return Some("string".to_owned());
        }
        if self.numeric && !self.string_like {
            return Some("number".to_owned());
        }
        None
    }
}

const INSTANCE_METHODS: &[&str] = &[
    "WaitForChild",
    "FindFirstChild",
    "FindFirstChildOfClass",
    "FindFirstChildWhichIsA",
    "GetChildren",
    "GetDescendants",
    "IsA",
    "IsDescendantOf",
    "Clone",
    "Destroy",
    "GetAttribute",
    "SetAttribute",
    "GetAttributeChangedSignal",
    "GetPropertyChangedSignal",
];

const STRING_METHODS: &[&str] = &[
    "sub", "gsub", "match", "gmatch", "find", "lower", "upper", "split", "format",
];

fn line_of(src: &str, byte_offset: usize) -> usize {
    src.as_bytes()[..byte_offset.min(src.len())]
        .iter()
        .filter(|&&b| b == b'\n')
        .count()
        + 1
}

/// Infer parameter types/shapes for untyped functions across a Luau source string.
pub fn infer_function_signatures(src: &str, tokens: &[Token]) -> Vec<InferredFunctionSig> {
    let sig: Vec<usize> = tokens
        .iter()
        .enumerate()
        .filter(|(_, t)| !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment))
        .map(|(i, _)| i)
        .collect();

    let s = |pos: usize| -> Option<&str> { sig.get(pos).map(|&idx| tokens[idx].slice(src)) };
    let k = |pos: usize| -> Option<TokenKind> { sig.get(pos).map(|&idx| tokens[idx].kind) };

    let mut results = Vec::new();
    let mut i = 0usize;
    while i < sig.len() && results.len() < 80 {
        if s(i) != Some("function") {
            i += 1;
            continue;
        }
        let fn_line = line_of(src, tokens[sig[i]].start);
        // Optional function name before `(`
        let mut p = i + 1;
        let mut fn_name = String::new();
        while p < sig.len() && s(p) != Some("(") {
            if let Some(part) = s(p) {
                fn_name.push_str(part);
            }
            p += 1;
        }
        if s(p) != Some("(") {
            i += 1;
            continue;
        }
        if fn_name.is_empty() {
            fn_name = format!("<anon@{fn_line}>");
        }
        // Collect untyped parameter names
        p += 1;
        let mut params: Vec<String> = Vec::new();
        let mut paren_depth = 1i32;
        while p < sig.len() && paren_depth > 0 {
            match s(p) {
                Some("(") => paren_depth += 1,
                Some(")") => paren_depth -= 1,
                _ => {
                    if paren_depth == 1 && k(p) == Some(TokenKind::Ident) {
                        let pname = s(p).unwrap().to_owned();
                        let next_is_typed = s(p + 1) == Some(":");
                        if !next_is_typed && pname != "self" {
                            params.push(pname);
                        }
                        if next_is_typed {
                            // Skip type annotation up to `,` or `)` at depth 1
                            p += 2;
                            while p < sig.len() {
                                match s(p) {
                                    Some("(" | "{" | "<") => paren_depth += 1,
                                    Some(")" | "}" | ">") => {
                                        if paren_depth == 1 && s(p) == Some(")") {
                                            break;
                                        }
                                        paren_depth -= 1;
                                    }
                                    Some(",") if paren_depth == 1 => break,
                                    _ => {}
                                }
                                p += 1;
                            }
                            continue;
                        }
                    }
                }
            }
            p += 1;
        }

        if params.is_empty() {
            i = p;
            continue;
        }

        // Find matching `end` for this function body (bounded scan for speed)
        let body_start = p;
        let mut block_depth = 1i32;
        let mut body_end = body_start;
        let limit = (body_start + 900).min(sig.len());
        while body_end < limit && block_depth > 0 {
            match s(body_end) {
                Some("function" | "if" | "for" | "while" | "repeat") => block_depth += 1,
                Some("do") => {
                    // Only standalone `do` opens a new block (not `for ... do` or `while ... do`)
                    let prev = if body_end > body_start {
                        s(body_end - 1)
                    } else {
                        None
                    };
                    if matches!(prev, Some(";" | "then" | "else" | "do" | "end") | None) {
                        block_depth += 1;
                    }
                }
                Some("end" | "until") => block_depth -= 1,
                _ => {}
            }
            body_end += 1;
        }

        let mut ev_map: BTreeMap<String, ParamEvidence> = params
            .iter()
            .map(|n| (n.clone(), ParamEvidence::default()))
            .collect();

        // Scan body usages for backward type constraints
        for pos in body_start..body_end {
            if k(pos) != Some(TokenKind::Ident) {
                continue;
            }
            let ident = s(pos).unwrap();
            let Some(ev) = ev_map.get_mut(ident) else {
                continue;
            };
            let prev = if pos > body_start { s(pos - 1) } else { None };
            if matches!(prev, Some("." | ":")) {
                continue;
            }
            let next = s(pos + 1);
            let next2 = s(pos + 2);

            // `.Parent = param` -> Instance
            if pos >= body_start + 3
                && prev == Some("=")
                && s(pos - 2) == Some("Parent")
                && s(pos - 3) == Some(".")
            {
                ev.instance_like = true;
            }

            // `pairs(param)` / `ipairs(param)` / `table.insert(param, ...)` / `#param`
            if prev == Some("#") {
                ev.table_list = true;
            } else if prev == Some("(") && pos >= body_start + 2 {
                match s(pos - 2) {
                    Some("pairs" | "ipairs" | "unpack") => ev.table_list = true,
                    Some("insert" | "remove" | "sort" | "find" | "clear" | "clone" | "freeze")
                        if pos >= body_start + 4 && s(pos - 4) == Some("table") =>
                    {
                        ev.table_list = true;
                    }
                    _ => {}
                }
            }

            // Arithmetic / string concat neighbors
            if matches!(
                prev,
                Some("+" | "-" | "*" | "/" | "%" | "^" | "<" | ">" | "<=" | ">=")
            ) || matches!(
                next,
                Some("+" | "-" | "*" | "/" | "%" | "^" | "<" | ">" | "<=" | ">=")
            ) {
                ev.numeric = true;
            }
            if prev == Some("..") || next == Some("..") {
                ev.string_like = true;
            }

            match next {
                Some(".") => {
                    if k(pos + 2) == Some(TokenKind::Ident)
                        && let Some(field) = next2
                    {
                        ev.fields.insert(field.to_owned());
                    }
                }
                Some(":") => {
                    if let Some(method) = next2 {
                        if matches!(method, "FireServer" | "FireClient" | "FireAllClients") {
                            ev.remote_event = true;
                        } else if matches!(method, "InvokeServer" | "InvokeClient") {
                            ev.remote_func = true;
                        } else if INSTANCE_METHODS.contains(&method) {
                            ev.instance_like = true;
                        } else if STRING_METHODS.contains(&method) {
                            ev.string_like = true;
                        }
                    }
                }
                Some("(") => {
                    ev.callable = true;
                }
                _ => {}
            }
        }

        let inferred_params: Vec<InferredParam> = params
            .into_iter()
            .filter_map(|pname| {
                ev_map
                    .get(&pname)
                    .and_then(ParamEvidence::to_type_string)
                    .map(|ty| InferredParam {
                        name: pname,
                        inferred_type: ty,
                    })
            })
            .collect();

        if !inferred_params.is_empty() {
            results.push(InferredFunctionSig {
                name: fn_name,
                line: fn_line,
                params: inferred_params,
            });
        }
        i = body_start;
    }
    results
}

/// Insert non-destructive `-- @inferred-params ...` comments above untyped functions
/// (strictly idempotent — skips functions that already have an `@inferred-params` line above them).
pub fn inject_inferred_param_comments(src: &str, sigs: &[InferredFunctionSig]) -> (String, usize) {
    if sigs.is_empty() {
        return (src.to_owned(), 0);
    }
    let mut by_line: BTreeMap<usize, &InferredFunctionSig> = BTreeMap::new();
    for sig in sigs {
        if !sig.name.starts_with("<anon@") {
            by_line.entry(sig.line).or_insert(sig);
        }
    }
    if by_line.is_empty() {
        return (src.to_owned(), 0);
    }
    let lines: Vec<&str> = src.lines().collect();
    let mut out = String::with_capacity(src.len() + by_line.len() * 64);
    let mut inserted = 0usize;
    for (idx, line) in lines.iter().enumerate() {
        let lineno = idx + 1;
        if let Some(sig) = by_line.get(&lineno) {
            let prev_has_tag = idx > 0 && lines[idx - 1].contains("@inferred-params");
            if !prev_has_tag {
                let indent: String = line
                    .chars()
                    .take_while(|c| *c == ' ' || *c == '\t')
                    .collect();
                let summary: Vec<String> = sig
                    .params
                    .iter()
                    .map(|p| format!("{}: {}", p.name, p.inferred_type))
                    .collect();
                out.push_str(&indent);
                out.push_str("-- @inferred-params ");
                out.push_str(&summary.join(", "));
                out.push('\n');
                inserted += 1;
            }
        }
        out.push_str(line);
        out.push('\n');
    }
    if !src.ends_with('\n') && out.ends_with('\n') {
        out.pop();
    }
    (out, inserted)
}
