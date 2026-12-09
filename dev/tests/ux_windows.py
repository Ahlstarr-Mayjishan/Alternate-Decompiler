"""Reproducible input/render/export checks in dedicated, hidden Windows consoles."""
import argparse
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import tomllib

p=argparse.ArgumentParser()
p.add_argument('--bin-dir',type=Path,required=True)
p.add_argument('--report-dir',type=Path,required=True)
args=p.parse_args()
bins=args.bin_dir.resolve(); reports=args.report_dir.resolve(); reports.mkdir(parents=True,exist_ok=True)
version=tomllib.loads((Path(__file__).resolve().parents[1]/'Cargo.toml').read_text(encoding='utf-8'))['package']['version']
probe=Path(__file__).with_name('native_tui_probe.py')
def run_probe(exe,fixture,name,*extra):
    subprocess.run([sys.executable,str(probe),'--exe',str(exe),'--fixture',str(fixture),'--report',str(reports/name),*extra],check=True)

with tempfile.TemporaryDirectory(prefix='potassium-ux-') as directory:
    root=Path(directory)
    scroll=root/'scroll'; (scroll/'source').mkdir(parents=True); (scroll/'destination').mkdir()
    for i in range(300): (scroll/'source'/f'folder{i:04d}').mkdir()
    for i in range(3000): (scroll/'destination'/f'file{i:04d}').write_bytes(b'')
    (scroll/'potassium-rojo-tui.json').write_text(json.dumps({'outputDir':str(scroll/'destination'),'sourceBrowserDir':str(scroll/'source')}),encoding='utf-8')
    run_probe(bins/'potassium-rojo-tui.exe',scroll,'NATIVE-CONSOLE.json','--verify')

    export=root/'export'; (export/'source').mkdir(parents=True); (export/'destination').mkdir()
    for i in range(10): (export/'source'/f'folder{i:04d}').mkdir()
    nodes=[{'id':'root','name':'ReplicatedStorage','className':'ReplicatedStorage','parentId':None}]
    for i,cls in enumerate(['Script','LocalScript','ModuleScript','RemoteEvent','RemoteFunction','UnreliableRemoteEvent']):
        nodes.append({'id':f'n{i}','name':'Same name','className':cls,'parentId':'root','sourceFile':'code.luau' if i<3 else None})
    (export/'source/code.luau').write_text('return 42',encoding='utf-8')
    hierarchy_manifest=json.dumps({'schemaVersion':2,'hierarchyFormat':'potassium-nodes-v2','placeId':123,'nodes':nodes})
    (export/'source/manifest.json').write_text(hierarchy_manifest,encoding='utf-8')
    (export/'potassium-rojo-tui.json').write_text(json.dumps({'manifestPath':str(export/'source/manifest.json'),'outputDir':str(export/'destination'),'sourceBrowserDir':str(export/'source')}),encoding='utf-8')
    slow=root/'slow-bin'; slow.mkdir()
    shutil.copy2(bins/'potassium-rojo-tui.exe',slow)
    stub=root/'slow.rs'
    stub.write_text('''fn main() {
        if std::env::args().any(|a|a=="--version") { println!("potassium-rojo VERSION hierarchy-v2"); return; }
        std::thread::sleep(std::time::Duration::from_millis(900));
        eprintln!("Deliberate test converter failure"); std::process::exit(3);
    }'''.replace('VERSION',version),encoding='utf-8')
    subprocess.run(['rustc',str(stub),'-o',str(slow/'manifest_to_rojo.exe')],check=True)
    # v2 now runs in-process. The delayed/failing external CLI path is legacy v1.
    legacy_scripts=[{'name':cls,'className':cls,'robloxPath':'ReplicatedStorage.'+cls,'pathSegments':['ReplicatedStorage',cls],
                     'bytecodeHash':str(i),'sourceFile':'code.luau','status':'decompiled'} for i,cls in enumerate(['Script','LocalScript','ModuleScript'])]
    (export/'source/manifest.json').write_text(json.dumps({'schemaVersion':1,'placeId':123,'scripts':legacy_scripts}),encoding='utf-8')
    run_probe(slow/'potassium-rojo-tui.exe',export,'NATIVE-LOADING.json','--export-mode','failure','--expected-counts','Remote 0 · Script 1 · Local 1 · Module 1 · All scripts 3')
    (export/'source/manifest.json').write_text(hierarchy_manifest,encoding='utf-8')
    run_probe(bins/'potassium-rojo-tui.exe',export,'NATIVE-EXPORT.json','--export-mode','success')
    assert (export/'destination/default.project.json').is_file()
    assert (export/'destination/studio-import-manifest.json').is_file()
    ahl=root/'ahl'; (ahl/'source').mkdir(parents=True); (ahl/'destination').mkdir()
    for i in range(10): (ahl/'source'/f'folder{i:04d}').mkdir()
    bundle_nodes=[dict(node) for node in nodes]
    for node in bundle_nodes:
        if node.pop('sourceFile',None): node['sourceId']='code'
    bundle_nodes.extend({'id':f'folder{i}','name':f'Folder {i}','className':'Folder','parentId':'root'} for i in range(1000))
    (ahl/'source/export.ahl').write_text(json.dumps({'format':'potassium-ahl','formatVersion':1,'schemaVersion':2,'hierarchyFormat':'potassium-nodes-v2','nodes':bundle_nodes,'sources':[{'id':'code','source':'return 42'}]}),encoding='utf-8')
    (ahl/'potassium-rojo-tui.json').write_text(json.dumps({'manifestPath':str(ahl/'source/export.ahl'),'outputDir':str(ahl/'destination'),'sourceBrowserDir':str(ahl/'source')}),encoding='utf-8')
    shutil.copy2(ahl/'potassium-rojo-tui.json',ahl/'source/potassium-rojo-tui.json')
    standalone=root/'standalone';standalone.mkdir();shutil.copy2(bins/'potassium-rojo-tui.exe',standalone)
    run_probe(standalone/'potassium-rojo-tui.exe',ahl,'NATIVE-AHL.json','--export-mode','success','--input-file',str(ahl/'source/export.ahl'))
    assert (ahl/'destination/default.project.json').is_file()
    assert json.loads((reports/'NATIVE-AHL.json').read_text())['checks']['hover_responsive_while_exporting']
    for exe in ['potassium-rojo-tui.exe','manifest_to_rojo.exe']:
        version=subprocess.run([str(bins/exe),'--version'],capture_output=True,text=True,check=True).stdout
        assert tomllib.loads((Path(__file__).resolve().parents[1]/'Cargo.toml').read_text(encoding='utf-8'))['package']['version']+' hierarchy-v2' in version
    result=subprocess.run([str(bins/'potassium-rojo-tui.exe'),'--workspace',str(root/'missing')],stdin=subprocess.DEVNULL,capture_output=True,text=True)
    assert result.returncode==1 and 'was not found' in result.stderr
print('PASS: native scrolling, hover, class counts, mouse confirmation, animated loading, responsive export, failure handling, real conversion, versions, startup errors')
