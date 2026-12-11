"""Offline Luau harness for exporter instrumentation: parse check, degrade/probe,
missing-source groups, hash-cache provenance and step timers.

Needs only the `luau` CLI (no cargo, no compiled TUI):
    python exporter_instrumentation.py --luau luau
"""
import argparse, json, subprocess, tempfile
from pathlib import Path

p = argparse.ArgumentParser()
p.add_argument('--luau', default='luau')
p.add_argument('--exporter', type=Path)
a = p.parse_args()
package = Path(__file__).resolve().parents[1]
template = (package / 'tests/exporter_harness.luau').read_text(encoding='utf-8')
prefix = template.split('local report=(function()')[0]
exporter = (a.exporter or package / 'Potassium Decompiler.luau').read_text(encoding='utf-8')

# Fresh script tree: every scenario adds its own scripts through add().
SETUP = '''
env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.OutputFormat="ahl"
for i=#scripts,1,-1 do scripts[i]=nil end
for i=#all,1,-1 do all[i]=nil end
local rs=node("ReplicatedStorage","ReplicatedStorage",game)
local function add(name,class,props)
 props=props or {}
 local n=node(name,class,rs,nil,props.hash or ("h_"..name))
 for k,v in pairs(props) do if k~="hash" then n[k]=v end end
 return n
end
local function bc(n) return string.char(6,3,0,1)..tostring(n.Name) end
local calls=0
'''
FINITE = '''
local function finite(v) return type(v)=="number" and v==v and v~=math.huge and v~=-math.huge end
for _,key in ipairs({"hash","sourceRead","bytecodeFetch","decompile","parseCheck","utf8Check","closureFallback","yieldWait","loopTotal","serialize","fileWrite"}) do
 assert(finite(report.stats.timing[key]) and report.stats.timing[key]>=0,"timing."..key)
 assert(finite(report.stats.timingCalls[key]),"timingCalls."..key)
end
assert(finite(report.stats.bytes.bytecode) and finite(report.stats.bytes.source))
assert(report.stats.timingCalls.loopTotal==#scripts and report.stats.timingCalls.serialize>0 and report.stats.timingCalls.fileWrite>0)
local groupSum=0;for _,c in pairs(report.stats.missingGroups) do groupSum+=c end
assert(groupSum==report.stats.failed,"group sum "..groupSum.." vs failed "..report.stats.failed)
assert(report.stats.missingGroups.unclassified==nil)
assert(report.stats.parseChecked+report.stats.parseUnchecked==#scripts-report.stats.failed)
assert(report.stats.failed==report.stats.sourceUnavailable+report.stats.decompileFailed+report.stats.invalidSource)
'''
EMIT = 'print("RESULT:"..encode({stats=report.stats,nodes=report.nodes,scripts=report.scripts,calls=calls}))'


def run(name, body, check=None, expect_stdout=()):
    script = prefix + SETUP + body + '\nlocal report=(function()\n' + exporter + '\nend)()\n' + FINITE + (check or '') + '\n' + EMIT + '\n'
    with tempfile.TemporaryDirectory(prefix='ahl-instr-') as d:
        path = Path(d) / 'test.luau'
        path.write_text(script, encoding='utf-8')
        r = subprocess.run([a.luau, str(path)], capture_output=True, text=True, encoding='utf-8', timeout=60)
    assert r.returncode == 0, (name, r.stdout[-2000:], r.stderr[-3000:])
    for text in expect_stdout:
        assert text in r.stdout, (name, text, r.stdout[-1500:])
    line = next(l for l in r.stdout.splitlines() if l.startswith('RESULT:'))
    return json.loads(line[7:]), r.stdout


passed = []

