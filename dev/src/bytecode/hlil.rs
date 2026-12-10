//! Structured High-Level IL (HLIL) pseudo-Luau control-flow recovery on top of [`ProtoCfg`].
//!
//! Uses iterative dominator analysis (Cooper-Harvey-Kennedy) + natural loop detection
//! to fold basic blocks into readable `while`, `if ... then ... else ... end`, and
//! expression-folded pseudo-Luau statements — even when external decompilers refuse
//! a script due to residual `goto`/label complexity.

use super::cfg::{BasicBlock, ProtoCfg};
use super::opcodes::sanitize_comment_line;
use std::collections::{BTreeMap, BTreeSet};
use std::fmt::Write as _;

/// Compute immediate dominators (`idom[bb]`) for every reachable basic block in `cfg`.
pub fn compute_dominators(cfg: &ProtoCfg) -> Vec<Option<usize>> {
    let n = cfg.blocks.len();
    if n == 0 {
        return Vec::new();
    }
    // Reverse post-order (RPO) from entry BB_0
    let mut visited = vec![false; n];
    let mut postorder = Vec::with_capacity(n);
    fn dfs(u: usize, cfg: &ProtoCfg, visited: &mut [bool], post: &mut Vec<usize>) {
        visited[u] = true;
        for &v in &cfg.blocks[u].successors {
            if v < cfg.blocks.len() && !visited[v] {
                dfs(v, cfg, visited, post);
            }
        }
        post.push(u);
    }
    dfs(0, cfg, &mut visited, &mut postorder);
    postorder.reverse();

    let mut rpo_num = vec![usize::MAX; n];
    for (idx, &bb) in postorder.iter().enumerate() {
        rpo_num[bb] = idx;
    }

    let mut idom: Vec<Option<usize>> = vec![None; n];
    idom[0] = Some(0);

    let intersect = |mut b1: usize, mut b2: usize, idom: &[Option<usize>]| -> usize {
        let mut guard = 0usize;
        while b1 != b2 && guard < n * 2 {
            guard += 1;
            while rpo_num[b1] > rpo_num[b2] {
                match idom[b1] {
                    Some(p) if p != b1 => b1 = p,
                    _ => break,
                }
            }
            while rpo_num[b2] > rpo_num[b1] {
                match idom[b2] {
                    Some(p) if p != b2 => b2 = p,
                    _ => break,
                }
            }
            if rpo_num[b1] == rpo_num[b2] && b1 != b2 {
                break;
            }
        }
        b1
    };

    let mut changed = true;
    let mut iters = 0usize;
    while changed && iters < 32 {
        changed = false;
        iters += 1;
        for &b in postorder.iter().skip(1) {
            let mut new_idom: Option<usize> = None;
            for &p in &cfg.blocks[b].predecessors {
                if p < n && idom[p].is_some() {
                    new_idom = Some(match new_idom {
                        None => p,
                        Some(cur) => intersect(p, cur, &idom),
                    });
                }
            }
            if new_idom.is_some() && idom[b] != new_idom {
                idom[b] = new_idom;
                changed = true;
            }
        }
    }
    idom
}

fn dominates(a: usize, mut b: usize, idom: &[Option<usize>]) -> bool {
    if a == b {
        return true;
    }
    let mut steps = 0usize;
    while steps < idom.len() {
        steps += 1;
        match idom[b] {
            Some(parent) if parent == a => return true,
            Some(parent) if parent == b => return false,
            Some(parent) => b = parent,
            None => return false,
        }
    }
    false
}

/// Detect natural loops keyed by loop header block ID -> set of body blocks.
pub fn detect_natural_loops(
    cfg: &ProtoCfg,
    idom: &[Option<usize>],
) -> BTreeMap<usize, BTreeSet<usize>> {
    let mut loops: BTreeMap<usize, BTreeSet<usize>> = BTreeMap::new();
    for bb in &cfg.blocks {
        for &succ in &bb.successors {
            if succ < cfg.blocks.len() && dominates(succ, bb.id, idom) {
                let body = loops.entry(succ).or_default();
                body.insert(succ);
                let mut stack = Vec::new();
                if body.insert(bb.id) {
                    stack.push(bb.id);
                }
                while let Some(cur) = stack.pop() {
                    for &pred in &cfg.blocks[cur].predecessors {
                        if pred < cfg.blocks.len() && body.insert(pred) {
                            stack.push(pred);
                        }
                    }
                }
            }
        }
    }
    loops
}

