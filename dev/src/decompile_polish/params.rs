//! Scope-safe semantic naming of anonymous function parameters (`p1`, `p2`, ...).
//!
//! A parameter is only renamed when (a) the callback context (`PlayerAdded:Connect(function(p1)`)
//! or (b) member accesses on it in its own body (`p1.KeyCode`) agree on exactly one name, and the
//! new name collides with nothing in the function body and is not re-declared by nested scopes.

use super::lexer::{Token, TokenKind};
use super::renamer::{significant_indices, table_key_flags, tok_kind, tok_str};
use std::collections::{HashMap, HashSet};

const MAX_BODY_TOKENS: usize = 200_000;

fn is_param_name(name: &str) -> bool {
    let rest = name.strip_prefix('p').or_else(|| name.strip_prefix("arg"));
    rest.is_some_and(|r| !r.is_empty() && r.bytes().all(|b| b.is_ascii_digit()))
}

fn event_param_names(event: &str) -> &'static [&'static str] {
    match event {
        "PlayerAdded" | "PlayerRemoving" | "OnServerEvent" | "Triggered" | "TriggerEnded" => {
            &["player"]
        }
        "CharacterAdded" | "CharacterRemoving" => &["character"],
        "InputBegan" | "InputEnded" | "InputChanged" => &["input", "gameProcessed"],
        "Touched" | "TouchEnded" => &["hit"],
        "ChildAdded" | "ChildRemoved" | "DescendantAdded" | "DescendantRemoving" => &["child"],
        _ => &[],
    }
}

fn member_evidence(member: &str) -> Option<&'static str> {
    match member {
        "Character" | "UserId" | "DisplayName" | "Backpack" | "PlayerGui" | "leaderstats"
        | "Kick" | "GetMouse" | "LoadCharacter" | "AccountAge" | "Team" => Some("player"),
        "KeyCode" | "UserInputType" | "UserInputState" => Some("input"),
        "Humanoid" | "HumanoidRootPart" => Some("character"),
        "WalkSpeed" | "Health" | "MaxHealth" | "TakeDamage" | "JumpPower" => Some("humanoid"),
        _ => None,
    }
}

/// Returns the rewritten source and the number of renamed parameters.
pub fn rename_parameters(src: &str, tokens: &[Token]) -> (String, usize) {
    let sig = significant_indices(tokens);
    let table_keys = table_key_flags(src, tokens, &sig);
    let s = |p: usize| tok_str(src, tokens, &sig, p).unwrap_or("");

    // Match `function ... end` extents with a block stack.
    let mut stack: Vec<(&str, usize)> = Vec::new();
    let mut fn_end: HashMap<usize, usize> = HashMap::new();
    for p in 0..sig.len() {
        if tok_kind(tokens, &sig, p) != Some(TokenKind::Keyword) {
            continue;
        }
        match s(p) {
            "function" | "if" | "do" | "repeat" => stack.push((s(p), p)),
            "end" | "until" => {
                if let Some((kind, start)) = stack.pop()
                    && kind == "function"
                {
                    fn_end.insert(start, p);
                }
            }
            _ => {}
        }
    }

    let mut repl: HashMap<usize, String> = HashMap::new(); // tok index -> new text
    let mut count = 0usize;
    let mut fn_starts: Vec<usize> = fn_end.keys().copied().collect();
    fn_starts.sort_unstable();

    for fpos in fn_starts {
        let end = fn_end[&fpos];
        let mut p = fpos + 1;
        while p < end && s(p) != "(" {
            p += 1;
        }
        if p >= end {
            continue;
        }
        let open = p;
        p += 1;
        let mut params: Vec<(String, usize)> = Vec::new();
        let mut depth = 1i32;
        while p < end && depth > 0 {
            match s(p) {
                "(" => depth += 1,
                ")" => depth -= 1,
                _ => {
                    if depth == 1
                        && tok_kind(tokens, &sig, p) == Some(TokenKind::Ident)
                        && matches!(s(p - 1), "(" | ",")
                    {
                        params.push((s(p).to_owned(), p));
                    }
                }
            }
            p += 1;
        }
        let body_start = p;
        if body_start >= end || end - body_start > MAX_BODY_TOKENS {
            continue;
        }
        if !params.iter().any(|(n, _)| is_param_name(n)) {
            continue;
        }

        // Callback context hint: `<recv>.<Event>:Connect(function(...)`
        let hints: &[&str] = if fpos >= 4
            && s(fpos - 1) == "("
            && matches!(s(fpos - 2), "Connect" | "Once" | "ConnectParallel")
            && s(fpos - 3) == ":"
        {
            event_param_names(s(fpos - 4))
        } else {
            &[]
        };

        // Names re-declared inside the body (locals, nested params, loop vars).
        let mut redeclared: HashSet<String> = HashSet::new();
        // Effective (possibly already renamed) non-member identifiers used in the body.
        let mut body_idents: HashSet<String> = HashSet::new();
        let mut q = body_start;
        while q < end {
            let kw = s(q);
            if tok_kind(tokens, &sig, q) == Some(TokenKind::Keyword) {
                match kw {
                    "local" if s(q + 1) != "function" => {
                        let mut r = q + 1;
                        while tok_kind(tokens, &sig, r) == Some(TokenKind::Ident) {
                            redeclared.insert(s(r).to_owned());
                            r += 1;
                            if s(r) == "," {
                                r += 1;
                            } else {
                                break;
                            }
                        }
                    }
                    "for" => {
                        let mut r = q + 1;
                        while r < end && !matches!(s(r), "=" | "in" | "do") {
                            if tok_kind(tokens, &sig, r) == Some(TokenKind::Ident) {
                                redeclared.insert(s(r).to_owned());
                            }
                            r += 1;
                        }
                    }
                    "function" => {
                        let mut r = q + 1;
                        while r < end && s(r) != "(" {
                            r += 1;
                        }
                        let mut d = 0i32;
                        while r < end {
                            match s(r) {
                                "(" => d += 1,
                                ")" => {
                                    d -= 1;
                                    if d == 0 {
                                        break;
                                    }
                                }
                                _ => {
                                    if d == 1 && tok_kind(tokens, &sig, r) == Some(TokenKind::Ident)
                                    {
                                        redeclared.insert(s(r).to_owned());
                                    }
                                }
                            }
                            r += 1;
                        }
                    }
                    _ => {}
                }
            } else if tok_kind(tokens, &sig, q) == Some(TokenKind::Ident)
                && !matches!(s(q - 1), "." | ":")
            {
                let eff = repl
                    .get(&sig[q])
                    .map(String::as_str)
                    .unwrap_or_else(|| s(q));
                body_idents.insert(eff.to_owned());
            }
            q += 1;
        }
        // Param names of this function itself count as used.
        for (n, _) in &params {
            body_idents.insert(n.clone());
        }

        let mut chosen: Vec<(String, String)> = Vec::new(); // (old, new)
        let mut taken: HashSet<String> = HashSet::new();
        for (idx, (name, _)) in params.iter().enumerate() {
            if !is_param_name(name) || redeclared.contains(name) {
                continue;
            }
            let mut evidence: HashSet<&'static str> = HashSet::new();
            let mut q = body_start;
            while q + 2 < end {
                if s(q) == *name
                    && !matches!(s(q - 1), "." | ":")
                    && matches!(s(q + 1), "." | ":")
                    && let Some(ev) = member_evidence(s(q + 2))
                {
                    evidence.insert(ev);
                }
                q += 1;
            }
            let hint = hints.get(idx).copied();
            let new_name = match (hint, evidence.len()) {
                (Some(h), 0) => Some(h),
                (Some(h), _) if evidence.contains(h) && evidence.len() == 1 => Some(h),
                (None, 1) => evidence.iter().next().copied(),
                _ => None,
            };
            let Some(new_name) = new_name else { continue };
            if body_idents.contains(new_name)
                || redeclared.contains(new_name)
                || !taken.insert(new_name.to_owned())
            {
                continue;
            }
            chosen.push((name.clone(), new_name.to_owned()));
        }
        if chosen.is_empty() {
            continue;
        }

        let map: HashMap<&str, &str> = chosen
            .iter()
            .map(|(a, b)| (a.as_str(), b.as_str()))
            .collect();
        // Parameter declarations plus every body use.
        for q in (open + 1)..end {
            if tok_kind(tokens, &sig, q) != Some(TokenKind::Ident) {
                continue;
            }
            let Some(new) = map.get(s(q)) else { continue };
            let prev = s(q - 1);
            let in_params = q < body_start;
            let is_member = matches!(prev, "." | ":");
            let is_key = table_keys[q] && !in_params;
            if is_member || is_key {
                continue;
            }
            repl.insert(sig[q], (*new).to_owned());
        }
        count += chosen.len();
    }

    if repl.is_empty() {
        return (src.to_owned(), 0);
    }
    let mut out = String::with_capacity(src.len() + 64);
    for (i, tok) in tokens.iter().enumerate() {
        match repl.get(&i) {
            Some(r) => out.push_str(r),
            None => out.push_str(tok.slice(src)),
        }
    }
    (out, count)
}

