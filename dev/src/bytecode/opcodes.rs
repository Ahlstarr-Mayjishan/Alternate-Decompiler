//! Luau opcode table, automatic decode-key detection (203 vs 1), and Pass 4 symbolic call recovery.

use super::parser::{LuauChunk, LuauConst};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::fmt::Write as _;

pub(crate) const OPCODE_NAMES: &[&str] = &[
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

pub(crate) fn op_has_aux(op: u8) -> bool {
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

pub(crate) fn decode_opcode(word: u32, key: u16) -> u8 {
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

pub(crate) fn sanitize_comment_line(text: &str, max_len: usize) -> String {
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

fn luau_quote(s: &str) -> String {
    let mut out = String::with_capacity(s.len() + 2);
    out.push('"');
    for ch in s.chars() {
        match ch {
            '\\' => out.push_str("\\\\"),
            '"' => out.push_str("\\\""),
            '\n' => out.push_str("\\n"),
            '\r' => out.push_str("\\r"),
            '\t' => out.push_str("\\t"),
            c if c.is_control() => {}
            c => out.push(c),
        }
    }
    out.push('"');
    out
}

#[derive(Debug, Clone)]
enum SymVal {
    Unknown,
    Str(String),
    Path(String),
    RequireFn,
    MethodCall { receiver: String, method: String },
    EventSignal { receiver: String, event: String },
}

/// Cross-proto symbolic register & upvalue pass that reconstructs static `require(...)`,
/// `GetService`/`WaitForChild`/`FindFirstChild`, Remote/Bindable sends & callbacks
/// (including `.OnClientInvoke`/`.OnServerInvoke` assignments and captured upvalues inside
/// `:Connect(function() ... end)` closures), and Attribute/Tag State Bus operations directly
/// from Luau bytecode instructions when external decompilers refuse a script.
pub fn reconstruct_static_links(chunk: &LuauChunk, decode_key: u16) -> Vec<String> {
    let mut statements = BTreeSet::new();
    let mut inherited_upvals: BTreeMap<usize, Vec<SymVal>> = BTreeMap::new();
    let mut queue = VecDeque::new();
    let mut visited = vec![false; chunk.protos.len()];

    if (chunk.main_proto as usize) < chunk.protos.len() {
        queue.push_back(chunk.main_proto as usize);
    }
    for idx in 0..chunk.protos.len() {
        if idx != chunk.main_proto as usize {
            queue.push_back(idx);
        }
    }

    while let Some(proto_idx) = queue.pop_front() {
        if proto_idx >= chunk.protos.len() || visited[proto_idx] {
            continue;
        }
        visited[proto_idx] = true;
        let proto = &chunk.protos[proto_idx];
        let slots = (proto.max_stack as usize).clamp(32, 256);
        let mut regs = vec![SymVal::Unknown; slots];
        let upvals = inherited_upvals
            .get(&proto_idx)
            .cloned()
            .unwrap_or_default();
        let code = &proto.instructions;
        let mut pc = 0usize;
        while pc < code.len() && statements.len() < 160 {
            let word = code[pc];
            let op = decode_opcode(word, decode_key);
            let a = ((word >> 8) & 0xff) as usize;
            let b = ((word >> 16) & 0xff) as usize;
            let d = (word >> 16) as i16;
            let has_aux = op_has_aux(op) && pc + 1 < code.len();
            let aux = if has_aux { code[pc + 1] } else { 0 };

            match op {
                2..=4 => {
                    // LOADNIL / LOADB / LOADN
                    if a < regs.len() {
                        regs[a] = SymVal::Unknown;
                    }
                }
                5 => {
                    // LOADK
                    if a < regs.len() {
                        regs[a] = match proto.constants.get(d as usize) {
                            Some(LuauConst::String(s)) if s.len() <= 96 => SymVal::Str(s.clone()),
                            _ => SymVal::Unknown,
                        };
                    }
                }
                66 => {
                    // LOADKX
                    if a < regs.len() && has_aux {
                        regs[a] = match proto.constants.get(aux as usize) {
                            Some(LuauConst::String(s)) if s.len() <= 96 => SymVal::Str(s.clone()),
                            _ => SymVal::Unknown,
                        };
                    }
                }
                6 => {
                    // MOVE
                    if a < regs.len() && b < regs.len() {
                        regs[a] = regs[b].clone();
                    }
                }
                7 => {
                    // GETGLOBAL
                    if a < regs.len() && has_aux {
                        regs[a] = match proto.constants.get(aux as usize) {
                            Some(LuauConst::String(s)) => match s.as_str() {
                                "game" | "script" | "workspace" => SymVal::Path(s.clone()),
                                "require" => SymVal::RequireFn,
                                _ => SymVal::Unknown,
                            },
                            _ => SymVal::Unknown,
                        };
                    }
                }
                9 => {
                    // GETUPVAL A, B
                    if a < regs.len() {
                        regs[a] = upvals.get(b).cloned().unwrap_or(SymVal::Unknown);
                    }
                }
                12 => {
                    // GETIMPORT
                    if a < regs.len() {
                        regs[a] = match proto.constants.get(d as usize) {
                            Some(LuauConst::Import(parts)) if !parts.is_empty() => {
                                match parts[0].as_str() {
                                    "require" if parts.len() == 1 => SymVal::RequireFn,
                                    "game" | "script" | "workspace" => {
                                        let mut path = parts[0].clone();
                                        for seg in &parts[1..] {
                                            if seg == "Parent" || seg == "LocalPlayer" {
                                                path.push('.');
                                                path.push_str(seg);
                                            } else {
                                                let _ = write!(path, "[{}]", luau_quote(seg));
                                            }
                                        }
                                        SymVal::Path(path)
                                    }
                                    _ => SymVal::Unknown,
                                }
                            }
                            _ => SymVal::Unknown,
                        };
                    }
                }
                15 => {
                    // GETTABLEKS A, B, aux
                    if a < regs.len() && b < regs.len() && has_aux {
                        let key = match proto.constants.get(aux as usize) {
                            Some(LuauConst::String(s)) if s.len() <= 80 => Some(s.as_str()),
                            _ => None,
                        };
                        let next = match (&regs[b], key) {
                            (SymVal::Path(p), Some(k)) if p.len() <= 240 => match k {
                                "OnClientEvent" | "OnServerEvent" | "Event" => {
                                    SymVal::EventSignal {
                                        receiver: p.clone(),
                                        event: k.to_owned(),
                                    }
                                }
                                "Parent" | "LocalPlayer" => SymVal::Path(format!("{p}.{k}")),
                                _ => SymVal::Path(format!("{p}[{}]", luau_quote(k))),
                            },
                            _ => SymVal::Unknown,
                        };
                        regs[a] = next;
                    }
                }
                16 => {
                    // SETTABLEKS A, B, aux: R[B][K[aux]] = R[A]
                    if b < regs.len() && has_aux {
                        let key = match proto.constants.get(aux as usize) {
                            Some(LuauConst::String(s)) => Some(s.as_str()),
                            _ => None,
                        };
                        if let (SymVal::Path(p), Some(k)) = (&regs[b], key)
                            && matches!(k, "OnClientInvoke" | "OnServerInvoke" | "OnInvoke")
                        {
                            statements.insert(format!("{p}.{k} = function() end"));
                        }
                    }
                }
                19 | 64 => {
                    // NEWCLOSURE (19: D = child_protos idx) / DUPCLOSURE (64: D = constants Closure idx)
                    let target_proto = if op == 19 {
                        proto.child_protos.get(d as usize).map(|&id| id as usize)
                    } else {
                        match proto.constants.get(d as usize) {
                            Some(LuauConst::Closure(id)) => Some(*id as usize),
                            _ => None,
                        }
                    };
                    if a < regs.len() {
                        regs[a] = SymVal::Unknown;
                    }
                    // Consume immediately following CAPTURE (70) instructions and propagate
                    // symbolic values into the child closure's upvalue table.
                    let mut cap_pc = pc + 1;
                    let mut captured = Vec::new();
                    while cap_pc < code.len() {
                        let cword = code[cap_pc];
                        if decode_opcode(cword, decode_key) != 70 {
                            break;
                        }
                        let cap_type = ((cword >> 8) & 0xff) as usize;
                        let cap_src = ((cword >> 16) & 0xff) as usize;
                        let val = match cap_type {
                            0 | 1 => regs.get(cap_src).cloned().unwrap_or(SymVal::Unknown),
                            2 => upvals.get(cap_src).cloned().unwrap_or(SymVal::Unknown),
                            _ => SymVal::Unknown,
                        };
                        captured.push(val);
                        cap_pc += 1;
                    }
                    if let Some(child_idx) = target_proto
                        && child_idx < chunk.protos.len()
                        && !captured.is_empty()
                    {
                        let entry = inherited_upvals
                            .entry(child_idx)
                            .or_insert_with(|| vec![SymVal::Unknown; captured.len()]);
                        if entry.len() < captured.len() {
                            entry.resize(captured.len(), SymVal::Unknown);
                        }
                        for (slot, val) in captured.into_iter().enumerate() {
                            if !matches!(val, SymVal::Unknown) {
                                entry[slot] = val;
                            }
                        }
                        if !visited[child_idx] {
                            queue.push_front(child_idx);
                        }
                    }
                    pc = cap_pc;
                    continue;
                }
                20 => {
                    // NAMECALL A, B, aux: R[A+1] = R[B], R[A] = method
                    if a + 1 < regs.len() && b < regs.len() && has_aux {
                        let method = match proto.constants.get(aux as usize) {
                            Some(LuauConst::String(s)) if s.len() <= 64 => Some(s.as_str()),
                            _ => None,
                        };
                        let recv = regs[b].clone();
                        regs[a + 1] = recv.clone();
                        regs[a] = match (recv, method) {
                            (SymVal::Path(p), Some(m)) => SymVal::MethodCall {
                                receiver: p,
                                method: m.to_owned(),
                            },
                            (SymVal::EventSignal { receiver, event }, Some(m))
                                if matches!(m, "Connect" | "Once" | "Wait") =>
                            {
                                SymVal::MethodCall {
                                    receiver: format!("{receiver}.{event}"),
                                    method: m.to_owned(),
                                }
                            }
                            _ => SymVal::Unknown,
                        };
                    }
                }
                21 => {
                    // CALL A, B, C
                    if a < regs.len() {
                        let callee = regs[a].clone();
                        let arg1 = regs.get(a + 1).cloned().unwrap_or(SymVal::Unknown);
                        let arg2 = regs.get(a + 2).cloned().unwrap_or(SymVal::Unknown);
                        let mut result_val = SymVal::Unknown;
                        match callee {
                            SymVal::RequireFn => match arg1 {
                                SymVal::Path(p) => {
                                    statements.insert(format!("local _ = require({p})"));
                                }
                                SymVal::Str(s)
                                    if s.starts_with("./")
                                        || s.starts_with("../")
                                        || s.starts_with("@self/")
                                        || s.starts_with("@game/") =>
                                {
                                    statements
                                        .insert(format!("local _ = require({})", luau_quote(&s)));
                                }
                                _ => {}
                            },
                            SymVal::MethodCall { receiver, method } => match method.as_str() {
                                "GetService" if receiver == "game" => {
                                    if let SymVal::Str(svc) = arg2 {
                                        result_val = SymVal::Path(format!(
                                            "game:GetService({})",
                                            luau_quote(&svc)
                                        ));
                                    }
                                }
                                "WaitForChild"
                                | "FindFirstChild"
                                | "FindFirstChildOfClass"
                                | "FindFirstChildWhichIsA" => {
                                    if let SymVal::Str(ch) = arg2
                                        && receiver.len() <= 240
                                    {
                                        result_val = SymVal::Path(format!(
                                            "{receiver}:{method}({})",
                                            luau_quote(&ch)
                                        ));
                                    }
                                }
                                "FireServer" | "InvokeServer" | "FireClient" | "FireAllClients"
                                | "Fire" | "Invoke" => {
                                    let lit = match arg2 {
                                        SymVal::Str(s) if !s.is_empty() && s.len() <= 48 => {
                                            luau_quote(&s)
                                        }
                                        _ => String::new(),
                                    };
                                    statements.insert(format!("{receiver}:{method}({lit})"));
                                }
                                "SetAttribute"
                                | "GetAttribute"
                                | "GetAttributeChangedSignal"
                                | "AddTag"
                                | "RemoveTag"
                                | "HasTag"
                                | "GetTagged"
                                | "GetInstanceAddedSignal"
                                | "GetInstanceRemovedSignal" => {
                                    if let SymVal::Str(key) = arg2
                                        && !key.is_empty()
                                        && key.len() <= 64
                                    {
                                        statements.insert(format!(
                                            "local _ = {receiver}:{method}({})",
                                            luau_quote(&key)
                                        ));
                                    }
                                }
                                "Connect" | "Once" | "Wait"
                                    if receiver.ends_with(".OnClientEvent")
                                        || receiver.ends_with(".OnServerEvent")
                                        || receiver.ends_with(".Event") =>
                                {
                                    if method == "Wait" {
                                        statements.insert(format!("{receiver}:Wait()"));
                                    } else {
                                        statements
                                            .insert(format!("{receiver}:{method}(function() end)"));
                                    }
                                }
                                _ => {}
                            },
                            _ => {}
                        }
                        regs[a] = result_val;
                    }
                }
                _ => {
                    // Conservative invalidation for writes to register A on other opcodes.
                    if !matches!(
                        op,
                        0 | 1 | 8 | 10 | 11 | 14 | 16 | 18 | 22..=32 | 55 | 65 | 67 | 69 | 70 | 77..=80
                    ) && a < regs.len()
                    {
                        regs[a] = SymVal::Unknown;
                    }
                }
            }
            pc += if has_aux { 2 } else { 1 };
        }
    }
    statements.into_iter().collect()
}
