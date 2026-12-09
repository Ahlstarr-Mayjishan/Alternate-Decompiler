"""Explorer-style one-file arguments with no output setting; no Source executes."""
import argparse
import ctypes as c
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import native_tui_probe as native


def worker(args):
    exe = Path(args.exe).resolve()
    fixture = Path(args.fixture)
    report = dict(passed=False, checks={}, cases=[], source_executed=False)
    app = None
    def wait(predicate, reason, timeout=8):
        deadline = time.monotonic()+timeout
        while time.monotonic()<deadline:
            rows,active = native.read_screen()
            if predicate(rows):
                assert len(active)<=1
                return rows
            assert app.poll() is None, 'application exited'
            time.sleep(.005)
        raise AssertionError(reason)
    def key(ch):native.send(native.press(ord(ch.upper()),ord(ch)))
    try:
        out=native.k.GetStdHandle(-11)
        native.k.SetConsoleWindowInfo(out,True,c.byref(native.RECT(0,0,79,24)))
        assert native.k.SetConsoleScreenBufferSize(out,native.COORD(160,40))
        assert native.k.SetConsoleWindowInfo(out,True,c.byref(native.RECT(0,0,159,39)))
        for filename, form, suffix in [('My Game.ahl','drop',1),('My Game.ahl','input',2),('My Game.rbxlx','drop',3)]:
            input_path=fixture/filename
            original=hashlib.sha256(input_path.read_bytes()).hexdigest()
            result=fixture/('My Game-rojo'+('' if suffix==1 else f'-{suffix}'))
            assert not result.exists()
            command=[str(exe),str(input_path)] if form=='drop' else [str(exe),'--input',str(input_path)]
            app=subprocess.Popen(command,cwd=exe.parent)
            wait(lambda rows:any('All scripts 1' in row for row in rows),'input preview not ready')
            assert not result.exists(), 'opening input must not create output before confirmation'
            assert not (fixture/'potassium-rojo-tui.json').exists()
            key('c')
            rows=wait(lambda rows:any('Confirm Potassium' in row for row in rows),'C should work without choosing a folder')
            assert any('Auto-creates' in row for row in rows)
            assert any('My Game-rojo' in row for row in rows)
            # Cancel once; no output folder or implicit preference is left behind.
            native.send(native.press(0x1B))
            wait(lambda rows:not any('Confirm Potassium' in row for row in rows),'confirmation did not close')
            assert not result.exists()
            key('c')
            wait(lambda rows:any('Confirm Potassium' in row for row in rows),'confirmation did not reopen')
            native.send(native.press(0x0D))
            rows=wait(lambda rows:result.joinpath('default.project.json').is_file() and any('links ready' in row for row in rows),'automatic output and background links not completed',30)
            assert result.joinpath('studio-import-manifest.json').is_file()
            assert result.joinpath('_ref/INDEX.md').is_file()
            assert list(result.rglob('*.luau')), 'no script file'
            assert not list(fixture.glob('.potassium-stage-*'))
            assert hashlib.sha256(input_path.read_bytes()).hexdigest()==original
            assert not (fixture/'potassium-rojo-tui.json').exists(), 'automatic choice must not become an explicit saved destination'
            key('i')
            rows=wait(lambda rows:str(result) in ''.join(row.split('│')[1].rstrip() for row in rows if row.count('│')>=2),
                      'details did not show the actual suffixed output')
            report['last_details_frame']=rows
            native.send(native.press(0x1B))
            key('q')
            app.wait(timeout=8)
            assert app.returncode==0
            report['cases'].append(dict(input=filename,argument_mode=form,output=result.name,cancel_does_not_create_output=True,input_unchanged=True))
        assert (fixture/'keep.txt').read_bytes()==b'keep original'
        report['checks']=dict(no_output_selection_needed=True,quoted_input_with_spaces=True,ahl_and_rbxlx=True,collision_adds_number=True,
            cancel_creates_nothing=True,implicit_destination_not_persisted=True,details_show_actual_output=True,unrelated_file_unchanged=True)
        report['passed']=True
    except Exception as error:
        report['error']=str(error)
        try:report['failure_frame'],report['active_rows']=native.read_screen()
        except Exception:pass
        raise
    finally:
        if app is not None and app.poll() is None:app.kill();app.wait()
        report['binary_sha256']=hashlib.sha256(exe.read_bytes()).hexdigest()
        Path(args.report).write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')


def main():
    p=argparse.ArgumentParser();p.add_argument('--exe',required=True);p.add_argument('--report',required=True)
    p.add_argument('--worker',action='store_true');p.add_argument('--fixture')
    args=p.parse_args()
    if args.worker:return worker(args)
    assert not Path(args.report).exists()
    with tempfile.TemporaryDirectory(prefix='potassium-auto-output-') as directory:
        root=Path(directory)
        (root/'keep.txt').write_bytes(b'keep original')
        (root/'My Game.ahl').write_text(json.dumps(dict(format='potassium-ahl',formatVersion=1,schemaVersion=2,
            hierarchyFormat='potassium-nodes-v2',nodes=[dict(id='script',name='Module',className='ModuleScript',sourceId='source')],
            sources=[dict(id='source',source='return 42\n')])),encoding='utf-8')
        (root/'My Game.rbxlx').write_text('<roblox version="4"><Item class="ModuleScript" referent="RBX0"><Properties><string name="Name">Module</string><ProtectedString name="Source">return 42\n</ProtectedString></Properties></Item></roblox>',encoding='utf-8')
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
        subprocess.run([sys.executable,__file__,*sys.argv[1:],'--worker','--fixture',str(root)],creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=startup,check=True,timeout=70)
    result=json.loads(Path(args.report).read_text(encoding='utf-8'))
    print(json.dumps({k:result[k] for k in ('passed','checks','binary_sha256')}))


if __name__=='__main__':main()