#[cfg(test)]
mod tests {
    use super::super::lexer::tokenize;
    use super::*;

    fn run(src: &str) -> (String, usize) {
        rename_parameters(src, &tokenize(src))
    }

    #[test]
    fn names_event_params_from_context_and_members() {
        let src = "Players.PlayerAdded:Connect(function(p1)\n\tprint(p1.Name)\nend)\nUIS.InputBegan:Connect(function(p2, p3)\n\tif p3 then return end\n\tprint(p2.KeyCode)\nend)\n";
        let (out, n) = run(src);
        assert_eq!(n, 3);
        assert!(out.contains("function(player)"));
        assert!(out.contains("print(player.Name)"));
        assert!(out.contains("function(input, gameProcessed)"));
        assert!(out.contains("if gameProcessed then"));
        assert_eq!(run(&out).1, 0, "idempotent");
    }

    #[test]
    fn skips_collisions_shadowing_and_conflicting_evidence() {
        let collide =
            "local function f(p1)\n\tlocal player = 1\n\treturn p1.Character, player\nend\n";
        assert_eq!(run(collide).1, 0);
        let shadow =
            "local function f(p1)\n\treturn function(p1)\n\t\treturn p1.Character\n\tend\nend\n";
        let (out, n) = run(shadow);
        assert_eq!(n, 1);
        assert!(out.starts_with("local function f(p1)"));
        assert!(out.contains(
            "function(player)
		return player.Character"
        ));
        let conflict = "local function f(p1)\n\treturn p1.Character, p1.KeyCode\nend\n";
        assert_eq!(run(conflict).1, 0);
        let member = "local function f(p1)\n\treturn p1.Character, x.p1\nend\n";
        let (out, n) = run(member);
        assert_eq!(n, 1);
        assert!(out.contains("x.p1"));
    }

    #[test]
    fn large_source_scales_without_quadratic_blowup() {
        let mut src = String::new();
        for i in 0..40_000 {
            src.push_str(&format!(
                "local function f{i}(p1)
	return p1.Character
end
"
            ));
        }
        let start = std::time::Instant::now();
        let (_, n) = run(&src);
        assert_eq!(n, 40_000);
        assert!(start.elapsed().as_secs() < 10, "took {:?}", start.elapsed());
    }
}
