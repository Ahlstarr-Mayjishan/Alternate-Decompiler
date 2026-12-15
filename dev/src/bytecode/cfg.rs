//! Control-Flow Graph (CFG) & Medium-Level IL (MLIL) lifter for Luau bytecode.
//!
//! Inspired by Binary Ninja's LLIL -> MLIL basic-block lifting and Ghidra's Pcode CFG:
//! partitions each Luau prototype into basic blocks, resolves branch/loop back-edges,
//! computes cyclomatic complexity, and lifts register instructions into concise
//! pseudo-Luau statements so AI agents can read control flow even when every external
//! decompiler refuses the bytecode.

use super::opcodes::{OPCODE_NAMES, decode_opcode, op_has_aux, sanitize_comment_line};
use super::parser::{LuauConst, LuauProto};
use serde::Serialize;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct BasicBlock {
    pub id: usize,
    pub start_pc: usize,
    pub end_pc: usize,
    pub is_loop_header: bool,
    pub successors: Vec<usize>,
    pub predecessors: Vec<usize>,
    pub lifted_ops: Vec<String>,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ProtoCfg {
    pub proto_index: usize,
    pub debug_name: Option<String>,
    pub block_count: usize,
    pub edge_count: usize,
    pub loop_header_count: usize,
    pub cyclomatic_complexity: usize,
    pub blocks: Vec<BasicBlock>,
}

fn insn_width(code: &[u32], pc: usize, decode_key: u16) -> usize {
    let op = decode_opcode(code[pc], decode_key);
    if op_has_aux(op) && pc + 1 < code.len() {
        2
    } else {
        1
    }
}

/// Compute branch target PC (if any) and whether execution can fall through to next PC.
fn branch_info(code: &[u32], pc: usize, decode_key: u16) -> (Option<usize>, bool, bool) {
    let word = code[pc];
    let op = decode_opcode(word, decode_key);
    let width = insn_width(code, pc, decode_key);
    let next_pc = pc + width;
    let d = (word >> 16) as i16 as isize;
    let e = (word as i32 >> 8) as isize;

    let target_from = |offset: isize| -> Option<usize> {
        let t = (pc as isize) + 1 + offset;
        if t >= 0 && (t as usize) < code.len() {
            Some(t as usize)
        } else {
            None
        }
    };

    match op {
        // RETURN (22): terminates block, no fallthrough
        22 => (None, false, false),
        // JUMP (23), JUMPBACK (24), FORGPREP_INEXT (59), FORGPREP_NEXT (61), FORGPREP (76):
        // unconditional relative jump (d)
        23 | 24 | 59 | 61 | 76 => (target_from(d), false, true),
        // JUMPX (67): unconditional relative jump (e)
        67 => (target_from(e), false, true),
        // Conditional jumps (d): JUMPIF*, FORNPREP (56), FORNLOOP (57), FORGLOOP (58), JUMPXEQK* (77..=80)
        25..=32 | 56..=58 | 77..=80 => (target_from(d), true, true),
        // Non-branching
        _ => {
            let _ = next_pc;
            (None, true, false)
        }
    }
}

fn format_const_short(proto: &LuauProto, idx: usize) -> String {
    match proto.constants.get(idx) {
        Some(LuauConst::Nil) => "nil".to_owned(),
        Some(LuauConst::Bool(b)) => b.to_string(),
        Some(LuauConst::Number(n)) => format!("{n}"),
        Some(LuauConst::Integer(i)) => format!("{i}"),
        Some(LuauConst::String(s)) => format!("\"{}\"", sanitize_comment_line(s, 36)),
        Some(LuauConst::Import(parts)) => parts.join("."),
        Some(LuauConst::Closure(id)) => format!("proto#{id}"),
        Some(LuauConst::Table(keys)) => {
            if keys.is_empty() {
                "{}".to_owned()
            } else {
                format!(
                    "{{ {} }}",
                    keys.iter().take(4).cloned().collect::<Vec<_>>().join(", ")
                )
            }
        }
        Some(LuauConst::Vector(x, y, z)) => format!("Vector3({x}, {y}, {z})"),
        Some(LuauConst::Class { name, .. }) => format!("class {}", sanitize_comment_line(name, 36)),
        None => format!("K[{idx}]"),
    }
}

fn lift_instruction(
    proto: &LuauProto,
    pc: usize,
    decode_key: u16,
    pc_to_bb: &BTreeMap<usize, usize>,
) -> String {
    let code = &proto.instructions;
    let word = code[pc];
    let op = decode_opcode(word, decode_key);
    let a = ((word >> 8) & 0xff) as usize;
    let b = ((word >> 16) & 0xff) as usize;
    let c = ((word >> 24) & 0xff) as usize;
    let d = (word >> 16) as i16;
    let has_aux = op_has_aux(op) && pc + 1 < code.len();
    let aux = if has_aux { code[pc + 1] } else { 0 };

    let bb_label = |target: Option<usize>| -> String {
        match target.and_then(|t| pc_to_bb.get(&t)) {
            Some(bb) => format!("BB_{bb}"),
            None => "BB_?".to_owned(),
        }
    };

    match op {
        2 => format!("r{a} = nil"),
        3 => format!("r{a} = {}", b != 0),
        4 => format!("r{a} = {d}"),
        5 => format!("r{a} = {}", format_const_short(proto, d as usize)),
        66 => format!("r{a} = {}", format_const_short(proto, aux as usize)),
        6 => format!("r{a} = r{b}"),
        7 => format!("r{a} = _ENV[{}]", format_const_short(proto, aux as usize)),
        8 => format!("_ENV[{}] = r{a}", format_const_short(proto, aux as usize)),
        9 => format!("r{a} = upval[{b}]"),
        10 => format!("upval[{b}] = r{a}"),
        12 => format!("r{a} = {}", format_const_short(proto, d as usize)),
        13 => format!("r{a} = r{b}[r{c}]"),
        14 => format!("r{b}[r{c}] = r{a}"),
        15 => format!("r{a} = r{b}[{}]", format_const_short(proto, aux as usize)),
        16 => format!("r{b}[{}] = r{a}", format_const_short(proto, aux as usize)),
        17 => format!("r{a} = r{b}[{}]", c + 1),
        18 => format!("r{b}[{}] = r{a}", c + 1),
        19 => {
            let pid = proto.child_protos.get(d as usize).copied().unwrap_or(0);
            format!("r{a} = closure(proto#{pid})")
        }
        64 => format!(
            "r{a} = dupclosure({})",
            format_const_short(proto, d as usize)
        ),
        20 => format!(
            "r{a} = r{b}:{}",
            format_const_short(proto, aux as usize).trim_matches('"')
        ),
        21 => {
            let args = if b == 0 {
                "...".to_owned()
            } else if b == 1 {
                String::new()
            } else {
                (1..b)
                    .map(|k| format!("r{}", a + k))
                    .collect::<Vec<_>>()
                    .join(", ")
            };
            if c == 1 {
                format!("r{a}({args})")
            } else {
                format!("r{a} = r{a}({args})")
            }
        }
        22 => {
            if b == 1 {
                "return".to_owned()
            } else if b == 0 {
                format!("return r{a}...")
            } else {
                let vals = (0..(b - 1))
                    .map(|k| format!("r{}", a + k))
                    .collect::<Vec<_>>()
                    .join(", ");
                format!("return {vals}")
            }
        }
        23 | 24 | 67 => {
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            format!("goto {}", bb_label(tgt))
        }
        25 => {
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            format!("if r{a} then goto {} end", bb_label(tgt))
        }
        26 => {
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            format!("if not r{a} then goto {} end", bb_label(tgt))
        }
        27..=32 => {
            let cmp = match op {
                27 => "==",
                28 => "<=",
                29 => "<",
                30 => "~=",
                31 => ">",
                _ => ">=",
            };
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            format!("if r{a} {cmp} r{aux} then goto {} end", bb_label(tgt))
        }
        33..=38 => {
            let sym = match op {
                33 => "+",
                34 => "-",
                35 => "*",
                36 => "/",
                37 => "%",
                _ => "^",
            };
            format!("r{a} = r{b} {sym} r{c}")
        }
        39..=44 => {
            let sym = match op {
                39 => "+",
                40 => "-",
                41 => "*",
                42 => "/",
                43 => "%",
                _ => "^",
            };
            format!("r{a} = r{b} {sym} {}", format_const_short(proto, c))
        }
        49 => format!("r{a} = r{b} .. r{c}"),
        50 => format!("r{a} = not r{b}"),
        51 => format!("r{a} = -r{b}"),
        52 => format!("r{a} = #r{b}"),
        53 => format!("r{a} = {{}}"),
        54 => format!("r{a} = {}", format_const_short(proto, d as usize)),
        77 => {
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            let cmp = if (aux & 0x8000_0000) != 0 { "~=" } else { "==" };
            format!("if r{a} {cmp} nil then goto {} end", bb_label(tgt))
        }
        78..=80 => {
            let (tgt, _, _) = branch_info(code, pc, decode_key);
            let cmp = if (aux & 0x8000_0000) != 0 { "~=" } else { "==" };
            let kval = if op == 78 {
                ((aux & 1) != 0).to_string()
            } else {
                format_const_short(proto, (aux & 0x00ff_ffff) as usize)
            };
            format!("if r{a} {cmp} {kval} then goto {} end", bb_label(tgt))
        }
        _ => {
            let name = OPCODE_NAMES.get(op as usize).copied().unwrap_or("OP?");
            format!("{name} r{a}, {b}, {c}")
        }
    }
}

/// Build a basic-block Control-Flow Graph & lifted MLIL for one [`LuauProto`].
pub fn build_proto_cfg(proto: &LuauProto, decode_key: u16, max_blocks: usize) -> ProtoCfg {
    let code = &proto.instructions;
    if code.is_empty() {
        return ProtoCfg {
            proto_index: proto.index,
            debug_name: proto.debug_name.clone(),
            block_count: 0,
            edge_count: 0,
            loop_header_count: 0,
            cyclomatic_complexity: 1,
            blocks: Vec::new(),
        };
    }

    // Pass 1: discover instruction offsets and basic-block leaders.
    let mut valid_pcs = BTreeSet::new();
    let mut leaders = BTreeSet::new();
    let mut loop_headers = BTreeSet::new();
    leaders.insert(0usize);

    let mut pc = 0usize;
    while pc < code.len() {
        valid_pcs.insert(pc);
        let width = insn_width(code, pc, decode_key);
        let next_pc = pc + width;
        let (target, fallthrough, is_branch) = branch_info(code, pc, decode_key);
        if let Some(t) = target {
            leaders.insert(t);
            if t <= pc {
                loop_headers.insert(t);
            }
        }
        if (is_branch || !fallthrough) && next_pc < code.len() {
            leaders.insert(next_pc);
        }
        pc = next_pc;
    }

    // Keep only leaders aligned to real instruction boundaries.
    let sorted_leaders: Vec<usize> = leaders
        .into_iter()
        .filter(|l| valid_pcs.contains(l))
        .take(max_blocks)
        .collect();
    let pc_to_bb: BTreeMap<usize, usize> = sorted_leaders
        .iter()
        .enumerate()
        .map(|(bb, &l)| (l, bb))
        .collect();

    let mut blocks: Vec<BasicBlock> = Vec::with_capacity(sorted_leaders.len());
    for (bb_id, &start_pc) in sorted_leaders.iter().enumerate() {
        let end_pc = sorted_leaders.get(bb_id + 1).copied().unwrap_or(code.len());
        let mut lifted = Vec::new();
        let mut last_pc = start_pc;
        let mut cur = start_pc;
        while cur < end_pc {
            last_pc = cur;
            let op = decode_opcode(code[cur], decode_key);
            if op != 0 && op != 65 && op != 70 && lifted.len() < 48 {
                lifted.push(lift_instruction(proto, cur, decode_key, &pc_to_bb));
            }
            cur += insn_width(code, cur, decode_key);
        }

        let mut succs = Vec::new();
        let (target, fallthrough, _) = branch_info(code, last_pc, decode_key);
        if let Some(t) = target
            && let Some(&tbb) = pc_to_bb.get(&t)
        {
            succs.push(tbb);
        }
        if fallthrough
            && end_pc < code.len()
            && let Some(&nbb) = pc_to_bb.get(&end_pc)
            && !succs.contains(&nbb)
        {
            succs.push(nbb);
        }

        blocks.push(BasicBlock {
            id: bb_id,
            start_pc,
            end_pc,
            is_loop_header: loop_headers.contains(&start_pc),
            successors: succs,
            predecessors: Vec::new(),
            lifted_ops: lifted,
        });
    }

    let mut edge_count = 0usize;
    for bb_id in 0..blocks.len() {
        let succs = blocks[bb_id].successors.clone();
        edge_count += succs.len();
        for s in succs {
            if s < blocks.len() && !blocks[s].predecessors.contains(&bb_id) {
                blocks[s].predecessors.push(bb_id);
            }
        }
    }

    let block_count = blocks.len();
    let loop_header_count = blocks.iter().filter(|b| b.is_loop_header).count();
    let cyclomatic_complexity = edge_count.saturating_sub(block_count) + 2;

    ProtoCfg {
        proto_index: proto.index,
        debug_name: proto.debug_name.clone(),
        block_count,
        edge_count,
        loop_header_count,
        cyclomatic_complexity,
        blocks,
    }
}

/// Render a [`ProtoCfg`] as readable commented pseudo-Luau MLIL blocks.
pub fn format_cfg_comments(cfg: &ProtoCfg, max_blocks: usize) -> String {
    let mut out = String::new();
    let name = cfg.debug_name.as_deref().unwrap_or("<anonymous>");
    let _ = writeln!(
        out,
        "-- CFG proto#{} '{}' | blocks={} edges={} loops={} complexity={}",
        cfg.proto_index,
        sanitize_comment_line(name, 48),
        cfg.block_count,
        cfg.edge_count,
        cfg.loop_header_count,
        cfg.cyclomatic_complexity
    );
    for bb in cfg.blocks.iter().take(max_blocks) {
        let loop_tag = if bb.is_loop_header { " [LOOP]" } else { "" };
        let succ_s = if bb.successors.is_empty() {
            "EXIT".to_owned()
        } else {
            bb.successors
                .iter()
                .map(|s| format!("BB_{s}"))
                .collect::<Vec<_>>()
                .join(", ")
        };
        let _ = writeln!(
            out,
            "--   BB_{} (pc {}..{}){} -> [{}]:",
            bb.id, bb.start_pc, bb.end_pc, loop_tag, succ_s
        );
        for op in bb.lifted_ops.iter().take(12) {
            let _ = writeln!(out, "--     {op}");
        }
        if bb.lifted_ops.len() > 12 {
            let _ = writeln!(out, "--     ... (+{} more ops)", bb.lifted_ops.len() - 12);
        }
    }
    out
}
