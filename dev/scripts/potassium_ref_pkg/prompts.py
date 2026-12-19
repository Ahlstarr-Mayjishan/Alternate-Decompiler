"""ProximityPrompt table (`_ref/PROMPTS.md`): live instances (`gameContext.proximityPrompts`) joined to script handlers.

Instances carry text/hold/distance; scripts carry handlers, keys and effects. One lexer pass per script that mentions
a prompt (comments are already dropped by the lexer); handler spans use the keybinds block structure and bisect over
sorted token positions, so there is no per-row source rescan. Instance rows join to scripts only through a string
literal equal to the prompt's leaf name (at most 3 scripts), otherwise the handler stays `?`.
"""
from __future__ import annotations

import re
from bisect import bisect_left, bisect_right

from .keybinds import _args, _structure
from .luau_parser import SyntaxIssue, lex
from .model import PAGE_BYTES, canonical_site_key, md, normalize_logical_path
from . import privacy

KIND_RULE = ("Kind: ClientHoldTween = a client PromptButtonHoldBegan/Ended handler tweens or animates; "
             "ServerChannelled = hold > 0 and Triggered fires a remote/attribute or runs server-side; "
             "Instant = hold 0 or absent with a Triggered handler; ? = no evidence.")
_GATE = ('ProximityPrompt', 'HoldDuration', 'PromptButtonHold', 'PromptTriggered')
_PROPS = frozenset(('HoldDuration', 'ActionText', 'ObjectText', 'KeyboardKeyCode', 'GamepadKeyCode',
                    'RequiresLineOfSight', 'MaxActivationDistance'))
_SIGNALS = frozenset(('Triggered', 'PromptTriggered', 'PromptButtonHoldBegan', 'PromptButtonHoldEnded'))
_HOLD_SIGNALS = frozenset(('PromptButtonHoldBegan', 'PromptButtonHoldEnded'))
_ANIM_PROPS = frozenset(('Size', 'Position', 'Rotation', 'BackgroundTransparency', 'ImageTransparency', 'Value', 'Progress'))
_SENDS = frozenset(('FireServer', 'InvokeServer', 'FireClient', 'FireAllClients', 'SetAttribute'))
_LOOKUPS = frozenset(('FindFirstChild', 'WaitForChild', 'FindFirstDescendant', 'GetChild'))
_GENERIC = frozenset(('ProximityPrompt', 'Prompt', 'ProximityPromptService'))
_DIGITS = re.compile(r'\d+')
TEXT_CAP = 40


def _cap(text, n=TEXT_CAP):
    text = ' '.join(str(text or '').split())
    return text if len(text) <= n else text[:n - 1] + '…'


def _owner(ts, j):
    parts = []
    while j >= 0 and ts[j].kind == 'name' and len(parts) < 4:
        parts.append(ts[j].value)
        if j >= 2 and ts[j - 1].syntax == '.':
            j -= 2
        else:
            break
    return '.'.join(reversed(parts))


def _kind(hold, tween, effects, server, handled):
    if tween:
        return 'ClientHoldTween'
    if hold is not None and hold > 0:
        return 'ServerChannelled' if handled and (effects or server) else '?'
    return 'Instant' if hold == 0 or handled else '?'


