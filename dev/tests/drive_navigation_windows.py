"""Drive and populated-output regression in a dedicated hidden console.

Only injects input into a console created by this test; imported Source is data.
"""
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
    root = Path(args.fixture)
    source = root / 'source'
    parent = root / 'destination'
    config = root / 'potassium-rojo-tui.json'
    original = dict(manifestPath=str(source/'manifest.json'), outputDir=str(parent),
                    sourceBrowserDir=str(source))
    report = dict(passed=False, source_executed=False, checks={}, screens={})
    app = None

    def observe(predicate, description, timeout=5):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            rows, active = native.read_screen()
            if predicate(rows, active):
                assert len(active) <= 1, 'duplicate active selections'
                return rows
            if app.poll() is not None:
                raise RuntimeError(f'app exited {app.returncode}')
            time.sleep(.005)
        raise RuntimeError(description)

    def key(code, char):
        native.send(native.press(code, ord(char)))

    def launch():
        nonlocal app
        config.write_text(json.dumps(original), encoding='utf-8')
        app = subprocess.Popen([str(Path(args.exe).resolve()), '--workspace', str(root)])
        observe(lambda rows, _: any('SOURCE' in row for row in rows), 'no initial frame')
        return observe(lambda rows, _: any('folder0000/' in row for row in rows), 'no source entries')

    try:
        out = native.k.GetStdHandle(-11)
        native.k.SetConsoleWindowInfo(out, True, c.byref(native.RECT(0, 0, 79, 24)))
        assert native.k.SetConsoleScreenBufferSize(out, native.COORD(160, 40))
        assert native.k.SetConsoleWindowInfo(out, True, c.byref(native.RECT(0, 0, 159, 39)))
        rows = launch()
        # Focus destination without choosing a target or entering its child.
        header = next(row for row in rows if 'DESTINATION' in row)
        dest_x = header.index('DESTINATION') + 2
        native.send([native.move(dest_x, 6)])
        key(0x44, 'd')
        rows = observe(lambda rows, _: any('DRIVES · OUTPUT' in row for row in rows),
                       'D did not open a drive picker for the active destination')
        report['screens']['picker'] = rows
        mask = native.k.GetLogicalDrives()
        expected = [chr(65+i) + ':' + chr(92) for i in range(26) if mask & (1 << i)]
        assert all(any(drive in row for row in rows) for drive in expected)
        report['checks']['matches_windows_drive_inventory'] = expected
        before = json.loads(config.read_text(encoding='utf-8'))
        first = expected[0]
        key(ord(first[0]), first[0].lower())
        native.send(native.press(0x0D))
        rows = observe(lambda rows, _: any('│' + first + ' ' in row for row in rows[:6]),
                       'selected drive did not navigate destination')
        assert any(str(source)[:22] in row for row in rows[:6]), 'source browser changed with destination'
        assert json.loads(config.read_text(encoding='utf-8')).get('outputDir') == before.get('outputDir')
        report['checks']['drive_changes_only_active_browser'] = True
        # Sidebar uses the same last active browser, including click from its heading.
        if len(expected) > 1:
            wanted = expected[-1]
            row_index = next(y for y,row in enumerate(rows) if wanted in row[:17])
            native.send(native.click(5, row_index))
            observe(lambda rows, _: any('│' + wanted + ' ' in row for row in rows[:6]), 'sidebar drive did not open')
            report['checks']['sidebar_drive_click'] = True
        # Resize in the owned console; shortcut still works when sidebar is hidden.
        import mouse_soak
        try:
            mouse_soak.resize(80, 24)
        except AssertionError as error:
            # The existing soak helper requires a >=110-column *wide* viewport.
            # This test deliberately needs the opposite; accept only its final
            # size assertion, then independently check the actual backing cells.
            assert isinstance(error.args[0], tuple) and error.args[0][0] == 'host viewport did not resize'
        small_rows, _ = native.read_screen()
        assert 24 <= len(small_rows[0]) < 104 and len(small_rows) >= 10
        report['checks']['actual_small_terminal'] = [len(small_rows[0]), len(small_rows)]
        key(0x44, 'd')
        observe(lambda rows, _: any('DRIVES' in row for row in rows), 'no picker after resize')
        native.send(native.press(0x1B))
        observe(lambda rows, _: not any('DRIVES · OUTPUT' in row for row in rows), 'Esc did not close picker')
        assert app.poll() is None
        report['checks']['small_terminal_picker_and_escape'] = True
        key(0x51, 'q')
        app.wait(timeout=8)
        if args.navigation_only:
            report['passed'] = True
            return
        # Start again with the original pre-migration config and populated output.
        rows = launch()
        observe(lambda rows, _: any('source-rojo/' in row for row in rows), 'destination listing did not load')
        for suffix in (2, 3):
            if suffix == 3:
                header = next(row for row in rows if 'DESTINATION' in row)
                native.send([native.move(header.index('DESTINATION')+2, 6)])
                key(0x53, 's')
            key(0x43, 'c')
            rows = observe(lambda rows, _: any('Confirm Potassium' in row for row in rows), 'no confirmation')
            assert any('source-rojo' in row for row in rows), 'confirmation omitted new output path'
            native.send(native.press(0x0D))
            result = parent / f'source-rojo-{suffix}'
            rows = observe(lambda rows, _: result.joinpath('default.project.json').is_file(), 'new child was not published', 12)
            assert result.joinpath('studio-import-manifest.json').is_file()
            assert parent.joinpath('keep.txt').read_bytes() == b'keep original'
            assert parent.joinpath('source-rojo/sentinel.txt').read_bytes() == b'previous output'
            assert not list(parent.glob('.potassium-stage-*'))
            # Observe idle before requesting the next export.
            rows = observe(lambda rows, _: not any('Esc cancels' in row or 'Writing script and remote' in row for row in rows), 'still running')
        report['checks']['legacy_populated_target_migrated'] = True
        report['checks']['S_selects_parent_and_repeat_adds_number'] = True
        report['checks']['existing_files_unchanged'] = True
        report['screens']['completed'] = rows
        key(0x51, 'q')
        app.wait(timeout=8)
        assert app.returncode == 0
        report['passed'] = True
    except Exception as error:
        report['error'] = str(error)
        try:
            report['screens']['failure'], report['active_rows'] = native.read_screen()
        except Exception:
            pass
        raise
    finally:
        if app is not None and app.poll() is None:
            app.kill()
            app.wait()
        report['binary_sha256'] = hashlib.sha256(Path(args.exe).read_bytes()).hexdigest()
        Path(args.report).write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding='utf-8')


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--exe', required=True)
    parser.add_argument('--report', required=True)
    parser.add_argument('--worker', action='store_true')
    parser.add_argument('--fixture')
    parser.add_argument('--navigation-only', action='store_true')
    args = parser.parse_args()
    if args.worker:
        return worker(args)
    assert not Path(args.report).exists()
    with tempfile.TemporaryDirectory(prefix='potassium-drive-qa-') as folder:
        root = Path(folder)
        (root/'source/folder0000').mkdir(parents=True)
        (root/'destination/source-rojo').mkdir(parents=True)
        (root/'destination/keep.txt').write_bytes(b'keep original')
        (root/'destination/source-rojo/sentinel.txt').write_bytes(b'previous output')
        (root/'source/code.luau').write_text('return 42\n', encoding='utf-8')
        (root/'source/manifest.json').write_text(json.dumps(dict(schemaVersion=2, placeId=123, hierarchyFormat='potassium-nodes-v2',
            nodes=[dict(id='root', name='ReplicatedStorage', className='ReplicatedStorage', parentId=None),
                   dict(id='script', name='Module', className='ModuleScript', parentId='root', sourceFile='code.luau')])), encoding='utf-8')
        startup = subprocess.STARTUPINFO()
        startup.dwFlags |= subprocess.STARTF_USESHOWWINDOW
        startup.wShowWindow = 0
        subprocess.run([sys.executable, __file__, *sys.argv[1:], '--worker', '--fixture', str(root)],
            creationflags=subprocess.CREATE_NEW_CONSOLE, startupinfo=startup, check=True, timeout=65)
    result = json.loads(Path(args.report).read_text(encoding='utf-8'))
    print(json.dumps({k:result[k] for k in ('passed','checks','binary_sha256')}))


if __name__ == '__main__':
    main()
