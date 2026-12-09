"""Direct conversion with only the TUI executable present; Rojo verifies outputs."""
import argparse, collections, json, os, shutil, struct, subprocess, tempfile
from pathlib import Path
import xml.etree.ElementTree as ET
from binary_strings import packet as binary_string_packet
from binary_content import packet as binary_content_packet
from binary_parents import CASES as binary_parent_cases, packet as binary_parent_packet
p=argparse.ArgumentParser();p.add_argument('--bin-dir',type=Path,required=True);p.add_argument('--rojo',required=True);p.add_argument('--luau',required=True);p.add_argument('--report',type=Path,required=True)
a=p.parse_args();package=Path(__file__).resolve().parents[1];checks=[]
def run(cmd,success=True,env=None):
 r=subprocess.run([str(x) for x in cmd],capture_output=True,text=True,encoding='utf-8',timeout=45,env=env)
 assert (r.returncode==0)==success,(cmd,r.stdout,r.stderr)
 return r
def paths(doc):
 out=[]
 def walk(item,parent):
  name=item.find("./Properties/string[@name='Name']").text or ''
  identity=parent+((name,item.attrib['class']),);out.append(identity)
  for child in item.findall('Item'):walk(child,identity)
 for item in doc.getroot().findall('Item'):walk(item,())
 return out
