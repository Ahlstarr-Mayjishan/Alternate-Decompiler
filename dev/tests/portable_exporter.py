"""Run the real Luau exporter with varied API surfaces, then read its output."""
import argparse, json, subprocess, tempfile
from pathlib import Path
p=argparse.ArgumentParser();p.add_argument('--luau',required=True);p.add_argument('--bin-dir',type=Path,required=True);p.add_argument('--report',type=Path,required=True);p.add_argument('--exporter',type=Path)
a=p.parse_args();package=Path(__file__).resolve().parents[1]
template=(package/'tests/exporter_harness.luau').read_text(encoding='utf-8')
prefix=template.split('local report=(function()')[0]
exporter=(a.exporter or package/'Potassium Decompiler.luau').read_text(encoding='utf-8')
ui='''local controls={}
local Instance={new=function(class)
 local o={ClassName=class,Destroy=function() end}
 o.Activated={Connect=function(_,fn) o.click=fn end};table.insert(controls,o);return o
end}
local Color3={fromRGB=function(...) return {...} end}
local UDim2={new=function(...) return {...} end,fromScale=function(...) return {...} end,fromOffset=function(...) return {...} end}
local UDim={new=function(...) return {...} end}
local Vector2={new=function(...) return {...} end}
local Enum={Font={Gotham=1},TextXAlignment={Left=1}}
local gethui=function() return {} end
task.spawn=function(fn) fn() end
'''
binary_empty=r'''"<roblox!\137\255\r\n\26\n"..string.rep("\0",18).."END\0"..string.rep("\0",4).."\9\0\0\0"..string.rep("\0",4).."</roblox>"'''
cases={
 'roblox_system_filter':('''local pkg=node("CorePackages","CorePackages",game);node("SystemLibrary","ModuleScript",pkg,"return 'system'","sys")
local core=node("CoreGui","CoreGui",game);local roblox=node("RobloxGui","ScreenGui",core);node("SystemGuiModule","ModuleScript",roblox,"return 'gui'","sysgui")
local custom=node("CustomUI","ScreenGui",core);node("OwnGuiModule","ModuleScript",custom,"return 'own'","own")
local lookalike=node("CorePackages","Folder",service);node("OwnGameModule","ModuleScript",lookalike,"return 'game'","own-game")
function game:GetService(name) if name=="CorePackages" then return pkg elseif name=="CoreGui" then return core else return http end end''', '''assert(report.stats.excludedSystemScripts==2 and report.stats.discovered==#scripts-2)
local names={};for _,n in ipairs(report.nodes) do names[n.name]=true end;assert(not names.SystemLibrary and not names.SystemGuiModule and names.OwnGuiModule and names.OwnGameModule)'''),
 'nil_container_descendants':('''local orphan=node("Orphan","Folder",nil);local code=node("NilModule","ModuleScript",orphan,"return 100","nil-code");node("NilSignal","RemoteEvent",code)
getscripts=nil;local getnilinstances=function() return {orphan} end
function game:GetDescendants() local visible={};for _,v in ipairs(all) do if v~=orphan and not v:IsDescendantOf(orphan) then table.insert(visible,v) end end;return visible end''', '''assert(report.stats.discovered==#scripts);local module,remote;for _,n in ipairs(report.nodes) do if n.name=="NilModule" then module=n elseif n.name=="NilSignal" then remote=n end end;assert(module and remote and remote.parentId==module.id)'''),
 'ahl_native':('', 'assert(#report.scripts==#scripts and report.stats.failed==9 and report.stats.duplicate==1);assert(report.outputFormat=="ahl")'),
 'core_only_readable':('getscripts=nil;getscripthash=nil;getnilinstances=nil;decompile=nil;getgenv=nil;identifyexecutor=nil;for _,n in ipairs(scripts) do n.Source=n.source end','assert(report.stats.failed==9 and report.stats.readable>0 and not report.capabilities.rbxlx)'),
 'core_only_no_sources':('getscripts=nil;getscripthash=nil;decompile=nil','assert(report.stats.failed==#scripts and #report.sources==0 and report.outputFormat=="ahl")'),
 'invalid_source':('decompile=function() return string.char(255) end','assert(report.stats.failed==#scripts and #report.sources==0)'),
 'stripped_readable_source':('for _,n in ipairs(scripts) do n.Source="" end','assert(report.stats.failed==9 and report.stats.decompiled>0 and report.stats.readable==0);for _,s in ipairs(report.sources) do assert(#s.source>0) end'),
 'empty_source_without_decompiler':('decompile=nil;for _,n in ipairs(scripts) do n.Source="" end','assert(report.stats.failed==#scripts and #report.sources==0)'),
 'empty_bytecode_skips_native_decode':('for _,n in ipairs(scripts) do n.Source="" end;local getscriptbytecode=function() return "" end;decompile=function() error("Native decode must not be called for empty bytecode") end','assert(report.stats.failed==#scripts and #report.sources==0);for _,n in ipairs(report.nodes) do if n.status=="failed" then assert(n.error:find("Empty bytecode")) end end'),
 'bytecode_api_failure_falls_back':('for _,n in ipairs(scripts) do n.Source="" end;local getscriptbytecode=function() error("Unsupported optional API") end','assert(report.stats.failed==9 and report.stats.decompiled>0)'),
 'missing_core':('writefile=nil','assert(report.error:find("writefile") and not report.capabilities.ahl and next(files)==nil)'),
 'optional_apis_throw':('getscripts=function() error("stub") end;getscripthash=function() error("stub") end','assert(#report.scripts==#scripts and report.stats.failed==9)'),
 'rbxlx_unavailable':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx"','assert(report.outputFormat=="ahl" and report.fallbackReason:find("saveinstance"))'),
 'rbxlx_failure':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx";local saveinstance=function() error("native save failed") end','assert(report.outputFormat=="ahl" and report.fallbackReason:find("native save failed"))'),
 'rbxlx_wrong_output':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx";env.__AHL_EXPORT_OPTIONS.VerifySeconds=0;local saveinstance=function() return "not XML" end','assert(report.outputFormat=="ahl" and report.fallbackReason:find("did not produce complete XML"))'),
 'rbxlx_success':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx";local saveinstance=function(o) assert(o.Mode=="full" and o.Decompile);return \'<roblox version="4"></roblox>\' end','assert(report.outputFormat=="rbxlx" and report.outputFile:match("%.rbxlx$"))'),
 'potassium_native_xml_contract':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx";local identifyexecutor=function() return "Potassium","test" end;local saveinstance=function(root,o) assert(root==game and o.FileName==env.__AHL_EXPORT_OPTIONS.OutputRoot..".rbxlx" and o.Decompile and o.MaxThreads==3 and o.DecompileIgnore[1]=="CorePackages");return \'<roblox version="4"></roblox>\' end;local iscclosure=function(f) return f==saveinstance end','assert(report.outputFormat=="rbxlx" and not report.fallbackReason)'),
 'potassium_native_invalid_xml_fallback':('env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx";env.__AHL_EXPORT_OPTIONS.VerifySeconds=0;local identifyexecutor=function() return "Potassium","test" end;local saveinstance=function(root,o) assert(root==game and o.FileName==env.__AHL_EXPORT_OPTIONS.OutputRoot..".rbxlx");return "<roblox!binary" end;local iscclosure=function(f) return f==saveinstance end','assert(report.outputFormat=="ahl" and report.fallbackReason:find("complete XML"))'),
 'native_auto_xml_and_stage_cleanup':('env.__AHL_EXPORT_OPTIONS.OutputFormat="roblox";local delfile=function(p) files[p]=nil end;local saveinstance=function(root,o) assert(root==game and o.FileName:find("_saving_",1,true) and o.FileName:match("%.rbxl$"));writefile(o.FileName,\'<roblox version="4"></roblox>\') end;local iscclosure=function(f) return f==saveinstance end','assert(report.outputFormat=="rbxlx");for p in pairs(files) do assert(not p:find("_saving_",1,true)) end'),
 'native_auto_binary':('env.__AHL_EXPORT_OPTIONS.OutputFormat="roblox";local saveinstance=function(root,o) assert(root==game and o.FileName:match("%.rbxl$"));return '+binary_empty+' end;local iscclosure=function(f) return f==saveinstance end','assert(report.outputFormat=="rbxl" and report.outputFile:match("%.rbxl$"))'),
 'native_auto_incomplete_binary_fallback':(r'env.__AHL_EXPORT_OPTIONS.OutputFormat="roblox";env.__AHL_EXPORT_OPTIONS.VerifySeconds=0;local saveinstance=function() return "<roblox!\137\255\r\n\26\n" end;local iscclosure=function(f) return f==saveinstance end','assert(report.outputFormat=="ahl" and report.fallbackReason:find("complete Roblox place"))'),
 'adapter_auto_xml':('env.__AHL_EXPORT_OPTIONS.OutputFormat="roblox";local saveinstance=function(o) assert(o.FilePath and o.Binary==false);return \'<roblox version="4"></roblox>\' end','assert(report.outputFormat=="rbxlx")'),
 'basic_ui':(ui+'env.__AHL_EXPORT_OPTIONS={};','assert(report.ui);local ahl,xml;for _,b in ipairs(controls) do if b.Text and b.Text:find("Export .ahl",1,true) then ahl=b elseif b.Text and b.Text:find("Export Roblox place",1,true) then xml=b end end;assert(ahl.Active and not xml.Active and not xml.AutoButtonColor);xml.click();assert(next(files)==nil);ahl.click();assert(next(files)~=nil)'),
 'missing_core_ui':(ui+'writefile=nil;env.__AHL_EXPORT_OPTIONS={};','assert(report.ui and not report.capabilities.ahl);local requirement=false;for _,b in ipairs(controls) do if b.ClassName=="TextButton" and b.Text:find("Export",1,true) then assert(not b.Active) end;if b.Text and b.Text:find("Required: writefile",1,true) then requirement=true end end;assert(requirement and next(files)==nil)'),
 'gui_fallback':('env.__AHL_EXPORT_OPTIONS={}','assert(report.outputFormat=="ahl" and #report.scripts==#scripts)'),
}
checks=[]
status_cases={
 'ahl_native': 'assert(report.stats.decompileFailed==9 and report.stats.sourceUnavailable==0 and report.stats.invalidSource==0)',
 'core_only_no_sources': 'assert(report.stats.sourceUnavailable==#scripts and report.stats.decompileFailed==0)',
 'empty_source_without_decompiler': 'assert(report.stats.sourceUnavailable==#scripts and report.stats.decompileFailed==0)',
 'empty_bytecode_skips_native_decode': 'assert(report.stats.sourceUnavailable==#scripts and report.stats.decompileFailed==0)',
 'invalid_source': 'assert(report.stats.invalidSource==#scripts and report.stats.decompileFailed==0 and report.stats.sourceUnavailable==0)',
 'bytecode_api_failure_falls_back': 'assert(report.stats.decompileFailed==9 and report.stats.sourceUnavailable==0)',
 'basic_ui': 'local summary=false;for _,o in ipairs(controls) do if o.Text and o.Text:find("Scripts 16 · no source 9",1,true) and o.Text:find("decompile failed 9",1,true) then summary=true end end;assert(summary,"Completion summary did not separate missing sources from decompiler failures")',
}
cases['mixed_source_outcomes']=(
 '''for i,n in ipairs(scripts) do if i<=3 then n.Source="" end end
local getscriptbytecode=function(n) if n==scripts[1] then return "" end;return "bytecode" end
local decode=decompile;decompile=function(n) if n==scripts[2] then return string.char(255) end;return decode(n) end''',
 '''assert(report.stats.failed==9 and report.stats.sourceUnavailable==1 and report.stats.invalidSource==1 and report.stats.decompileFailed==7)
assert(report.stats.duplicate==1 and report.stats.decompiled>0)
local found={};for _,n in ipairs(report.nodes) do found[n.id]=n end
for _,n in ipairs(report.nodes) do if n.parentId then assert(found[n.parentId]) end end''')
cases['reported_counts_synthetic']=(
 '''while #scripts<1777 do node("Synthetic"..#scripts,"Script",father,"return 42","synthetic"..#scripts) end
for i,n in ipairs(scripts) do n.ClassName="Script";n.Source="";n.source=if i<=460 then nil else "return 42" end
local getscriptbytecode=function(n) return if n.source==nil then "" else "bytecode" end''',
 '''assert(report.stats.discovered==1777 and report.stats.failed==460 and report.stats.sourceUnavailable==460)
assert(report.stats.decompileFailed==0 and report.stats.invalidSource==0 and #report.scripts==1777)''')
cases['default_folder']=(
 'env.__AHL_EXPORT_OPTIONS.OutputRoot=nil',
 '''assert(report.outputFile=="potassium_export_123_testrun/export.ahl")
assert(report.outputDirectory=="potassium_export_123_testrun" and report.guideFile==report.outputDirectory.."/HOW-TO-CONVERT.md")
assert(files[report.missingSourceReport] and files[report.outputDirectory.."/missing-source/decompile-failed.json"])''')
cases['default_writefile_only']=(
 'env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;makefolder=nil',
 '''assert(report.outputFile=="potassium_export_123_testrun.ahl" and report.packagingNote and report.diagnosticWarning)
assert(files[report.outputFile] and files[report.guideFile]:find("using flat files",1,true))''')
cases['default_folder_throws']=(
 'env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;makefolder=function() error("folder blocked") end',
 'assert(report.outputFile=="potassium_export_123_testrun.ahl" and report.packagingNote:find("folder blocked",1,true) and report.diagnosticWarning and files[report.outputFile])')
