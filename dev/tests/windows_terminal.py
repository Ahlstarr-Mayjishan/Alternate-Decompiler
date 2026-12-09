"""Run the native input/export probe inside a real, isolated Windows Terminal tab.

Reads the ConPTY console backing buffer; this is not a screenshot/GPU assertion.
"""
import argparse, ctypes, json, os, subprocess, sys, tempfile, time, uuid
from pathlib import Path
import native_tui_probe as native

def terminal_window(title):
    """Locate only the isolated QA window, never another user's terminal."""
    from ctypes import wintypes as w
    user=ctypes.WinDLL('user32',use_last_error=True)
    callback_type=ctypes.WINFUNCTYPE(w.BOOL,w.HWND,w.LPARAM)
    user.EnumWindows.argtypes=[callback_type,w.LPARAM]
    user.GetWindowTextW.argtypes=[w.HWND,w.LPWSTR,ctypes.c_int]
    user.GetWindowRect.argtypes=[w.HWND,ctypes.POINTER(w.RECT)]
    user.SetWindowPos.argtypes=[w.HWND,w.HWND,ctypes.c_int,ctypes.c_int,ctypes.c_int,ctypes.c_int,w.UINT]
    found=[]
    @callback_type
    def visit(handle,unused):
        text=ctypes.create_unicode_buffer(512);user.GetWindowTextW(handle,text,len(text))
        if title in text.value:found.append(handle)
        return True
    user.EnumWindows(visit,0)
    assert len(found)==1, f'Expected exactly one isolated QA window, found {len(found)}'
    rectangle=w.RECT();assert user.GetWindowRect(found[0],ctypes.byref(rectangle))
    return user,found[0],rectangle