def _scan_scripts(export, scripts, leaves):
    """Return (script rows, leaf -> [script rows]). One lexer pass per gated script."""
    out, by_leaf = [], {}
    for node in export.scripts:
        text = node.text
        if node.missing or not text or not any(x in text for x in _GATE):
            continue
        try:
            ts = lex(text)
        except SyntaxIssue:
            continue
        pairs = _structure(ts)
        info = (scripts or {}).get(node.id) or {}
        ctx = str(info.get('executionContext') or '')
        server = ctx.startswith('server') or ctx == 'workspace-script' or getattr(node, 'cls', '') == 'Script'
        names, signals, anim, effects = {}, [], [], []
        owners, hits = {}, set()

        def row(owner, line):
            r = owners.get(owner)
            if r is None:
                r = owners[owner] = {'owner': owner, 'line': line, 'hold': None, 'action': '', 'object': '', 'keys': set(),
                                     'handled': False, 'tween': False, 'effects': set(), 'handlerLine': None}
            r['line'] = min(r['line'], line)
            return r

        for i, t in enumerate(ts):
            s, v = t.syntax, t.value
            if s == 'function' and i + 1 < len(ts) and ts[i + 1].kind == 'name':
                names.setdefault(ts[i + 1].value, i)
            if s == '=' and i and i + 1 < len(ts) and ts[i + 1].syntax == 'function':
                names.setdefault(ts[i - 1].value, i + 1)
            if t.kind == 'string' and v in leaves and i >= 2 and (ts[i - 1].syntax == '[' or (
                    ts[i - 1].syntax == '(' and ts[i - 2].value in _LOOKUPS)):
                hits.add(v)
            if v in _SENDS and t.kind == 'name' and i and ts[i - 1].syntax == ':':
                val = (ts[i - 2].value + ':' + v) if i >= 2 else v
                if v == 'SetAttribute' and i + 2 < len(ts) and ts[i + 2].kind == 'string':
                    val = 'attr:' + ts[i + 2].value
                effects.append((i, val))
            if t.kind == 'name' and ('Tween' in v or v in ('Play', 'Lerp')):
                anim.append(i)
            if v in _PROPS and t.kind == 'name' and i >= 2 and ts[i - 1].syntax == '.' and i + 2 < len(ts) and ts[i + 1].syntax == '=':
                owner = _owner(ts, i - 2)
                if not owner:
                    continue
                r = row(owner, t.line)
                val = ts[i + 2]
                if v == 'HoldDuration' and val.kind == 'number':
                    try:
                        r['hold'] = float(val.value)
                    except ValueError:
                        pass
                elif v in ('ActionText', 'ObjectText') and val.kind == 'string':
                    r['action' if v == 'ActionText' else 'object'] = val.value
                elif v in ('KeyboardKeyCode', 'GamepadKeyCode') and val.syntax == 'Enum' and i + 6 < len(ts):
                    r['keys'].add(ts[i + 6].value)
            elif v in _ANIM_PROPS and i and ts[i - 1].syntax == '.' and i + 1 < len(ts) and ts[i + 1].syntax == '=':
                anim.append(i)
            elif v == 'Instance' and i >= 2 and ts[i - 1].syntax == '=' and i + 4 < len(ts) and ts[i + 1].syntax == '.' \
                    and ts[i + 2].value == 'new' and ts[i + 4].value == 'ProximityPrompt':
                owner = _owner(ts, i - 2)
                if owner:
                    row(owner, t.line)
            elif v in _SIGNALS and i >= 2 and ts[i - 1].syntax == '.' and i + 3 < len(ts) and ts[i + 1].syntax == ':' \
                    and ts[i + 2].value in ('Connect', 'Once', 'ConnectParallel') and ts[i + 3].syntax == '(':
                signals.append((i, v, i + 3))
        if not owners and not signals:
            continue
        lines = [t.line for t in ts]
        for edge in info.get('remotes', []):
            if edge.get('mode') == 'send':
                target = getattr(export, 'nodes', {}).get(edge.get('target'))
                if target:
                    effects.append((bisect_left(lines, edge.get('line', 0)), canonical_site_key(target.logical)))
        effects.sort()
        epos = [x[0] for x in effects]
        path = canonical_site_key(normalize_logical_path(node.logical))
        for i, sig, opening in signals:
            owner = _owner(ts, i - 2) or '?'
            r = row(owner, ts[i].line)
            args = _args(ts, pairs, opening)
            a = args[0][0] if args else opening
            f = a if ts[a].syntax == 'function' else names.get(ts[a].value)
            lo, hi = (f, pairs.get(f, f)) if f is not None else (a, a)
            r['handlerLine'] = min(r['handlerLine'] or ts[lo].line, ts[lo].line)
            r['handled'] = True
            for _, val in effects[bisect_left(epos, lo):bisect_right(epos, hi)]:
                r['effects'].add(val)
            if sig in _HOLD_SIGNALS and not server and bisect_left(anim, lo) < bisect_right(anim, hi):
                r['tween'] = True
        mine = []
        for r in owners.values():
            r.update(path=path, server=server)
            mine.append(r)
            out.append(r)
        for leaf in hits:
            by_leaf.setdefault(leaf, []).extend(x for x in mine if x['handled'] or x['tween'])
    return out, by_leaf