# (a) 15 failing decompiles, then 50 succeeding: one degrade episode, recovered by a probe.
res, out = run('degrade_probe_recover', '''
for i=1,65 do add(string.format("S%03d",i),"ModuleScript",{}) end
local getscriptbytecode=function(n) return bc(n) end
decompile=function(n) calls+=1;local k=tonumber(n.Name:sub(2));if k<=15 then return "-- Failed to decompile" end;return "return "..k end
''', '''
assert(report.stats.degradeEpisodes==1 and report.stats.probeAttempts==1 and report.stats.probeRecoveries==1)
assert(report.stats.degradedToBytecode==true and report.stats.degradedSkipped==24)
assert(calls==12+1+28,"native calls "..calls)
assert(report.stats.decompiled==29 and report.stats.failed==36)
assert(report.stats.missingGroups.decompile_error==12 and report.stats.missingGroups.bytecode_only_skipped==24)
for i,n in ipairs(report.nodes) do if n.name and tonumber(n.name:sub(2)) and tonumber(n.name:sub(2))>=37 then assert(n.status=="decompiled",n.name..":"..tostring(n.status)) end end
''')
assert res['stats']['decompiled'] == 29 and res['stats']['degradeEpisodes'] == 1
passed.append('degrade_probe_recover')

# Explicit bytecode mode never decompiles and never probes.
res, _ = run('bytecode_mode_no_probe', '''
env.__AHL_EXPORT_OPTIONS.DecompileMode="bytecode"
for i=1,60 do add(string.format("S%03d",i),"ModuleScript",{}) end
local getscriptbytecode=function(n) return bc(n) end
decompile=function() calls+=1;return "return 1" end
''', '''
assert(calls==0 and report.stats.probeAttempts==0 and report.stats.degradeEpisodes==0 and report.stats.degradedSkipped==0)
assert(report.stats.missingGroups.bytecode_only_skipped==60)
''')
passed.append('bytecode_mode_no_probe')

# (b) a source that fails loadstring: parseFailed, still exported, not missing.
res, _ = run('parse_failure', '''
add("Good","ModuleScript",{Source="return 1"})
add("Bad","ModuleScript",{Source="local x = = 1"})
add("Dup","ModuleScript",{Source="local x = = 1",hash="h_dup"})
local getscriptbytecode=function(n) return bc(n) end
''', '''
assert(report.stats.parseFailed==2 and report.stats.parseChecked==3 and report.stats.parseUnchecked==0)
assert(report.stats.failed==0 and report.stats.uniqueSources==2 and report.stats.duplicate==1)
for _,n in ipairs(report.nodes) do if n.name=="Bad" then assert(n.parseOk==false and n.sourceId and n.status=="readable" and n.parseError:find("potassium_parsecheck",1,true) and not n.parseError:find("\\n")) end end
''')
assert res['stats']['parseCheck'] == 'loadstring'
passed.append('parse_failure')

res, _ = run('parse_disabled_or_unavailable', '''
add("Bad","ModuleScript",{Source="local x = = 1"})
local loadstring=nil
''', '''
assert(report.stats.parseChecked==0 and report.stats.parseFailed==0 and report.stats.parseUnchecked==1 and report.stats.failed==0)
assert(report.stats.parseCheck=="unavailable")
''')
res, _ = run('parse_option_off', '''
env.__AHL_EXPORT_OPTIONS.ParseCheck=false
add("Bad","ModuleScript",{Source="local x = = 1"})
''', 'assert(report.stats.parseChecked==0 and report.stats.parseUnchecked==1 and report.stats.parseCheck=="disabled")')
passed += ['parse_unavailable', 'parse_option_off']

