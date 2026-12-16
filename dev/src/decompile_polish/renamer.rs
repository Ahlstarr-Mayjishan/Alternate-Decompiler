//! Deterministic, scope-safe semantic variable renamer for decompiled Luau scripts.
//!
//! Renames anonymous decompiler identifiers (`v1`, `u2`, `v_u_3`, `var4`, etc.) ONLY when:
//! 1. The identifier is declared as a `local` exactly once in the file (zero shadowing risk),
//! 2. It never appears as a function parameter or `for` loop binding,
//! 3. Its initializer (or OOP `.__type` assignment) matches a high-confidence Roblox API pattern,
//! 4. The chosen semantic name is a valid non-keyword Luau identifier not present anywhere in the file.

use super::cleanup::LineIndex;
use super::lexer::{
    Token, TokenKind, is_ident_continue, is_ident_start, is_luau_keyword, unquote_simple_string,
};
use std::collections::{BTreeMap, HashMap, HashSet};

#[derive(Debug, Clone)]
pub struct RenameOutcome {
    pub source: String,
    pub renames: BTreeMap<String, String>,
    pub anon_local_decls: usize,
}

/// Returns true if `name` looks like an MD5/SHA/hex-hashed obfuscated identifier
/// (e.g. `_6fd18d0bbba9a233f86971a6c37d16d5`, `F08cd6dc91a691dccdebaa138ead8ae84`).
pub fn is_hex_hash_ident(name: &str) -> bool {
    let body = name.strip_prefix('_').unwrap_or(name);
    let body = if body.len() >= 18 && body.as_bytes().get(1) == Some(&b'_') {
        &body[2..]
    } else {
        body
    };
    if body.len() < 16 || !body.bytes().all(|b| b.is_ascii_hexdigit()) {
        return false;
    }
    let digits = body.bytes().filter(|b| b.is_ascii_digit()).count();
    let letters = body.len() - digits;
    digits >= 3 && letters >= 3
}

/// Returns true if `name` matches an anonymous decompiler-generated or hex-hashed local identifier.
pub fn is_anonymous_var(name: &str) -> bool {
    if is_hex_hash_ident(name) {
        return true;
    }
    // L_12_ style obfuscator/decompiler locals
    if let Some(inner) = name.strip_prefix("L_").and_then(|s| s.strip_suffix('_'))
        && !inner.is_empty()
        && inner.bytes().all(|b| b.is_ascii_digit())
    {
        return true;
    }
    let rest = if let Some(r) = name.strip_prefix("v_u_") {
        r
    } else if let Some(r) = name.strip_prefix("p_u_") {
        r
    } else if let Some(r) = name.strip_prefix("upval_") {
        r
    } else if let Some(r) = name.strip_prefix("upval") {
        r
    } else if let Some(r) = name.strip_prefix("var_") {
        r
    } else if let Some(r) = name.strip_prefix("var") {
        r
    } else if let Some(r) = name.strip_prefix("arg_") {
        r
    } else if let Some(r) = name.strip_prefix("arg") {
        r
    } else if let Some(r) = name.strip_prefix("l_") {
        r
    } else if let Some(r) = name.strip_prefix('v') {
        r
    } else if let Some(r) = name.strip_prefix('u') {
        r
    } else if let Some(r) = name.strip_prefix('p') {
        r
    } else {
        return false;
    };
    !rest.is_empty() && rest.bytes().all(|b| b.is_ascii_digit())
}