def build_prompts(export, scripts=None) -> dict:
    ctx = (getattr(export, 'manifest', None) or {}).get('gameContext')
    live = ctx.get('proximityPrompts') if isinstance(ctx, dict) and isinstance(ctx.get('proximityPrompts'), list) else []
    leaves = {}
    inst = {}
    for p in live:
        if not isinstance(p, dict) or not p.get('path'):
            continue
        path = canonical_site_key(normalize_logical_path(str(p['path']).replace('.', '/')))
        hold = p.get('holdDuration')
        hold = float(hold) if isinstance(hold, (int, float)) and not isinstance(hold, bool) else None
        key = (_DIGITS.sub('#', path), str(p.get('actionText') or ''), str(p.get('objectText') or ''), hold)
        entry = inst.get(key)
        if entry is None:
            inst[key] = {'path': path, 'action': key[1], 'object': key[2], 'hold': hold, 'count': 1}
        else:
            entry['count'] += 1
            entry['path'] = min(entry['path'], path)
        leaf = path.rsplit('/', 1)[-1]
        if leaf not in _GENERIC:
            leaves[leaf] = True
    script_rows, by_leaf = _scan_scripts(export, scripts, leaves)
    consumed, rows = set(), []
    for key in sorted(inst, key=lambda k: (inst[k]['path'], k)):
        e = inst[key]
        joined = {id(r): r for r in by_leaf.get(e['path'].rsplit('/', 1)[-1], [])}
        matched = sorted(joined.values(), key=lambda r: (r['path'], r['line'], r['owner']))
        if len({r['path'] for r in matched}) > 3:
            matched = []
        consumed.update(id(r) for r in matched)
        effects = sorted({x for r in matched for x in r['effects']})
        handled = any(r['handled'] for r in matched)
        first = next((r for r in matched if r['handlerLine']), None)
        rows.append({'prompt': e['path'], 'count': e['count'], 'action': e['action'], 'object': e['object'],
                     'keys': sorted({k for r in matched for k in r['keys']}), 'hold': e['hold'],
                     'handler': f"{first['path']}:{first['handlerLine']}" if first else '', 'effects': effects,
                     'kind': _kind(e['hold'], any(r['tween'] for r in matched), effects, any(r['server'] for r in matched), handled),
                     'src': 'instance'})
    for r in script_rows:
        if id(r) in consumed:
            continue
        effects = sorted(r['effects'])
        rows.append({'prompt': f"{r['owner']} @ {r['path']}", 'count': 1, 'action': r['action'], 'object': r['object'],
                     'keys': sorted(r['keys']), 'hold': r['hold'],
                     'handler': f"{r['path']}:{r['handlerLine']}" if r['handlerLine'] else f"{r['path']}:{r['line']}",
                     'effects': effects, 'kind': _kind(r['hold'], r['tween'], effects, r['server'], r['handled']), 'src': 'script'})
    names = privacy.active()
    clean = {}
    for r in rows:
        r = names.scrub_obj(r)
        r['action'], r['object'] = _cap(r['action']), _cap(r['object'])
        clean.setdefault(json_key(r), r)
    ordered = [clean[k] for k in sorted(clean)]
    kinds = {}
    for r in ordered:
        kinds[r['kind']] = kinds.get(r['kind'], 0) + 1
    return {'rows': ordered, 'kindCounts': dict(sorted(kinds.items())), 'instanceCount': len(live)}


def json_key(r):
    return (r['prompt'], r['handler'], r['action'], r['object'], str(r['hold']), r['kind'], tuple(r['keys']), tuple(r['effects']))


def _cell(r):
    text = ' / '.join(x for x in (r['action'], r['object']) if x) or '-'
    hold = '-' if r['hold'] is None else f"{r['hold']:g}"
    name = r['prompt'] + (f" (x{r['count']})" if r['count'] > 1 else '')
    return '| ' + ' | '.join(md(str(v)) for v in (name, text, ', '.join(r['keys']) or '?', hold, r['handler'] or '?',
                                                  ', '.join(r['effects']) or '-', r['kind'])) + ' |'


def render_prompts_markdown(table, bounded_preview):
    rows = table.get('rows', [])
    header = '| Prompt | Action/Object text | Key | Hold s | Handler file:line | Effect (remote/attr) | Kind |\n|---|---|---|---|---|---|---|\n'
    counts = ', '.join(f'{k} {v}' for k, v in (table.get('kindCounts') or {}).items()) or 'none'
    prefix = ('# ProximityPrompts\n\n[Interaction Surface](INTERACTION-SURFACE.md). Static + live-snapshot evidence; ? = unresolved.\n\n'
              f"{KIND_RULE}\n\n{len(rows)} row(s) ({counts}); {table.get('instanceCount', 0)} live instance(s) captured, clones collapsed (xN).\n\n")
    if not rows:
        return bounded_preview(prefix, ['No ProximityPrompt evidence found in available source.']), {}
    entries = [e if len(e.encode('utf-8')) < 3000 else e.encode('utf-8')[:2800].decode('utf-8', 'ignore') + ' ... |'
               for e in map(_cell, rows)]
    budget = PAGE_BYTES - 1500 - len(KIND_RULE.encode('utf-8'))
    chunks, current, size = [], [], 0
    for entry in entries:
        n = len((entry + '\n').encode('utf-8'))
        if current and size + n > budget:
            chunks.append(current)
            current, size = [], 0
        current.append(entry)
        size += n
    if current:
        chunks.append(current)
    pages = {}
    for i, chunk in enumerate(chunks[1:], 1):
        nav = '[Prompts](../PROMPTS.md)' + (f' · [Next](page-{i + 1}.md)' if i < len(chunks) - 1 else '')
        pages[f'prompts/page-{i}.md'] = bounded_preview(f'# ProximityPrompts — page {i}\n\n{nav}\n\n' + header, chunk)
    if pages:
        prefix += f"[Overflow: {len(pages)} page(s)](prompts/page-1.md).\n\n"
    return bounded_preview(prefix + header, chunks[0]), pages