cases['default_folder_false']=(
 'env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;makefolder=function() return false end',
 'assert(report.outputFile=="potassium_export_123_testrun.ahl" and report.packagingNote and report.diagnosticWarning)')
cases['diagnostic_write_failure']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;local originalWrite=writefile
writefile=function(path,value) if path:find("missing-source/",1,true) then error("report write blocked") end;originalWrite(path,value) end''',
 'assert(files[report.outputFile] and report.diagnosticWarning:find("report write blocked",1,true) and files[report.guideFile]:find("reports incomplete",1,true))')
cases['missing_source_classification']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil
for i,n in ipairs(scripts) do n.Source="";if i<=5 then n.ClassName="Script";n.RunContext=if i<=2 then i-1 elseif i==3 then 2 else nil end end
local getscriptbytecode=function() return "" end''',
 '''local base=report.outputDirectory.."/missing-source/"
assert(files[base.."suspected-server.json"] and files[base.."unavailable.json"])
assert(not files[base.."decompile-failed.json"] and not files[base.."invalid-source.json"])
assert(report.stats.sourceUnavailable==#scripts and report.stats.decompileFailed==0)''')
cases['default_native_xml_folder']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx"
local saveinstance=function(root,o) assert(o.FileName=="potassium_export_123_testrun/export.rbxlx");return '<roblox version="4"></roblox>' end
local iscclosure=function(f) return f==saveinstance end''',
 'assert(report.outputFormat=="rbxlx" and report.outputDirectory and files[report.guideFile])')
cases['default_native_auto_folder']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.OutputFormat="roblox"
local saveinstance=function(root,o) assert(o.FileName:find("potassium_export_123_testrun/export_saving_",1,true));return '<roblox version="4"></roblox>' end
local iscclosure=function(f) return f==saveinstance end''',
 'assert(report.outputFormat=="rbxlx" and report.outputFile=="potassium_export_123_testrun/export.rbxlx" and files[report.guideFile])')