fn sanitize_ident(raw: &str, camel: bool) -> Option<String> {
    let mut parts: Vec<String> = Vec::new();
    let mut cur = String::new();
    for ch in raw.chars() {
        if ch.is_ascii_alphanumeric() || ch == '_' {
            cur.push(ch);
        } else if !cur.is_empty() {
            parts.push(std::mem::take(&mut cur));
        }
    }
    if !cur.is_empty() {
        parts.push(cur);
    }
    if parts.is_empty() {
        return None;
    }
    let mut out = String::new();
    for (idx, part) in parts.iter().enumerate() {
        if part.is_empty() {
            continue;
        }
        if idx == 0 {
            if camel {
                // Lowercase leading uppercase run carefully (e.g. ProductButton -> productButton, UI -> ui)
                let chars: Vec<char> = part.chars().collect();
                if chars.iter().all(|c| !c.is_ascii_lowercase()) {
                    out.push_str(&part.to_ascii_lowercase());
                } else {
                    out.push(chars[0].to_ascii_lowercase());
                    for &c in &chars[1..] {
                        out.push(c);
                    }
                }
            } else {
                out.push_str(part);
            }
        } else {
            let mut cs = part.chars();
            if let Some(first) = cs.next() {
                out.push(first.to_ascii_uppercase());
                out.extend(cs);
            }
        }
    }
    if out.len() < 2 || out.len() > 40 {
        return None;
    }
    let bytes = out.as_bytes();
    if !is_ident_start(bytes[0]) || !bytes.iter().all(|&b| is_ident_continue(b)) {
        return None;
    }
    if is_luau_keyword(&out) || is_anonymous_var(&out) {
        return None;
    }
    Some(out)
}

/// Non-whitespace, non-comment token index list.
pub(super) fn significant_indices(tokens: &[Token]) -> Vec<usize> {
    tokens
        .iter()
        .enumerate()
        .filter(|(_, t)| !matches!(t.kind, TokenKind::Whitespace | TokenKind::Comment))
        .map(|(i, _)| i)
        .collect()
}

/// For each position in `sig`, true when that token is a table-constructor key
/// (`{ key = ... }`, `{ a = 1, key = ... }`): an identifier right after `{`, `,` or `;`,
/// followed by `=`, whose innermost open bracket is `{` with no block (`function`, `do`,
/// `then`, ...) opened since. `a, v1 = 1, 2` and `f(); v1 = nil` are plain assignments.
pub(super) fn table_key_flags(src: &str, tokens: &[Token], sig: &[usize]) -> Vec<bool> {
    let mut flags = vec![false; sig.len()];
    // b'{', b'(', b'[' for brackets, b'B' for a block closed by `end` / `until`.
    let mut stack: Vec<u8> = Vec::new();
    let mut pending_do = 0usize; // `while`/`for` headers whose `do` is not a block of its own
    for p in 0..sig.len() {
        let tok = &tokens[sig[p]];
        let s = tok.slice(src);
        if tok.kind == TokenKind::Ident
            && stack.last() == Some(&b'{')
            && p > 0
            && matches!(tokens[sig[p - 1]].slice(src), "{" | "," | ";")
            && sig.get(p + 1).map(|&t| tokens[t].slice(src)) == Some("=")
        {
            flags[p] = true;
        }
        if tok.kind == TokenKind::Punct {
            match s {
                "{" => stack.push(b'{'),
                "(" => stack.push(b'('),
                "[" => stack.push(b'['),
                "}" | ")" | "]" => {
                    let want = match s {
                        "}" => b'{',
                        ")" => b'(',
                        _ => b'[',
                    };
                    if stack.contains(&want) {
                        while let Some(top) = stack.pop() {
                            if top == want {
                                break;
                            }
                        }
                    }
                }
                _ => {}
            }
        } else if tok.kind == TokenKind::Keyword {
            match s {
                "function" | "if" | "repeat" => stack.push(b'B'),
                "while" | "for" => {
                    stack.push(b'B');
                    pending_do += 1;
                }
                "do" => {
                    if pending_do > 0 {
                        pending_do -= 1;
                    } else {
                        stack.push(b'B');
                    }
                }
                "end" | "until" if stack.contains(&b'B') => {
                    while let Some(top) = stack.pop() {
                        if top == b'B' {
                            break;
                        }
                    }
                }
                _ => {}
            }
        }
    }
    flags
}

pub(super) fn tok_str<'a>(
    src: &'a str,
    tokens: &[Token],
    sig: &[usize],
    pos: usize,
) -> Option<&'a str> {
    sig.get(pos).map(|&idx| tokens[idx].slice(src))
}

pub(super) fn tok_kind(tokens: &[Token], sig: &[usize], pos: usize) -> Option<TokenKind> {
    sig.get(pos).map(|&idx| tokens[idx].kind)
}

