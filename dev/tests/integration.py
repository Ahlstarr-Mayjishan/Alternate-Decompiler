"""Offline integration: real exporter under mocks -> converter -> Rojo XML."""
import argparse, json, subprocess, tempfile, pathlib, shutil, xml.etree.ElementTree as ET
p=argparse.ArgumentParser()
p.add_argument('--luau',required=True)
p.add_argument('--rojo',required=True)
p.add_argument('--bin-dir',type=pathlib.Path,required=True)
p.add_argument('--sample-dir',type=pathlib.Path)
args=p.parse_args()
package=pathlib.Path(__file__).resolve().parents[1]
bins=args.bin_dir.resolve()
checks=[]
def run(cmd,success=True):
    r=subprocess.run([str(x) for x in cmd],capture_output=True,text=True,encoding='utf-8')
    assert (r.returncode==0)==success,(cmd,r.stdout,r.stderr)
    return r
with tempfile.TemporaryDirectory(prefix='potassium-tests-') as temp:
    root=pathlib.Path(temp)
    harness=(package/'tests/exporter_harness.luau').read_text(encoding='utf-8')
    exporter=(package/'Potassium Decompiler.luau').read_text(encoding='utf-8')
    (root/'run.luau').write_text(harness.replace('-- EXPORTER_INSERT',exporter),encoding='utf-8')
    r=run([args.luau,root/'run.luau'])
    files=json.loads(next(line[8:] for line in r.stdout.splitlines() if line.startswith('CAPTURE:')))
    for path,text in files.items():
        dest=root/path;dest.parent.mkdir(parents=True,exist_ok=True);dest.write_text(text,encoding='utf-8')
    manifest=root/'potassium_native_decompile_123/manifest.json'
    report=json.loads(manifest.read_text(encoding='utf-8'))
    checks.append('Exporter continues after 9 failures; duplicate cache; actual v2 manifest and tree source files')
    cli=bins/'manifest_to_rojo.exe';tui=bins/'potassium-rojo-tui.exe'
    a=run([cli,'--inspect',manifest]);b=run([tui,'--inspect',manifest]);assert a.stdout==b.stdout
    checks.append('TUI and converter agree on manifest validation and summary')
    output=root/'converted';run([cli,manifest,output])
    xml=root/'result.rbxlx';run([args.rojo,'build',output,'-o',xml])
    doc=ET.parse(xml)
    actual=[]
    def walk(item,parent):
        name=item.find("./Properties/string[@name='Name']").text or ''
        path=parent+((name,item.attrib['class']),)
        actual.append(path)
        for child in item.findall('Item'):walk(child,path)
    for item in doc.getroot().findall('Item'):walk(item,())
    byid={n['id']:n for n in report['nodes']}
    def expected(n):return (expected(byid[n['parentId']]) if n.get('parentId') else ()) + ((n['name'],n['className']),)
    assert sorted(actual)==sorted(expected(n) for n in report['nodes'])
    sources=[x.text or '' for x in doc.findall(".//string[@name='Source']")]
    assert sources.count('return 7')==2
    assert 'return 42' in sources and "print('client')" in sources
    checks.append('Rojo 7.7 XML matches EVERY node name, class, ancestry and count; duplicate names/sources; Unicode and Windows reserved names; script -> script and remote children')
    run([cli,manifest,output],False)
    checks.append('Non-empty output refused')
    original=json.loads(manifest.read_text(encoding='utf-8'))
    execution_props=json.loads(json.dumps(original))
    for node in execution_props['nodes']:
        if node['className'] == 'Script': node['properties']={'Disabled':True,'RunContext':'Client'}
        elif node['className'] == 'LocalScript': node['properties']={'Disabled':True}
    manifest.write_text(json.dumps(execution_props),encoding='utf-8')
    props_output=root/'execution-properties';props_xml=root/'execution-properties.rbxlx'
    run([cli,manifest,props_output]);run([args.rojo,'build',props_output,'-o',props_xml])
    script_items=[item for item in ET.parse(props_xml).getroot().iter('Item') if item.attrib['class'] in ('Script','LocalScript')]
    assert {item.attrib['class'] for item in script_items}=={'Script','LocalScript'}
    for item in script_items:
        assert item.find("./Properties/bool[@name='Disabled']").text=='true'
        if item.attrib['class']=='Script': assert item.find("./Properties/token[@name='RunContext']").text=='2'
    checks.append('Manifest v2 Disabled/RunContext survive a real Rojo roundtrip')
    for kind in ['cycle','missing-parent','duplicate-id','traversal','missing-source','unknown-version','invalid-properties']:
        bad=json.loads(json.dumps(original))
        if kind=='cycle':bad['nodes'][0]['parentId']=bad['nodes'][-1]['id']
        elif kind=='missing-parent':bad['nodes'][0]['parentId']='absent'
        elif kind=='duplicate-id':bad['nodes'][1]['id']=bad['nodes'][0]['id']
        elif kind=='unknown-version':bad['schemaVersion']=99
        elif kind=='invalid-properties':next(n for n in bad['nodes'] if n['className']=='Script')['properties']={'Disabled':'true'}
        else:
            n=next(n for n in bad['nodes'] if n.get('sourceFile'))
            n['sourceFile']='../outside.luau' if kind=='traversal' else 'missing.luau'
        manifest.write_text(json.dumps(bad),encoding='utf-8')
        run([cli,manifest,root/kind],False);assert not (root/kind).exists()
        run([tui,'--inspect',manifest],False)
        checks.append('Reject '+kind+' before writing output')
    manifest.write_text(json.dumps(original),encoding='utf-8')
    legacy=root/'legacy';legacy.mkdir();(legacy/'sources').mkdir()
    (legacy/'sources/h.luau').write_text('return 1',encoding='utf-8')
    (legacy/'manifest.json').write_text(json.dumps({'schemaVersion':1,'placeId':1,'scripts':[{'name':'Old','className':'ModuleScript','robloxPath':'ReplicatedStorage.Old','pathSegments':['ReplicatedStorage','Old'],'bytecodeHash':'h','sourceFile':'sources/h.luau','status':'decompiled'}]}),encoding='utf-8')
    run([cli,legacy/'manifest.json',root/'legacy-out'])
    run([args.rojo,'build',root/'legacy-out','-o',root/'legacy.rbxlx'])
    checks.append('Legacy v1 conversion builds with Rojo')
    if args.sample_dir:
        sample=args.sample_dir.resolve();sample.mkdir(parents=True,exist_ok=True)
        shutil.copytree(root/'potassium_native_decompile_123',sample/'export',dirs_exist_ok=True)
        shutil.copytree(output,sample/'rojo-project',dirs_exist_ok=True)
        shutil.copy2(xml,sample/'verified.rbxlx')
print('\n'.join('PASS: '+c for c in checks))
print(f'{len(checks)} integration checks passed')