def worker(args):
    report={'host':'Windows Terminal / ConPTY','wt_session_present':bool(os.getenv('WT_SESSION')),'checks':{},
            'initial_config':json.loads((Path(args.fixture)/'potassium-rojo-tui.json').read_text(encoding='utf-8'))}
    app=None
    try:
        assert report['wt_session_present'], 'Worker was not launched by Windows Terminal'
        app=subprocess.Popen([args.exe,'--workspace',args.fixture])
        deadline=time.monotonic()+12
        while time.monotonic()<deadline:
            rows,active=native.read_screen()
            if any('SOURCE' in r for r in rows):break
            if app.poll() is not None:raise RuntimeError(f'TUI exited {app.returncode}')
            time.sleep(.02)
        else:raise RuntimeError('Initial frame timeout')
        report['initial_grid']=[len(rows[0]),len(rows)]
        assert report['initial_grid'][0]>=110 and report['initial_grid'][1]>=30, report['initial_grid']
        report['initial_frame']=rows[:4]
        deadline=time.monotonic()+3
        while time.monotonic()<deadline:
            rows,active=native.read_screen()
            if any('folder0000/' in row for row in rows):break
            if app.poll() is not None:raise RuntimeError(f'TUI exited {app.returncode}')
            time.sleep(.002)
        else:raise RuntimeError('QA source browser is not showing the configured populated folder')
        report['checks']['configured_browser_populated']=True
        expected='Remote 139 · Script 2 · Local 57 · Module 110 · All scripts 169' if args.real_input else 'Remote 3 · Script 1 · Local 1 · Module 1 · All scripts 3'
        args.expected_counts=expected;args.verify_preview_hover=bool(args.real_input)
        args.export_mode='success'
        native.test_export(args,report)
        maximum=0
        for batch in range(12):
            records=[]
            for i in range(120):
                x=24 if (i//30)%2==0 else 80
                records.extend([native.move(x,7+i%2),native.wheel(x,8,120 if (i//12)%2 else -120)])
            native.send(records)
            deadline=time.monotonic()+.08
            while time.monotonic()<deadline:
                rows,active=native.read_screen();maximum=max(maximum,len(active));time.sleep(.002)
        native.await_drain()
        native.send([native.move(24,9)]);time.sleep(.1)
        rows,active=native.read_screen()
        assert maximum<=1 and len(active)==1,(maximum,active)
        report['checks']['maximum_active_rows_during_2880_input_events']=maximum
        report['checks']['hover_after_burst']=active[0][1]==9
        user,window,original=terminal_window(args.window_title)
        sizes=[]
        try:
            for pixels in [(1000,700),(1150,760),(1050,680)]:
                assert user.SetWindowPos(window,None,0,0,*pixels,0x16),ctypes.get_last_error()
                deadline=time.monotonic()+3
                while time.monotonic()<deadline:
                    rows,active=native.read_screen()
                    grid=(len(rows[0]),len(rows))
                    if grid not in sizes and grid!=tuple(report['initial_grid']) and any('SOURCE' in row for row in rows):break
                    time.sleep(.04)
                assert grid!=tuple(report['initial_grid']) and grid not in sizes, f'Frontend resize did not change grid: {grid}'
                sizes.append(grid)
                source_x=next(row.index('SOURCE') for row in rows if 'SOURCE' in row)+3
                native.send([native.move(source_x,8)]);time.sleep(.08)
                rows,active=native.read_screen();assert len(active)==1 and active[0][1]==8,active
                assert any('EXPORT OVERVIEW' in row for row in rows),'Overview hidden after resize'
                assert all('POTASSIUM' not in row for row in rows[3:]),'Stale header in body after resize'
            report['checks']['real_frontend_resize_grids']=sizes
        finally:
            user.SetWindowPos(window,None,0,0,original.right-original.left,original.bottom-original.top,0x16)
            time.sleep(.1)
        report['checks']['project_exists']=(Path(args.fixture)/'destination/default.project.json').is_file()
        report['final_frame']=rows[:4]
        native.send(native.press(0x51,ord('q')));app.wait(timeout=10)
        assert app.returncode==0
        report['checks']['clean_exit']=True;report['passed']=True
    except Exception as error:
        report['passed']=False;report['error']=str(error)
        raise
    finally:
        if app is not None and app.poll() is None:app.kill();app.wait()
        Path(args.report).write_text(json.dumps(report,indent=2,ensure_ascii=True),encoding='utf-8')

def main():
    p=argparse.ArgumentParser();p.add_argument('--exe',required=True);p.add_argument('--terminal',required=False);p.add_argument('--report',required=True);p.add_argument('--real-input');p.add_argument('--worker',action='store_true');p.add_argument('--fixture');p.add_argument('--window-title')
    args=p.parse_args()
    if args.worker:return worker(args)
    terminal=Path(args.terminal) if args.terminal else Path(os.environ['LOCALAPPDATA'])/'Microsoft/WindowsApps/wt.exe'
    args.report=str(Path(args.report).resolve());args.exe=str(Path(args.exe).resolve())
    if Path(args.report).exists():raise RuntimeError('Choose a new report path; existing evidence is preserved')
    with tempfile.TemporaryDirectory(prefix='potassium-wt-') as folder:
        fixture=Path(folder);(fixture/'source').mkdir();(fixture/'destination').mkdir()
        for i in range(500):(fixture/'source'/f'folder{i:04d}').mkdir()
        if args.real_input:input_path=Path(args.real_input).resolve()
        else:
            input_path=fixture/'source/export.ahl'
            classes=['Script','LocalScript','ModuleScript','RemoteEvent','RemoteFunction','UnreliableRemoteEvent']
            nodes=[{'id':'root','name':'ReplicatedStorage','className':'ReplicatedStorage'}]+[{'id':str(i),'parentId':'root','name':c,'className':c,**({'sourceId':'code'} if i<3 else {})} for i,c in enumerate(classes)]
            nodes += [{'id':'folder'+str(i),'parentId':'root','name':'Folder'+str(i),'className':'Folder'} for i in range(1000)]
            input_path.write_text(json.dumps({'format':'potassium-ahl','formatVersion':1,'schemaVersion':2,'hierarchyFormat':'potassium-nodes-v2','nodes':nodes,'sources':[{'id':'code','source':'return 42'}]}),encoding='utf-8')
        (fixture/'potassium-rojo-tui.json').write_text(json.dumps({'manifestPath':str(input_path),'outputDir':str(fixture/'destination'),'sourceBrowserDir':str(fixture/'source')}),encoding='utf-8')
        title='Potassium QA '+uuid.uuid4().hex[:12]
        command=[str(terminal),'-w','PotassiumQA-'+uuid.uuid4().hex[:8],'--size','160,40','new-tab','--title',title,'--',sys.executable,str(Path(__file__).resolve()),'--worker','--exe',args.exe,'--fixture',str(fixture),'--report',args.report,'--window-title',title]
        if args.real_input:command+=['--real-input',args.real_input]
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
        try:subprocess.Popen(command,startupinfo=startup)
        except PermissionError:
            # Store-distributed Terminal is activated through its alias, not by
            # directly starting the package's protected executable.
            alias=str(Path(os.environ['LOCALAPPDATA'])/'Microsoft/WindowsApps/wt.exe')
            quote=lambda s:"'"+str(s).replace("'","''")+"'"
            script='Start-Process -WindowStyle Hidden -FilePath '+quote(alias)+' -ArgumentList '+quote(subprocess.list2cmdline(command[1:]))
            subprocess.run(['powershell.exe','-NoProfile','-NonInteractive','-Command',script],check=True,capture_output=True)
        deadline=time.monotonic()+55
        while not Path(args.report).exists() and time.monotonic()<deadline:time.sleep(.15)
        if not Path(args.report).exists():raise RuntimeError('Windows Terminal worker did not produce a report')
        report=json.loads(Path(args.report).read_text(encoding='utf-8'));assert report.get('passed'),report.get('error')
        print(json.dumps({k:v for k,v in report.items() if k not in ('initial_frame','final_frame','overview_screen','final_screen')}))

if __name__=='__main__':main()