/// Infer a high-confidence semantic identifier from the RHS slice `sig[rhs_start..rhs_end]`.
fn infer_name_from_rhs(
    src: &str,
    tokens: &[Token],
    sig: &[usize],
    rhs_start: usize,
    rhs_end: usize,
) -> Option<String> {
    if rhs_start >= rhs_end {
        return None;
    }
    let len = rhs_end - rhs_start;

    // Helper: check trailing `:Method("Arg")` or `.Prop`
    // 1. game:GetService("ServiceName") -> ServiceName
    if len >= 6
        && tok_str(src, tokens, sig, rhs_start) == Some("game")
        && tok_str(src, tokens, sig, rhs_start + 1) == Some(":")
        && tok_str(src, tokens, sig, rhs_start + 2) == Some("GetService")
        && tok_str(src, tokens, sig, rhs_start + 3) == Some("(")
        && tok_kind(tokens, sig, rhs_start + 4) == Some(TokenKind::String)
        && tok_str(src, tokens, sig, rhs_start + 5) == Some(")")
        && len == 6
    {
        let raw = unquote_simple_string(tok_str(src, tokens, sig, rhs_start + 4)?)?;
        return sanitize_ident(&raw, false);
    }

    // 2. Instance.new("ClassName") -> camelCase(ClassName)
    if len >= 6
        && tok_str(src, tokens, sig, rhs_start) == Some("Instance")
        && tok_str(src, tokens, sig, rhs_start + 1) == Some(".")
        && tok_str(src, tokens, sig, rhs_start + 2) == Some("new")
        && tok_str(src, tokens, sig, rhs_start + 3) == Some("(")
        && tok_kind(tokens, sig, rhs_start + 4) == Some(TokenKind::String)
    {
        let raw = unquote_simple_string(tok_str(src, tokens, sig, rhs_start + 4)?)?;
        return sanitize_ident(&raw, true);
    }

    // 3. require(...) -> PascalCase of last child/identifier inside require(...)
    if len >= 4
        && tok_str(src, tokens, sig, rhs_start) == Some("require")
        && tok_str(src, tokens, sig, rhs_start + 1) == Some("(")
        && tok_str(src, tokens, sig, rhs_end - 1) == Some(")")
    {
        // Only direct `require(...)` (not `require(...).SomeMethod()` unless trailing `.Field` handled below)
        let mut depth = 0i32;
        let mut closes_at_end = true;
        for p in (rhs_start + 1)..rhs_end {
            match tok_str(src, tokens, sig, p) {
                Some("(") => depth += 1,
                Some(")") => {
                    depth -= 1;
                    if depth == 0 && p != rhs_end - 1 {
                        closes_at_end = false;
                        break;
                    }
                }
                _ => {}
            }
        }
        if closes_at_end {
            // Find last string arg inside WaitForChild/FindFirstChild or last `.Ident`
            let mut last_name: Option<String> = None;
            let mut p = rhs_start + 2;
            while p < rhs_end - 1 {
                if tok_kind(tokens, sig, p) == Some(TokenKind::String)
                    && let Some(unq) = unquote_simple_string(tok_str(src, tokens, sig, p)?)
                {
                    last_name = Some(unq);
                } else if tok_str(src, tokens, sig, p) == Some(".")
                    && tok_kind(tokens, sig, p + 1) == Some(TokenKind::Ident)
                    && let Some(id) = tok_str(src, tokens, sig, p + 1)
                    && id != "Parent"
                {
                    last_name = Some(id.to_owned());
                }
                p += 1;
            }
            if let Some(raw) = last_name {
                return sanitize_ident(&raw, false);
            }
        }
    }

    // 4. RaycastParams.new() / OverlapParams.new() / TweenService:Create(...)
    if len >= 5
        && tok_str(src, tokens, sig, rhs_start) == Some("RaycastParams")
        && tok_str(src, tokens, sig, rhs_start + 2) == Some("new")
    {
        return Some("raycastParams".to_owned());
    }
    if len >= 5
        && tok_str(src, tokens, sig, rhs_start) == Some("OverlapParams")
        && tok_str(src, tokens, sig, rhs_start + 2) == Some("new")
    {
        return Some("overlapParams".to_owned());
    }
    if len >= 5
        && tok_str(src, tokens, sig, rhs_start) == Some("TweenService")
        && tok_str(src, tokens, sig, rhs_start + 1) == Some(":")
        && tok_str(src, tokens, sig, rhs_start + 2) == Some("Create")
    {
        return Some("tween".to_owned());
    }

    // 5. Trailing `:Clone()` on `...:WaitForChild("X"):Clone()` or `...Template:Clone()`
    if len >= 4
        && tok_str(src, tokens, sig, rhs_end - 4) == Some(":")
        && tok_str(src, tokens, sig, rhs_end - 3) == Some("Clone")
        && tok_str(src, tokens, sig, rhs_end - 2) == Some("(")
        && tok_str(src, tokens, sig, rhs_end - 1) == Some(")")
    {
        let prefix_end = rhs_end - 4;
        if let Some(base) = infer_child_name_from_chain(src, tokens, sig, rhs_start, prefix_end) {
            return sanitize_ident(&base, true);
        }
    }

    // 6. Direct `:WaitForChild("X")` / `:FindFirstChild("X")` / `:FindFirstChildOfClass("X")` / `:FindFirstChildWhichIsA("X")`
    if let Some(base) = infer_child_name_from_chain(src, tokens, sig, rhs_start, rhs_end) {
        return sanitize_ident(&base, true);
    }

    // 6b. Direct `game.<ServiceName>` property access
    if len == 3
        && tok_str(src, tokens, sig, rhs_start) == Some("game")
        && tok_str(src, tokens, sig, rhs_start + 1) == Some(".")
        && let Some(svc) = tok_str(src, tokens, sig, rhs_start + 2)
        && matches!(
            svc,
            "ReplicatedStorage"
                | "Players"
                | "RunService"
                | "UserInputService"
                | "TweenService"
                | "CollectionService"
                | "Workspace"
                | "Lighting"
                | "HttpService"
                | "StarterGui"
                | "StarterPlayer"
                | "Debris"
                | "SoundService"
                | "ContextActionService"
                | "ReplicatedFirst"
                | "MarketplaceService"
                | "GuiService"
                | "ProximityPromptService"
        )
    {
        return Some(svc.to_owned());
    }

    // 7. Well-known Roblox singleton/player/character property tails
    if len >= 3 && tok_str(src, tokens, sig, rhs_end - 2) == Some(".") {
        match tok_str(src, tokens, sig, rhs_end - 1) {
            Some("LocalPlayer") => return Some("localPlayer".to_owned()),
            Some("CurrentCamera") => return Some("camera".to_owned()),
            Some("Character") => return Some("character".to_owned()),
            Some("PlayerGui") => return Some("playerGui".to_owned()),
            Some("PlayerScripts") => return Some("playerScripts".to_owned()),
            Some("Backpack") => return Some("backpack".to_owned()),
            Some("Humanoid") => return Some("humanoid".to_owned()),
            Some("HumanoidRootPart") => return Some("humanoidRootPart".to_owned()),
            Some("PrimaryPart") => return Some("primaryPart".to_owned()),
            _ => {}
        }
    }

    None
}