with tempfile.TemporaryDirectory(prefix='ahl-import-') as directory:
 root=Path(directory);exe=root/'potassium-rojo-tui.exe';shutil.copy2(a.bin_dir/exe.name,exe)
 clean=os.environ.copy();clean['PATH']=str(Path(os.environ['SystemRoot'])/'System32')
 fixture=package/'tests/hierarchy.rbxlx';output=root/'xml-workspace'
 run([exe,'--convert',fixture,output],env=clean)
 checks.append('XML converts with only TUI exe; no Rojo/converter executable on PATH')
 rebuilt=root/'rebuilt.rbxlx';run([a.rojo,'build',output,'-o',rebuilt])
 wanted=paths(ET.parse(fixture));wanted=[p for p in wanted if p[-1][0]!='Scene only']
 actual=ET.parse(rebuilt);assert collections.Counter(paths(actual))==collections.Counter(wanted)
 assert sorted(n.text or '' for n in actual.findall(".//string[@name='Source']"))==sorted(n.text or '' for n in ET.parse(fixture).findall(".//ProtectedString[@name='Source']"))
 runner=next(i for i in actual.findall('.//Item') if i.find("./Properties/string[@name='Name']").text=='ClientRunner')
 assert runner.find("./Properties/token[@name='RunContext']").text=='2'
 assert runner.find("./Properties/bool[@name='Disabled']").text=='true'
 child=next(i for i in actual.findall('.//Item') if i.find("./Properties/string[@name='Name']").text=='Child')
 assert child.find("./Properties/bool[@name='Disabled']").text=='true'
 checks.append('Real Rojo roundtrip: exact ancestry/classes/names, duplicate names, source text, Disabled and nested Script.RunContext')
 template=(package/'tests/exporter_harness.luau').read_text(encoding='utf-8').split('local report=(function()')[0]
 template+='\nenv.__AHL_EXPORT_OPTIONS.OutputFormat="ahl"\nlocal report=(function()\n'+(package/'Potassium Decompiler.luau').read_text(encoding='utf-8')+'\nend)()\nprint("CAPTURE:"..encode(files))'
 harness=root/'export.luau';harness.write_text(template,encoding='utf-8')
 result=run([a.luau,harness]);files=json.loads(next(line[8:] for line in result.stdout.splitlines() if line.startswith('CAPTURE:')))
 bundle=root/'export.ahl';bundle.write_text(next(v for k,v in files.items() if k.endswith('.ahl')),encoding='utf-8');value=json.loads(bundle.read_text(encoding='utf-8'))
 ahl_output=root/'ahl-workspace';run([exe,'--convert',bundle,ahl_output],env=clean)
 rebuilt=root/'ahl.rbxlx';run([a.rojo,'build',ahl_output,'-o',rebuilt]);actual=ET.parse(rebuilt)
 by_id={n['id']:n for n in value['nodes']}
 def expected(n):return (expected(by_id[n['parentId']]) if n.get('parentId') else ()) + ((n['name'],n['className']),)
 assert collections.Counter(paths(actual))==collections.Counter(expected(n) for n in value['nodes'])
 assert [n.text or '' for n in actual.findall(".//string[@name='Source']")].count('return 7')==2
 assert len(actual.findall(".//string[@name='Source']"))==value['stats']['discovered']
 mapping=json.loads((ahl_output/'studio-import-manifest.json').read_text(encoding='utf-8'))['nodes']
 assert {n['id']:n.get('error') for n in mapping if n.get('status')=='failed'}=={n['id']:n.get('error') for n in value['nodes'] if n.get('status')=='failed'}
 checks.append('Actual Luau AHL -> standalone TUI -> real Rojo preserves nodes, duplicate sources, failed-source placeholders')
 for name,mutate in {
  'bad-version':lambda v:v.update(formatVersion=99),
  'cycle':lambda v:v['nodes'][0].update(parentId=v['nodes'][0]['id']),
  'duplicate-node':lambda v:v['nodes'].append(v['nodes'][0].copy()),
  'missing-source':lambda v:next(n for n in v['nodes'] if n.get('sourceId')).update(sourceId='missing'),
  'duplicate-source':lambda v:v['sources'].append(v['sources'][0].copy()),
  'external-source':lambda v:v['nodes'][0].update(sourceFile='../outside.luau'),
  'invalid-property':lambda v:v['nodes'][0].update(properties={'Source':'injected'}),
 }.items():
  altered=json.loads(bundle.read_text(encoding='utf-8'));mutate(altered);bad=root/(name+'.ahl');bad.write_text(json.dumps(altered),encoding='utf-8');target=root/(name+'-output')
  run([exe,'--convert',bad,target],success=False,env=clean);assert not target.exists();checks.append('Reject '+name+' before publishing output')
 header=b'<roblox!\x89\xff\r\n\x1a\n'+struct.pack('<HII8s',0,0,0,bytes(8))
 for name,compressed,decoded,body in [('short-compressed',1,4,bytes(1)),('truncated-raw',0,8,bytes(4)),('truncated-compressed',8,4,bytes(4)),('lz4-decoded-mismatch',5,8,b'\x40'+bytes(4)),('zstd-decoded-mismatch',13,8,bytes.fromhex('28 b5 2f fd 20 04 21 00 00 00 00 00 00'))]:
  packet=header+struct.pack('<4sIII',b'META',compressed,decoded,0)+body
  for extension in ('rbxl','rbxm','rbxlx','rbxmx'):
   bad=root/(name+'.'+extension);bad.write_bytes(packet);target=root/(name+'-'+extension+'-output')
   for command in ([exe,'--inspect',bad],[exe,'--convert',bad,target]):
    result=run(command,success=False,env=clean)
    assert result.returncode!=101 and 'panicked' not in result.stderr,result.stderr
   assert not target.exists() and not list(root.glob('.potassium-stage-*'))
  checks.append('Malformed binary '+name+' reports an error without panic or partial output across all four extensions')
 for case in ('source','metadata'):
  for extension in ('rbxl','rbxm','rbxlx','rbxmx'):
   bad=root/(case+'-string.'+extension);bad.write_bytes(binary_string_packet(case));target=root/(case+'-string-'+extension+'-out')
   for command in ([exe,'--inspect',bad],[exe,'--convert',bad,target]):
    result=run(command,success=False,env=clean)
    assert result.returncode!=101 and 'truncated' in result.stderr,result.stderr
   assert not target.exists() and not list(root.glob('.potassium-stage-*'))
  checks.append('Truncated internal '+case+' string rejects before publishing output across all four extensions')
 for case in ('missing-external-count','missing-uri','missing-object','truncated-external-array','max-uri-count','max-object-count','max-external-count'):
  for extension in ('rbxl','rbxm','rbxlx','rbxmx'):
   bad=root/(case+'.'+extension);bad.write_bytes(binary_content_packet(case));target=root/(case+'-'+extension+'-out')
   for command in ([exe,'--inspect',bad],[exe,'--convert',bad,target]):
    result=run(command,success=False,env=clean)
    assert result.returncode!=101 and 'panicked' not in result.stderr,result.stderr
   assert not target.exists() and not list(root.glob('.potassium-stage-*'))
  checks.append('Malformed Content '+case+' returns an error without panic, allocation claim or output across all four extensions')
 for case,packet in binary_parent_cases.items():
  for extension in ('rbxl','rbxm','rbxlx','rbxmx'):
   bad=root/(case+'-parent.'+extension);bad.write_bytes(packet);target=root/(case+'-parent-'+extension+'-out')
   for command in ([exe,'--inspect',bad],[exe,'--convert',bad,target]):
    result=run(command,success=False,env=clean)
    assert result.returncode!=101 and 'panicked' not in result.stderr,result.stderr
   assert not target.exists() and not list(root.glob('.potassium-stage-*'))
  checks.append('Malformed binary hierarchy '+case+' returns an error without panic or missing-data output across all four extensions')
 valid_parent=root/'parent-order.rbxl'
 valid_parent.write_bytes(binary_parent_packet(4,[([4,3,2,1],[2,1,1,-1])]))
 parent_output=root/'parent-order-workspace';run([exe,'--convert',valid_parent,parent_output],env=clean)
 parent_rebuilt=root/'parent-order.rbxlx';run([a.rojo,'build',parent_output,'-o',parent_rebuilt])
 parent_doc=ET.parse(parent_rebuilt)
 assert collections.Counter(paths(parent_doc))==collections.Counter([
  (('QA 0','ModuleScript'),),
  (('QA 0','ModuleScript'),('QA 1','ModuleScript')),
  (('QA 0','ModuleScript'),('QA 2','ModuleScript')),
  (('QA 0','ModuleScript'),('QA 1','ModuleScript'),('QA 3','ModuleScript')),
 ])
 assert collections.Counter(p.text for p in parent_doc.findall(".//string[@name='Source']"))==collections.Counter(f'-- Controlled parent QA {i}\n' for i in range(4))
 checks.append('Valid noncanonical PRNT order preserves nested sources and exact hierarchy through standalone TUI and real Rojo')
 occupied=root/'occupied';occupied.mkdir();(occupied/'keep.txt').write_text('untouched');run([exe,'--convert',bundle,occupied],success=False);assert (occupied/'keep.txt').read_text()=='untouched'
 checks.append('Occupied destination remains untouched')
 # A writer failure after decoding must preserve the pre-existing empty target.
 deep=json.loads(bundle.read_text(encoding='utf-8'));deep['nodes']=[{'id':str(i),'parentId':str(i-1) if i else None,'name':'Deep','className':'Folder'} for i in range(100)];deep['sources']=[]
 bad=root/'deep.ahl';bad.write_text(json.dumps(deep));target=root/'deep-output';target.mkdir();run([exe,'--convert',bad,target],success=False);assert list(target.iterdir())==[];assert not list(root.glob('.potassium-stage-*'))
 checks.append('Path-length failure cleans owned staging and leaves empty target intact')
a.report.write_text(json.dumps({'passed':checks,'count':len(checks),'validation':'Actual Rojo 7.7.0 used only to verify results'},indent=2),encoding='utf-8')
print(f'PASS: {len(checks)} direct-import/roundtrip/failure checks')