cases['default_native_failure_folder']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.OutputFormat="rbxlx"
local saveinstance=function() error("native save blocked") end''',
 'assert(report.outputFormat=="ahl" and report.outputFile=="potassium_export_123_testrun/export.ahl" and report.fallbackReason:find("native save blocked",1,true) and files[report.missingSourceReport])')
cases['guide_write_failure']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;local originalWrite=writefile
writefile=function(path,value) if path:find("HOW-TO-CONVERT.md",1,true) then error("guide write blocked") end;originalWrite(path,value) end''',
 'assert(files[report.outputFile] and files[report.missingSourceReport] and report.guideFile==nil and report.guideWarning:find("guide write blocked",1,true))')
cases['auto_degrade_to_bytecode']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.DegradeAfterFailures=3
local calls=0
local getscriptbytecode=function(n) return string.char(6,3,0,1)..tostring(n.Name) end
decompile=function() calls+=1; return "-- Failed to decompile" end''',
 '''assert(calls==3,"Expected auto-degrade after 3 consecutive failures, got "..tostring(calls))
assert(report.stats.degradedToBytecode==true and report.stats.bytecodeDumped>0 and report.stats.bytecodeAttached==#scripts)
local attached=0;for _,n in ipairs(report.nodes) do if n.bytecodeFile then attached+=1;assert(files[report.outputDirectory.."/"..n.bytecodeFile]) end end
assert(attached==#scripts)''')
cases['auto_degrade_after_partial_success']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.DegradeAfterFailures=3
local calls=0
local getscriptbytecode=function(n) return string.char(6,3,0,1)..tostring(n.Name) end
decompile=function() calls+=1; if calls==1 then return "return 1" end; return "-- Failed to decompile" end''',
 '''assert(calls==4,"Expected degrade after 1 success + 3 consecutive failures, got "..tostring(calls))
assert(report.stats.degradedToBytecode==true and report.stats.decompiled==1 and report.stats.bytecodeDumped>0)''')
cases['bytecode_only_mode']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.DecompileMode="bytecode"
local getscriptbytecode=function(n) return string.char(6,3,0,1)..tostring(n.Name) end
decompile=function() error("decompile must not run in bytecode-only mode") end''',
 '''assert(report.stats.decompileMode=="bytecode" and report.stats.bytecodeDumped>0 and report.stats.bytecodeAttached==#scripts)
assert(files[report.guideFile]:find("Offline Tovek bytecode cache",1,true))''')
cases['potassium_multiline_failure_banner']=(
 '''env.__AHL_EXPORT_OPTIONS.OutputRoot=nil;env.__AHL_EXPORT_OPTIONS.DegradeAfterFailures=999
local calls,bcId,hId=0,0,0
for _,n in ipairs(scripts) do n.Source="" end
local getscripthash=function() hId+=1; return "h"..tostring(hId) end
local getscriptbytecode=function() bcId+=1; return string.char(6,3,0,1)..tostring(bcId) end
decompile=function()
 calls+=1
 if calls==1 then return "-- Decompiled with Potassium's decompiler.\\n\\n-- Deserialization failed: \\"Parsing Failure: Error { code: Tag }\\"" end
 if calls==2 then return "-- Decompiled with Potassium's decompiler.\\n\\n-- Decompilation failed: called `Option::unwrap()` on a `None` value" end
 return "-- Decompiled with Potassium's decompiler.\\n\\nlocal msg = \\"Deserialization failed #"..tostring(calls).."\\"\\nreturn msg\\n"
end''',
 '''assert(report.stats.decompileFailed==2 and report.stats.failed==2,"Expected 2 multiline banner failures, got "..tostring(report.stats.decompileFailed))
assert(report.stats.decompiled==#scripts-2,"Expected real code mentioning Deserialization failed to stay decompiled, got "..tostring(report.stats.decompiled))''')
with tempfile.TemporaryDirectory(prefix='ahl-api-') as directory:
 root=Path(directory)
 for name,(setup,assertions) in cases.items():
  head=prefix+'\nenv.__AHL_EXPORT_OPTIONS.OutputFormat="ahl"\n'+setup+'\n'
  capture='''local captured={};for name,value in pairs(files) do if value:sub(1,8)=="<roblox!" or name:match("%.bin$") then local hex=value:gsub(".",function(c) return string.format("%02x",string.byte(c)) end);captured[name]={binaryHex=hex} else captured[name]=value end end;print("CAPTURE:"..encode(captured))'''
  invariants='''if report.stats then
assert(report.stats.failed==report.stats.sourceUnavailable+report.stats.decompileFailed+report.stats.invalidSource)
local unavailable,failed,invalid=0,0,0
for _,n in ipairs(report.nodes) do if n.status=="failed" then
 assert(n.sourceId==nil and n.sourceFile==nil and type(n.error)=="string")
 if n.sourceStatus=="unavailable" then unavailable+=1 elseif n.sourceStatus=="decompile_failed" then failed+=1 elseif n.sourceStatus=="invalid_source" then invalid+=1 else error("Unknown missing-source status") end
end end
assert(unavailable==report.stats.sourceUnavailable and failed==report.stats.decompileFailed and invalid==report.stats.invalidSource)
end'''
  script=head+'local report=(function()\n'+exporter+'\nend)()\n'+assertions+'\n'+status_cases.get(name,'')+'\n'+invariants+'\n'+capture+'\n'
  path=root/'test.luau';path.write_text(script,encoding='utf-8')
  r=subprocess.run([a.luau,str(path)],capture_output=True,text=True,encoding='utf-8',timeout=30)
  assert r.returncode==0,(name,r.stdout,r.stderr)
  if name=='reported_counts_synthetic':
   assert 'scripts 1777 · no source 460 (unavailable 460 · decompile failed 0 · invalid 0)' in r.stdout
  files=json.loads(next(line[8:] for line in r.stdout.splitlines() if line.startswith('CAPTURE:')))
  if name=='missing_source_classification':
   suspected=json.loads(next(v for k,v in files.items() if k.endswith('/suspected-server.json')))
   other=json.loads(next(v for k,v in files.items() if k.endswith('/unavailable.json')))
   assert len(suspected)==2 and len(other)==14
   assert {n['runContext'] for n in suspected}=={'Legacy','Server'}
   bundle=json.loads(files['potassium_export_123_testrun/export.ahl'])
   nodes={n['id']:n for n in bundle['nodes']}
   for n in suspected+other:
    assert n['robloxPath'].startswith('ReplicatedStorage.')
    assert n['parentId']==nodes[n['nodeId']]['parentId'] and n['error']==nodes[n['nodeId']]['error']
    assert n['sourceStatus']=='unavailable' and 'Empty bytecode' in n['error']
  for filename,content in files.items():
   target=root/Path(filename).name
   if isinstance(content,dict):target.write_bytes(bytes.fromhex(content['binaryHex']))
   else:target.write_text(content,encoding='utf-8')
   if target.suffix=='.bin':
    continue
   if target.suffix=='.json':
    assert isinstance(json.loads(content),list)
    continue
   if target.suffix=='.md':
    if 'Scripts without exported source:' in content:
     assert 'decompile failed:' in content and 'stats.failed' in content
    continue
   check=subprocess.run([str(a.bin_dir/'potassium-rojo-tui.exe'),'--inspect',str(target)],capture_output=True,text=True,encoding='utf-8')
   assert check.returncode==0,(name,check.stdout,check.stderr)
   if target.suffix=='.ahl':
    bundle=json.loads(content);assert bundle['format']=='potassium-ahl' and bundle['formatVersion']==1
    assert len(bundle['sources'])==len({s['source'] for s in bundle['sources']})
    if name in ('mixed_source_outcomes','empty_bytecode_skips_native_decode','default_folder','missing_source_classification','default_writefile_only'):
     output=root/(name+'-converted')
     conversion=subprocess.run([str(a.bin_dir/'manifest_to_rojo.exe'),str(target),str(output)],capture_output=True,text=True,encoding='utf-8')
     assert conversion.returncode==0,(name,conversion.stdout,conversion.stderr)
     mapped=json.loads((output/'studio-import-manifest.json').read_text(encoding='utf-8'))
     by_id={node['id']:node for node in mapped['nodes']}
     assert set(by_id)=={node['id'] for node in bundle['nodes']}
     for node in bundle['nodes']:
      imported=by_id[node['id']]
      assert imported['parentId']==node.get('parentId')
      if node.get('status')=='failed':
       assert imported['status']=='failed' and imported['error']==node['error']
      if node.get('sourceId'):
       source=next(s['source'] for s in bundle['sources'] if s['id']==node['sourceId'])
       assert (output/imported['rojoFile']).read_text(encoding='utf-8')==source
  checks.append(name)
a.report.write_text(json.dumps({'passed':checks,'count':len(checks),'environment':'Luau mock APIs; real compiled TUI readers'},indent=2),encoding='utf-8')
print(f'PASS: {len(checks)} exporter API/UI/fallback scenarios')