fn infer_child_name_from_chain(
    src: &str,
    tokens: &[Token],
    sig: &[usize],
    start: usize,
    end: usize,
) -> Option<String> {
    if end <= start {
        return None;
    }
    let len = end - start;
    // Pattern: ...:WaitForChild("Name") or ...:FindFirstChild("Name", true)
    if len >= 6 && tok_str(src, tokens, sig, end - 1) == Some(")") {
        // Walk back to matching `(`
        let mut depth = 0i32;
        let mut open_pos = None;
        for p in (start..end).rev() {
            match tok_str(src, tokens, sig, p) {
                Some(")") => depth += 1,
                Some("(") => {
                    depth -= 1;
                    if depth == 0 {
                        open_pos = Some(p);
                        break;
                    }
                }
                _ => {}
            }
        }
        if let Some(op) = open_pos
            && op >= start + 2
            && tok_str(src, tokens, sig, op - 2) == Some(":")
            && matches!(
                tok_str(src, tokens, sig, op - 1),
                Some(
                    "WaitForChild"
                        | "FindFirstChild"
                        | "FindFirstChildOfClass"
                        | "FindFirstChildWhichIsA"
                        | "FindFirstAncestor"
                        | "FindFirstAncestorOfClass"
                        | "FindFirstAncestorWhichIsA"
                        | "GetAttribute"
                )
            )
            && tok_kind(tokens, sig, op + 1) == Some(TokenKind::String)
        {
            return unquote_simple_string(tok_str(src, tokens, sig, op + 1)?);
        }
    }
    // Pattern ending in `.SomeTemplate` before `:Clone()`
    if len >= 3
        && tok_str(src, tokens, sig, end - 2) == Some(".")
        && tok_kind(tokens, sig, end - 1) == Some(TokenKind::Ident)
    {
        let id = tok_str(src, tokens, sig, end - 1)?;
        if !matches!(
            id,
            "Parent" | "Value" | "Text" | "Name" | "CFrame" | "Position"
        ) {
            return Some(id.to_owned());
        }
    }
    None
}