/// Parse a branch tail `if <cond> then goto BB_<t> end` into `(<cond>, target_bb)`.
fn parse_cond_branch(stmt: &str) -> Option<(&str, usize)> {
    let rest = stmt.strip_prefix("if ")?;
    let (cond, tail) = rest.split_once(" then goto BB_")?;
    let num = tail.strip_suffix(" end")?;
    let target = num.parse::<usize>().ok()?;
    Some((cond, target))
}

fn negate_cond(cond: &str) -> String {
    if let Some(inner) = cond.strip_prefix("not ") {
        return inner.to_owned();
    }
    for (op, inv) in [
        (" == ", " ~= "),
        (" ~= ", " == "),
        (" <= ", " > "),
        (" >= ", " < "),
        (" < ", " >= "),
        (" > ", " <= "),
    ] {
        if let Some((lhs, rhs)) = cond.split_once(op) {
            return format!("{lhs}{inv}{rhs}");
        }
    }
    format!("not ({cond})")
}

/// Fold trivial `rX = <imm>; if rY <op> rX` pairs within one basic block for cleaner HLIL.
fn fold_block_ops(ops: &[String]) -> Vec<String> {
    let mut out: Vec<String> = Vec::with_capacity(ops.len());
    let mut i = 0usize;
    while i < ops.len() {
        if i + 1 < ops.len()
            && let Some((lhs, rhs)) = ops[i].split_once(" = ")
            && lhs.starts_with('r')
            && lhs[1..].bytes().all(|b| b.is_ascii_digit())
            && (rhs.parse::<f64>().is_ok()
                || rhs == "nil"
                || rhs == "true"
                || rhs == "false"
                || (rhs.starts_with('"') && rhs.ends_with('"')))
            && ops[i + 1].starts_with("if ")
            && ops[i + 1].contains(lhs)
        {
            let needle = format!(" {lhs} ");
            let repl = format!(" {rhs} ");
            if ops[i + 1].contains(&needle) {
                out.push(ops[i + 1].replacen(&needle, &repl, 1));
                i += 2;
                continue;
            }
        }
        out.push(ops[i].clone());
        i += 1;
    }
    out
}

struct HlilEmitter<'a> {
    cfg: &'a ProtoCfg,
    loops: BTreeMap<usize, BTreeSet<usize>>,
    emitted: BTreeSet<usize>,
    limit: usize,
    out: String,
}