# (c) one script per group; sums must equal stats.failed with no `unclassified`.
groups = set()
res, _ = run('groups_auto_with_decompiler', '''
env.__AHL_EXPORT_OPTIONS.DegradeAfterFailures=100
local empty={}
add("ServerScr","Script",{Source="",RunContext=1})
add("EmptyMod","ModuleScript",{Source=""})
add("ErrMod","ModuleScript",{Source=""})
add("BadUtf8","ModuleScript",{Source=""})
add("Fine","ModuleScript",{Source="return 1"})
local getscriptbytecode=function(n) if n.Name=="ServerScr" or n.Name=="EmptyMod" then return "" end;return bc(n) end
decompile=function(n) if n.Name=="BadUtf8" then return string.char(255) end;error("native failure") end
''', '''
assert(report.stats.failed==4)
local g=report.stats.missingGroups
assert(g.server_script_no_client_bytecode==1 and g.empty_bytecode==1 and g.decompile_error==1 and g.invalid_utf8==1)
for _,n in ipairs(report.nodes) do if n.status=="failed" then assert(type(n.missingGroup)=="string") end end
for _,r in ipairs(report.scripts) do if r.status=="failed" then assert(type(r.missingGroup)=="string") end end
''')
groups |= set(res['stats']['missingGroups'])
res, _ = run('groups_no_decompiler', '''
decompile=nil
add("ServerScr","Script",{Source="",RunContext=0})
add("PlainMod","ModuleScript",{Source=""})
add("Local","LocalScript",{Source=""})
local getscriptbytecode=function(n) return bc(n) end
''', '''
assert(report.stats.failed==3 and report.stats.missingGroups.server_script_no_client_bytecode==1 and report.stats.missingGroups.empty_source_no_decompiler==2)
''')
groups |= set(res['stats']['missingGroups'])
res, _ = run('groups_bytecode_mode', '''
env.__AHL_EXPORT_OPTIONS.DecompileMode="bytecode"
add("HasBc","ModuleScript",{Source=""})
add("NoApi","ModuleScript",{Source=""})
local getscriptbytecode=function(n) if n.Name=="NoApi" then error("denied") end;return bc(n) end
''', '''
assert(report.stats.failed==2 and report.stats.missingGroups.bytecode_only_skipped==1 and report.stats.missingGroups.no_getscriptbytecode==1)
''')
groups |= set(res['stats']['missingGroups'])
assert groups == {'server_script_no_client_bytecode', 'empty_bytecode', 'empty_source_no_decompiler', 'no_getscriptbytecode',
                  'decompile_error', 'bytecode_only_skipped', 'invalid_utf8'}, groups
passed += ['groups_auto_with_decompiler', 'groups_no_decompiler', 'groups_bytecode_mode']

# (d) same hash twice: second is cached, remembers the original method; closure fallback is not "readable".
res, out = run('hash_cache_provenance', '''
add("A","ModuleScript",{hash="same"})
add("B","ModuleScript",{hash="same"})
add("C","ModuleScript",{Source="return 3",hash="other"})
add("D","ModuleScript",{Source="",hash="stub"})
local getscriptbytecode=function(n) if n.Name=="D" then return "" end;return bc(n) end
decompile=function(n) calls+=1;return "return 1" end
local getscriptclosure=function() return function() end end
local debug={getconstants=function() return {"alpha","beta"} end}
env.__AHL_EXPORT_OPTIONS.DumpBytecodeOnFailure=false
''', '''
assert(calls==1 and report.stats.cacheHits==1 and report.stats.decompiled==1 and report.stats.duplicate==1)
assert(report.stats.readable==1 and report.stats.closureFallback==1 and report.stats.failed==0)
for _,n in ipairs(report.nodes) do
 if n.name=="B" then assert(n.method=="cached" and n.originalMethod=="decompiled" and n.status=="duplicate") end
 if n.name=="D" then assert(n.method=="closure-fallback" and n.parseOk==nil) end
end
for _,r in ipairs(report.scripts) do if r.name=="B" then assert(r.method=="cached" and r.originalMethod=="decompiled") end end
''')
passed.append('hash_cache_provenance')

# (e) timing keys, final output lines.
res, out = run('timing_and_status_lines', '''
add("A","ModuleScript",{Source="return 1"})
add("B","ModuleScript",{Source="",hash="empty"})
local getscriptbytecode=function(n) if n.Name=="B" then return "" end;return bc(n) end
''', '''
assert(report.stats.timing.parseCheck>=0 and report.stats.timingCalls.parseCheck==1 and report.stats.timingCalls.hash==2)
''', expect_stdout=('Timing: loop', 'no source 1 (unavailable 1 · decompile failed 0 · invalid 0) · parse fail 0', 'groups empty_bytecode=1'))
passed.append('timing_and_status_lines')

print('PASS: %d instrumentation scenarios: %s' % (len(passed), ', '.join(passed)))
