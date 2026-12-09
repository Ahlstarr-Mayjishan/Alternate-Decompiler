"""Read-only regression on the supplied Potassium folder in our hidden console."""
import argparse
import ctypes as c
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import native_tui_probe as native


def worker(args):
    report = dict(passed=False, checks={}, source_executed=False, native_install_changed=False)
    app = None
    folder = Path(args.folder)
    tracked = [p for p in folder.iterdir() if p.is_file()]
    before = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked}
    def wait(predicate, label, timeout=6):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows, selected = native.read_screen()
            if predicate(rows):
                assert len(selected) <= 1, 'duplicate selection'
                return rows
            assert app.poll() is None, 'app exited'
            time.sleep(.005)
        raise AssertionError(label)
    def press(ch):
        native.send(native.press(ord(ch.upper()), ord(ch)))
    def buttons(rows):
        row = next(i for i,text in enumerate(rows) if 'SOURCE' in text and 'DESTINATION' in text)
        left = rows[row].find('[D]')
        right = rows[row].find('[D]', left+1)
        assert left >= 0 and right > left, 'both columns need a visible drive button'
        return [(left+1,row),(right+1,row)]
    def root_in_column(rows, column, letter):
        left, right = buttons(rows)
        split = rows[left[1]].index('DESTINATION')-2
        text = rows[left[1]+1]
        text = text[:split] if column == 0 else text[split:]
        return '│'+letter+':\\ ' in text
    def choose(column, letter, key=None):
        rows = wait(lambda rows: any('DESTINATION' in row for row in rows), 'no browsers')
        if key is None:
            native.send(native.click(*buttons(rows)[column]))
        else:
            press(key)
        title = 'DRIVES · SOURCE' if column == 0 else 'DRIVES · OUTPUT'
        wait(lambda rows: any(title in row for row in rows), 'wrong picker column')
        press(letter.lower())
        native.send(native.press(0x0D))
        return wait(lambda rows: root_in_column(rows,column,letter), 'wrong drive target')
    try:
        out = native.k.GetStdHandle(-11)
        native.k.SetConsoleWindowInfo(out,True,c.byref(native.RECT(0,0,79,24)))
        assert native.k.SetConsoleScreenBufferSize(out,native.COORD(160,40))
        assert native.k.SetConsoleWindowInfo(out,True,c.byref(native.RECT(0,0,159,39)))
        app = subprocess.Popen([str(Path(args.exe).resolve()),'--workspace',args.fixture])
        rows = wait(lambda rows: any('bin/' in row for row in rows), 'actual folder listing did not load')
        report['initial_frame'] = rows
        buttons(rows)
        for name in ('workspace ↗/','scripts ↗/','autoexec ↗/','Potassium.exe','msvcp140.dll'):
            assert any(name in row for row in rows), 'missing item: '+name
        report['checks']['actual_potassium_shortcuts_and_files_visible'] = True
        # Enter the existing directory link and return to its original location.
        origin_row = next(i for i,row in enumerate(rows) if 'workspace ↗/' in row)
        source_x = next(row.index('SOURCE')+3 for row in rows if 'SOURCE' in row)
        native.send([native.move(source_x,origin_row)])
        native.send(native.press(0x0D))
        wait(lambda rows: any('│C:\\Users\\' in row and 'Potassium' in row for row in rows[:6]), 'directory shortcut was not followed')
        native.send(native.press(0x08))
        rows = wait(lambda rows: any(str(folder) in row for row in rows[:6]), 'Back did not return to link origin')
        report['checks']['actual_workspace_link_opens_and_back_returns'] = True
        # An unrelated file is visible, but selecting it never starts a program.
        exe_row = next(i for i,row in enumerate(rows) if 'Potassium.exe' in row)
        native.send(native.click(source_x,exe_row))
        wait(lambda rows: any('browsing only' in row for row in rows), 'unsupported file not explained')
        report['checks']['unrelated_executable_not_opened_as_input'] = True
        rows = choose(1,'D')
        assert any(str(folder) in row for row in rows[:6])
        rows = choose(0,'C')
        assert root_in_column(rows,1,'D')
        rows = choose(1,'C',key='2')
        assert root_in_column(rows,0,'C')
        rows = choose(0,'D',key='1')
        assert root_in_column(rows,1,'C')
        report['checks']['source_and_destination_drives_independent'] = True
        report['checks']['both_header_buttons_and_1_2_keys_work'] = True
        import mouse_soak
        try:
            mouse_soak.resize(80,24)
        except AssertionError as error:
            assert isinstance(error.args[0],tuple) and error.args[0][0]=='host viewport did not resize'
        rows,_ = native.read_screen()
        assert 54 <= len(rows[0]) < 104
        choose(0,'C',key='1')
        rows = choose(1,'D',key='2')
        assert root_in_column(rows,0,'C')
        report['checks']['independent_drives_in_narrow_terminal'] = True
        report['checks']['small_terminal'] = [len(rows[0]),len(rows)]
        press('q')
        app.wait(timeout=8)
        assert app.returncode == 0
        after = {p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in tracked}
        assert before == after
        report['checks']['native_files_and_shortcuts_byte_identical'] = True
        report['passed'] = True
    except Exception as error:
        report['error'] = str(error)
        try: report['failure_frame'],report['selected'] = native.read_screen()
        except Exception: pass
        raise
    finally:
        if app is not None and app.poll() is None:
            app.kill(); app.wait()
        report['binary_sha256'] = hashlib.sha256(Path(args.exe).read_bytes()).hexdigest()
        Path(args.report).write_text(json.dumps(report,indent=2,ensure_ascii=False),encoding='utf-8')


def main():
    p=argparse.ArgumentParser()
    p.add_argument('--exe',required=True);p.add_argument('--report',required=True)
    p.add_argument('--folder',default='D:/Exploiter/Potassium')
    p.add_argument('--fixture');p.add_argument('--worker',action='store_true')
    args=p.parse_args()
    if args.worker:return worker(args)
    assert not Path(args.report).exists()
    with tempfile.TemporaryDirectory(prefix='potassium-link-console-') as directory:
        root=Path(directory);(root/'destination').mkdir()
        (root/'potassium-rojo-tui.json').write_text(json.dumps(dict(sourceBrowserDir=str(Path(args.folder).resolve()),outputDir=str(root/'destination'))),encoding='utf-8')
        startup=subprocess.STARTUPINFO();startup.dwFlags|=subprocess.STARTF_USESHOWWINDOW;startup.wShowWindow=0
        subprocess.run([sys.executable,__file__,*sys.argv[1:],'--worker','--fixture',str(root)],creationflags=subprocess.CREATE_NEW_CONSOLE,startupinfo=startup,check=True,timeout=70)
    report=json.loads(Path(args.report).read_text(encoding='utf-8'))
    print(json.dumps({k:report[k] for k in ('passed','checks','binary_sha256')}))


if __name__=='__main__':main()