/// Find the end of a single-statement RHS expression starting at `rhs_start`.
fn scan_rhs_end(
    src: &str,
    tokens: &[Token],
    sig: &[usize],
    rhs_start: usize,
    lines: &LineIndex,
) -> usize {
    let mut p = rhs_start;
    let mut paren = 0i32;
    let mut brace = 0i32;
    let mut bracket = 0i32;
    let start_line = lines.line_of(tokens[sig[rhs_start]].start);
    let max_p = (rhs_start + 128).min(sig.len());

    while p < max_p {
        let s = tok_str(src, tokens, sig, p).unwrap_or("");
        if paren == 0 && brace == 0 && bracket == 0 {
            if s == ";" || s == "," {
                break;
            }
            // Stop on statement-starting keywords or a new line after a complete expression
            if p > rhs_start {
                if matches!(
                    s,
                    "local"
                        | "if"
                        | "for"
                        | "while"
                        | "repeat"
                        | "return"
                        | "end"
                        | "else"
                        | "elseif"
                        | "until"
                        | "function"
                        | "do"
                        | "then"
                ) {
                    break;
                }
                let line = lines.line_of(tokens[sig[p]].start);
                if line > start_line
                    && !matches!(s, "." | ":" | "(" | "[" | "+" | "-" | "*" | "/" | "..")
                {
                    break;
                }
            }
        }
        match s {
            "(" => paren += 1,
            ")" => {
                if paren == 0 {
                    break;
                }
                paren -= 1;
            }
            "{" => brace += 1,
            "}" => {
                if brace == 0 {
                    break;
                }
                brace -= 1;
            }
            "[" => bracket += 1,
            "]" => {
                if bracket == 0 {
                    break;
                }
                bracket -= 1;
            }
            _ => {}
        }
        p += 1;
    }
    p
}