impl<'a> HlilEmitter<'a> {
    fn emit_block(&mut self, bb_id: usize, indent: usize, stop_at: Option<usize>) {
        if bb_id >= self.limit
            || Some(bb_id) == stop_at
            || !self.emitted.insert(bb_id)
            || indent > 6
        {
            return;
        }
        let pad = "  ".repeat(indent);
        let bb: &BasicBlock = &self.cfg.blocks[bb_id];
        let ops = fold_block_ops(&bb.lifted_ops);

        // Natural loop header structuring
        if let Some(loop_body) = self.loops.get(&bb_id).cloned() {
            let exit_bb = bb
                .successors
                .iter()
                .copied()
                .find(|s| !loop_body.contains(s));
            let body_next = bb
                .successors
                .iter()
                .copied()
                .find(|&s| s != bb_id && loop_body.contains(&s));

            let mut header_cond = "true".to_owned();
            let mut body_ops = ops.as_slice();
            if let Some(last) = ops.last()
                && let Some((cond, tgt)) = parse_cond_branch(last)
            {
                body_ops = &ops[..ops.len() - 1];
                header_cond = if Some(tgt) == exit_bb {
                    negate_cond(cond)
                } else {
                    cond.to_owned()
                };
            }
            let _ = writeln!(self.out, "-- {pad}while {header_cond} do -- [BB_{bb_id}]");
            for stmt in body_ops.iter().take(10) {
                let _ = writeln!(self.out, "-- {pad}  {stmt}");
            }
            if let Some(next_b) = body_next {
                self.emit_block(next_b, indent + 1, exit_bb.or(Some(bb_id)));
            }
            // Emit any remaining blocks inside the loop body
            for &member in &loop_body {
                if member != bb_id && !self.emitted.contains(&member) && member < self.limit {
                    self.emit_block(member, indent + 1, exit_bb);
                }
            }
            let _ = writeln!(self.out, "-- {pad}end");
            if let Some(ex) = exit_bb {
                self.emit_block(ex, indent, stop_at);
            }
            return;
        }

        // 2-way structured if / else diamond or triangle
        if bb.successors.len() == 2
            && let Some(last) = ops.last()
            && let Some((cond, jump_tgt)) = parse_cond_branch(last)
        {
            for stmt in ops[..ops.len() - 1].iter().take(10) {
                let _ = writeln!(self.out, "-- {pad}{stmt}");
            }
            let fallthrough = bb
                .successors
                .iter()
                .copied()
                .find(|&s| s != jump_tgt)
                .unwrap_or(jump_tgt);
            let fall_succs = self
                .cfg
                .blocks
                .get(fallthrough)
                .map(|b| b.successors.as_slice())
                .unwrap_or(&[]);
            let jump_succs = self
                .cfg
                .blocks
                .get(jump_tgt)
                .map(|b| b.successors.as_slice())
                .unwrap_or(&[]);
            if fall_succs.len() == 1 && fall_succs[0] == jump_tgt {
                let _ = writeln!(self.out, "-- {pad}if {} then", negate_cond(cond));
                self.emit_block(fallthrough, indent + 1, Some(jump_tgt));
                let _ = writeln!(self.out, "-- {pad}end");
                self.emit_block(jump_tgt, indent, stop_at);
                return;
            }
            if fall_succs.len() == 1 && jump_succs.len() == 1 && fall_succs[0] == jump_succs[0] {
                let merge = fall_succs[0];
                let _ = writeln!(self.out, "-- {pad}if {} then", negate_cond(cond));
                self.emit_block(fallthrough, indent + 1, Some(merge));
                let _ = writeln!(self.out, "-- {pad}else");
                self.emit_block(jump_tgt, indent + 1, Some(merge));
                let _ = writeln!(self.out, "-- {pad}end");
                self.emit_block(merge, indent, stop_at);
                return;
            }
            let _ = writeln!(
                self.out,
                "-- {pad}if {} then -- BB_{fallthrough}",
                negate_cond(cond)
            );
            self.emit_block(fallthrough, indent + 1, stop_at);
            let _ = writeln!(self.out, "-- {pad}else -- BB_{jump_tgt}");
            self.emit_block(jump_tgt, indent + 1, stop_at);
            let _ = writeln!(self.out, "-- {pad}end");
            return;
        }

        // Linear / terminal block
        for stmt in ops.iter().take(12) {
            if !stmt.starts_with("goto BB_")
                || bb.successors.len() != 1
                || self.emitted.contains(&bb.successors[0])
            {
                let _ = writeln!(self.out, "-- {pad}{stmt}");
            }
        }
        if bb.successors.len() == 1 {
            self.emit_block(bb.successors[0], indent, stop_at);
        }
    }
}

/// Emit structured pseudo-Luau HLIL comments for one [`ProtoCfg`].
pub fn render_hlil_comments(cfg: &ProtoCfg, max_blocks: usize) -> String {
    if cfg.blocks.is_empty() {
        return String::new();
    }
    let idom = compute_dominators(cfg);
    let loops = detect_natural_loops(cfg, &idom);
    let name = cfg.debug_name.as_deref().unwrap_or("<anonymous>");
    let mut out = String::new();
    let _ = writeln!(
        out,
        "-- HLIL proto#{} '{}' | blocks={} loops={} complexity={}",
        cfg.proto_index,
        sanitize_comment_line(name, 48),
        cfg.block_count,
        loops.len(),
        cfg.cyclomatic_complexity
    );

    let limit = cfg.blocks.len().min(max_blocks);
    let mut emitter = HlilEmitter {
        cfg,
        loops,
        emitted: BTreeSet::new(),
        limit,
        out,
    };
    emitter.emit_block(0, 1, None);
    for bb_id in 0..limit {
        if !emitter.emitted.contains(&bb_id) {
            let _ = writeln!(emitter.out, "--   ::BB_{bb_id}::");
            emitter.emit_block(bb_id, 2, None);
        }
    }
    emitter.out
}