/// Perform deterministic, scope-safe semantic renaming on a decompiled Luau source string.
pub fn rename_anonymous_locals(src: &str, tokens: &[Token]) -> RenameOutcome {
    let sig = significant_indices(tokens);
    let line_index = LineIndex::from_source(src);
    let mut all_idents: HashSet<String> = HashSet::new();
    for &idx in &sig {
        if tokens[idx].kind == TokenKind::Ident {
            all_idents.insert(tokens[idx].slice(src).to_owned());
        }
    }

    // Track every binding declaration site for every identifier so we ONLY rename
    // identifiers with a single unambiguous `local` binding in the entire file.
    let mut decl_counts: HashMap<String, usize> = HashMap::new();
    let mut unsafe_bindings: HashSet<String> = HashSet::new();
    let mut candidates: Vec<(String, String)> = Vec::new();
    let mut empty_table_locals: HashSet<String> = HashSet::new();
    let mut oop_type_hints: HashMap<String, String> = HashMap::new();
    let mut anon_local_decls = 0usize;

    let mut i = 0usize;
    while i < sig.len() {
        let s = tok_str(src, tokens, &sig, i).unwrap_or("");
        match s {
            "local" => {
                if tok_str(src, tokens, &sig, i + 1) == Some("function") {
                    if tok_kind(tokens, &sig, i + 2) == Some(TokenKind::Ident)
                        && let Some(name) = tok_str(src, tokens, &sig, i + 2)
                    {
                        *decl_counts.entry(name.to_owned()).or_insert(0) += 1;
                        unsafe_bindings.insert(name.to_owned());
                    }
                    i += 1;
                    continue;
                }
                // Parse comma-separated local names before `=` or statement end
                let mut names = Vec::new();
                let mut p = i + 1;
                while p < sig.len() && tok_kind(tokens, &sig, p) == Some(TokenKind::Ident) {
                    let name = tok_str(src, tokens, &sig, p).unwrap().to_owned();
                    *decl_counts.entry(name.clone()).or_insert(0) += 1;
                    if is_anonymous_var(&name) {
                        anon_local_decls += 1;
                    }
                    names.push(name);
                    p += 1;
                    // Skip optional Luau type annotation `: Foo`
                    if tok_str(src, tokens, &sig, p) == Some(":") {
                        p += 1;
                        while p < sig.len()
                            && !matches!(tok_str(src, tokens, &sig, p), Some("," | "=" | ";"))
                        {
                            p += 1;
                        }
                    }
                    if tok_str(src, tokens, &sig, p) == Some(",") {
                        p += 1;
                    } else {
                        break;
                    }
                }
                // Only infer single-target `local vX = <expr>` declarations
                if names.len() == 1 && tok_str(src, tokens, &sig, p) == Some("=") {
                    let var = &names[0];
                    if is_anonymous_var(var) {
                        let rhs_start = p + 1;
                        let rhs_end = scan_rhs_end(src, tokens, &sig, rhs_start, &line_index);
                        if rhs_end == rhs_start + 2
                            && tok_str(src, tokens, &sig, rhs_start) == Some("{")
                            && tok_str(src, tokens, &sig, rhs_start + 1) == Some("}")
                        {
                            empty_table_locals.insert(var.clone());
                        } else if let Some(inferred) =
                            infer_name_from_rhs(src, tokens, &sig, rhs_start, rhs_end)
                        {
                            candidates.push((var.clone(), inferred));
                        }
                    }
                }
                i = p.max(i + 1);
                continue;
            }
            "function" => {
                // Mark function parameter names as unsafe (never rename parameters here)
                let mut p = i + 1;
                while p < sig.len() && tok_str(src, tokens, &sig, p) != Some("(") {
                    p += 1;
                }
                if tok_str(src, tokens, &sig, p) == Some("(") {
                    p += 1;
                    let mut depth = 1i32;
                    while p < sig.len() && depth > 0 {
                        match tok_str(src, tokens, &sig, p) {
                            Some("(") => depth += 1,
                            Some(")") => depth -= 1,
                            _ => {
                                if depth == 1
                                    && tok_kind(tokens, &sig, p) == Some(TokenKind::Ident)
                                    && let Some(param) = tok_str(src, tokens, &sig, p)
                                {
                                    unsafe_bindings.insert(param.to_owned());
                                }
                            }
                        }
                        p += 1;
                    }
                }
            }
            "for" => {
                let mut p = i + 1;
                while p < sig.len()
                    && !matches!(tok_str(src, tokens, &sig, p), Some("=" | "in" | "do"))
                {
                    if tok_kind(tokens, &sig, p) == Some(TokenKind::Ident)
                        && let Some(loop_var) = tok_str(src, tokens, &sig, p)
                    {
                        unsafe_bindings.insert(loop_var.to_owned());
                    }
                    p += 1;
                }
            }
            _ => {
                // Detect OOP class hint: `u1.__type = "Signal"` or `u1.ClassName = "Signal"`
                if tok_kind(tokens, &sig, i) == Some(TokenKind::Ident)
                    && empty_table_locals.contains(s)
                    && tok_str(src, tokens, &sig, i + 1) == Some(".")
                    && matches!(
                        tok_str(src, tokens, &sig, i + 2),
                        Some("__type" | "ClassName")
                    )
                    && tok_str(src, tokens, &sig, i + 3) == Some("=")
                    && tok_kind(tokens, &sig, i + 4) == Some(TokenKind::String)
                    && let Some(raw) =
                        unquote_simple_string(tok_str(src, tokens, &sig, i + 4).unwrap())
                    && let Some(cls) = sanitize_ident(&raw, false)
                {
                    oop_type_hints.entry(s.to_owned()).or_insert(cls);
                }
            }
        }
        i += 1;
    }

    for (var, cls) in oop_type_hints {
        candidates.push((var, cls));
    }

    // Resolve final collision-free rename map.
    let mut used_names = all_idents;
    let mut renames: BTreeMap<String, String> = BTreeMap::new();

    for (old, desired) in candidates {
        if renames.contains_key(&old) {
            continue;
        }
        if decl_counts.get(&old).copied().unwrap_or(0) != 1 || unsafe_bindings.contains(&old) {
            continue;
        }
        // Choose exact `desired` if free, otherwise `desired2`, `desired3`, ... (up to 9)
        let chosen = if !used_names.contains(&desired) {
            Some(desired)
        } else {
            (2..=9)
                .map(|n| format!("{desired}{n}"))
                .find(|alt| !used_names.contains(alt))
        };
        if let Some(new_name) = chosen {
            used_names.insert(new_name.clone());
            renames.insert(old, new_name);
        }
    }

    if renames.is_empty() {
        return RenameOutcome {
            source: src.to_owned(),
            renames,
            anon_local_decls,
        };
    }

    // Apply token-level replacement, strictly skipping:
    // - tokens immediately after `.` or `:` (member/method access),
    // - table literal keys (`{ key = ... }`, `{ a = 1, key = ... }`; see `table_key_flags`).
    let mut sig_pos_by_tok: HashMap<usize, usize> = HashMap::with_capacity(sig.len());
    for (sp, &tok_idx) in sig.iter().enumerate() {
        sig_pos_by_tok.insert(tok_idx, sp);
    }

    let table_keys = table_key_flags(src, tokens, &sig);
    let mut out = String::with_capacity(src.len() + 256);
    for (tok_idx, tok) in tokens.iter().enumerate() {
        if tok.kind == TokenKind::Ident
            && let Some(replacement) = renames.get(tok.slice(src))
        {
            let sp = sig_pos_by_tok[&tok_idx];
            let prev = if sp > 0 {
                tok_str(src, tokens, &sig, sp - 1)
            } else {
                None
            };
            let is_member = matches!(prev, Some("." | ":"));
            let is_table_key = table_keys[sp];
            if !is_member && !is_table_key {
                out.push_str(replacement);
                continue;
            }
        }
        out.push_str(tok.slice(src));
    }

    RenameOutcome {
        source: out,
        renames,
        anon_local_decls,
    }
}

#[cfg(test)]
mod lesson_tests {
    use crate::decompile_polish::polish_luau_source;

    #[test]
    fn renames_inside_interpolated_strings() {
        let src = "local v1 = game:GetService(\"Players\")\nprint(`count {#v1:GetPlayers()} in {v1.Name}`)\n";
        let out = polish_luau_source(src).source;
        assert_eq!(
            out,
            "local Players = game:GetService(\"Players\")\nprint(`count {#Players:GetPlayers()} in {Players.Name}`)\n"
        );
    }

    #[test]
    fn multiple_assignment_targets_are_not_table_keys() {
        let src = "local v1 = game:GetService(\"Players\")\nlocal a\na, v1 = 1, 2\nf(); v1 = nil\n";
        let out = polish_luau_source(src).source;
        assert_eq!(
            out,
            "local Players = game:GetService(\"Players\")\nlocal a\na, Players = 1, 2\nf(); Players = nil\n"
        );
    }

    #[test]
    fn table_keys_stay_even_after_blocks_and_calls() {
        let src = "local v1 = game:GetService(\"Players\")\nlocal t = { v1 = 1, f(x, y), [k] = 2; v1 = 3, cb = function() local a; v1 = 4 end, v1 = 5 }\n";
        let out = polish_luau_source(src).source;
        assert_eq!(
            out,
            "local Players = game:GetService(\"Players\")\nlocal t = { v1 = 1, f(x, y), [k] = 2; v1 = 3, cb = function() local a; Players = 4 end, v1 = 5 }\n"
        );
    }

    #[test]
    fn hex_literal_does_not_hide_a_rename() {
        let src = "local v1 = game:GetService(\"Players\")\nprint(0x1E+v1)\n";
        let out = polish_luau_source(src).source;
        assert!(out.ends_with("print(0x1E+Players)\n"), "{out}");
    }
}
