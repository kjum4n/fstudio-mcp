"""Windows-only FStudio build and offline simulator for trusted projects."""
import atexit
import fstudio_bench as bench
import hashlib
import re
import secrets
import threading
import os
from pathlib import Path
import subprocess
import tempfile
import time


def files(root):
    if not root.is_dir() or root.resolve() != root:
        raise ValueError('Expected an existing unlinked project directory')
    for f in sorted(root.rglob('*')):
        if f.is_symlink() or getattr(f, 'is_junction', lambda: False)() or f.resolve() != f:
            raise ValueError('Linked files are not supported')
        if f.is_file():
            yield f


def digest(root):
    h = hashlib.sha256()
    for f in files(root):
        h.update(f.relative_to(root).as_posix().encode('utf-8') + b'\0')
        part = hashlib.sha256()
        with f.open('rb') as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b''):
                part.update(block)
        h.update(part.digest())
    return h.hexdigest()


def native(m, name):
    if os.name != 'nt' or not m.NATIVE_ROOT:
        raise ValueError('Requires interactive Windows and --native-root')
    exe = m.NATIVE_ROOT / 'Bin' / name
    if not exe.is_file():
        raise ValueError('Missing installed ' + name)
    return exe


def prepare(m, source):
    folder = Path(tempfile.mkdtemp(prefix='build-', dir=m.WORK_ROOT))
    copy = m.snapshot(source, folder / 'project', clean=True)
    if (copy / 'Bin').exists():
        raise ValueError('Build folder must be clean')
    return next(copy.glob('*.fsprj'))


def editor(m, project):
    exe = native(m, 'FStudio.exe')
    return subprocess.Popen([str(exe), str(project)], cwd=exe.parent,
                            stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                            stderr=subprocess.DEVNULL)

def windows(pid):
    import ctypes as c
    from ctypes import wintypes as wt
    user = c.windll.user32
    result = []

    @c.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def visit(hwnd, arg):
        owner = wt.DWORD()
        user.GetWindowThreadProcessId(wt.HWND(hwnd), c.byref(owner))
        if owner.value == pid and user.IsWindowVisible(wt.HWND(hwnd)):
            buf = c.create_unicode_buffer(2048)
            user.GetWindowTextW(wt.HWND(hwnd), buf, len(buf))
            result.append((hwnd, buf.value, bool(user.IsWindowEnabled(wt.HWND(hwnd)))))
        return True

    user.EnumWindows(visit, 0)
    return result


def compile_command(pid, project):
    import ctypes as c
    from ctypes import wintypes as wt
    matches = [h for h, title, enabled in windows(pid) if enabled and
               title.casefold().endswith(' - ' + str(project).casefold())]
    if len(matches) != 1:
        raise ValueError('Expected the unique enabled FStudio window for the build copy')
    hwnd = wt.HWND(matches[0])
    user = c.windll.user32
    user.ShowWindow(hwnd, 9)
    user.SetForegroundWindow(hwnd)
    time.sleep(0.4)
    if not any(h == matches[0] and on and title.casefold().endswith(' - ' + str(project).casefold())
               for h, title, on in windows(pid)):
        raise ValueError('Window changed before compile')
    for msg, flags in [(0x100, 0x00400001), (0x101, 0xc0400001)]:
        if not user.PostMessageW(hwnd, msg, 0x75, wt.LPARAM(flags)):
            raise OSError('F6 dispatch failed')

def finish(proc):
    """Only terminate a child created here. Never accept a client-supplied PID."""
    if proc.poll() is None:
        import ctypes as c
        for hwnd, _, _ in windows(proc.pid):
            if proc.poll() is None:
                c.windll.user32.PostMessageW(c.c_void_p(hwnd), 0x10, 0, 0)
        try:
            proc.wait(4)
        except subprocess.TimeoutExpired:
            proc.terminate()
            proc.wait(5)
    return proc.returncode


def simulator(m, root, size, seconds, test=False):
    from xml.sax.saxutils import escape
    exe = native(m, 'FSGUI.exe')
    b = root / 'Bin'
    store = Path(tempfile.mkdtemp(prefix='sim-', dir=root.parent))
    macro_dir = bench.compile_stub(m, root, store) if test else b/'Macro'
    opts = dict(UserPrjDat=b/'fshmi.bin', PicResDir=b/'Images', TtfResDir=b/'Fonts',
                MacroDir=macro_dir, PlcDrvDir=b/'Device', AudResDir=b/'Audio',
                SysFontDir=Path(os.environ['SystemRoot'])/'Fonts',
                Debug='N', UICulture='en-US', RunMode='SimPlc', SimRamSize='128',
                SimExitTime=str(seconds))
    for key in ('HmiDir','SdDir','UsbDir','Usb1Dir','Usb2Dir','MemFs','RcpDir','RcpInitDir'):
        opts[key] = store / key
        opts[key].mkdir()

    def value(v):
        if isinstance(v, Path):
            return m.shortpath(v) + ('\\' if v.is_dir() else '')
        return v

    xml = ''.join(f'<{k}>{escape(value(v))}</{k}>' for k, v in opts.items())
    width, height = size
    xml += (f'<SysFrmBuf><XPixs>{width}</XPixs><YPixs>{height}</YPixs>'
            '<ColorBits>16</ColorBits></SysFrmBuf>')
    return subprocess.Popen([str(exe), xml], cwd=exe.parent, stdin=subprocess.DEVNULL,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL), store


def check_idle(exe):
    tasklist = Path(os.environ['SystemRoot']) / 'System32/tasklist.exe'
    r = subprocess.run([str(tasklist), '/FI', 'IMAGENAME eq ' + exe.name, '/FO', 'CSV', '/NH'],
                       capture_output=True, timeout=8, check=True, creationflags=subprocess.CREATE_NO_WINDOW)
    if exe.name.lower().encode() in r.stdout.lower():
        raise ValueError(exe.name + ' is already running. Existing windows will not be touched.')


def monitor(project, proc, timeout):
    deadline = time.monotonic() + timeout
    binary = project.parent / 'Bin/fshmi.bin'
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ValueError('FStudio exited before opening the build copy')
        if any(on and title.casefold().endswith(' - ' + str(project).casefold())
               for _, title, on in windows(proc.pid)):
            time.sleep(3)
            if binary.exists():
                raise ValueError('Unexpected pre-existing binary')
            compile_command(proc.pid, project)
            break
        time.sleep(.25)
    else:
        raise TimeoutError('FStudio did not open the exact work copy before timeout')
    last = None
    stable = 0
    while time.monotonic() < deadline:
        if proc.poll() is not None:
            raise ValueError('FStudio exited during compilation')
        if binary.exists() and binary.stat().st_size:
            state = [(f.name, f.stat().st_size, f.stat().st_mtime_ns) for f in files(binary.parent)]
            ready = any(on and title.casefold().endswith(' - ' + str(project).casefold())
                        for _, title, on in windows(proc.pid))
            stable = stable + 1 if ready and state == last else 0
            if stable >= 6:
                return
            last = state
        time.sleep(.5)
    raise TimeoutError('No stable new Bin/fshmi.bin. Check FStudio compilation output for the copy: ' + str(project))


def inspect_bin(m, root):
    b = root / 'Bin'
    binary = b / 'fshmi.bin'
    if not binary.is_file() or binary.stat().st_size < 64:
        raise ValueError('Missing or empty fshmi.bin')
    count = 0
    for row in m.macros(root, True):
        if not row['source'].strip():
            continue
        uid = row['id'].replace('-', '')
        if not re.fullmatch('[0-9a-fA-F]{32}', uid):
            raise ValueError('Unrecognized macro ID')
        for ext, signature in [('dll', b'MZ'), ('so', b'\x7fELF')]:
            f = b / 'Macro' / ('macro_' + uid + '.' + ext)
            if not f.is_file() or not f.read_bytes().startswith(signature):
                raise ValueError('Missing or invalid macro output: ' + f.name)
        count += 1
    return dict(binary=str(binary), bytes=binary.stat().st_size, binary_sha256=m.SHA(binary),
                bin_sha256=digest(b), files=sum(1 for _ in files(b)), macro_pairs=count)


def resolution(m, project):
    sizes = {(int(s['width']), int(s['height'])) for s in m.screens(project)
             if s['kind'].lower() == 'basic'}
    if len(sizes) != 1 or not all(1 <= n <= 8192 for n in next(iter(sizes))):
        raise ValueError('Cannot infer one Basic screen resolution')
    return next(iter(sizes))


def confirmed(store, binary, macro_dir=None):
    log = store / 'MemFs/FglLog.txt'
    memory = store / 'MemFs/lw.dat'
    if not log.exists() or not memory.exists() or not memory.stat().st_size:
        return False
    with log.open('rb') as f:
        lines = f.read(16384).splitlines()
    if macro_dir and not any(line.rstrip(bytes([92])) == b'*GUI(1)*MacroDir:' + macro_dir.encode('ascii')
                             for line in lines):
        return False
    return (b'*GUI(1)*UserPrjDat:' + binary.encode('ascii') in lines and
            b'*GUI(1)*RunMode:SimPlc' in lines)


class Session:
    def __init__(self):
        self.builds = {}
        self.profiles = {}
        self.bench = None
        self.proc = None
        self.timer = None
        self.lock = threading.RLock()
        self.info = {}

    def build(self, m, args):
        if args.get('test_profile', '') not in ('', bench.PROFILE):
            raise ValueError('Unknown offline test profile')
        if not args.get('trusted_project'):
            raise ValueError('Only build trusted projects containing reviewed native macros')
        source = m.project(args['project_path'])
        if (source/'MCP_TEST_ONLY.txt').exists():
            raise ValueError('Test copy cannot be used as the source. Select the original project.')
        if m.WORK_ROOT.is_relative_to(source):
            raise ValueError('Work root must be outside the project')
        if self.proc and self.proc.poll() is None:
            raise ValueError('Stop this session simulator before building')
        check_idle(native(m, 'FStudio.exe'))
        before = digest(source)
        project = prepare(m, source)
        if digest(source) != before:
            raise ValueError('Source changed while preparing the build')
        if args.get('test_profile'):
            (project.parent/'MCP_TEST_ONLY.txt').write_text(
                'Test copy for offline FSGUI only. Never deploy to a panel. LW1999 reserved.', encoding='utf8')
        pages = bench.instrument(m, project.parent) if args.get('test_profile') else None
        prepared = m.fingerprint(project.parent)
        proc = editor(m, project)
        try:
            monitor(project, proc, args.get('timeout_seconds', 75))
        finally:
            finish(proc)
        if digest(source) != before or prepared != m.fingerprint(project.parent):
            raise ValueError('Source or work-copy XML changed during build. Review ' + str(project))
        result = inspect_bin(m, project.parent)
        key = secrets.token_hex(12)
        self.builds[key] = (source, before, project, digest(project.parent))
        if pages:
            self.profiles[key] = pages
        return dict(test_only=bool(pages), instrumented_screens=len(pages or {}), build_id=key, project_path=str(project), source_sha256=before,
                    source_preserved=True, method='FStudio F6 in new copy without Bin',
                    verification='Fresh stable output and macro pairs. Compiler messages not parsed.', **result)

    def verify(self, m, key):
        if key not in self.builds:
            raise ValueError('Unknown build. Rebuild in this MCP session.')
        source, before, project, stamp = self.builds[key]
        m.allowed(project, True)
        if digest(source) != before or digest(project.parent) != stamp:
            raise ValueError('Source or build changed. Rebuild before simulation.')
        return project, inspect_bin(m, project.parent)

    def start(self, m, args):
        if not args.get('run_trusted_macros'):
            raise ValueError('Simulation runs native code. Only run trusted macros.')
        if self.proc and self.proc.poll() is None:
            raise ValueError('MCP simulator already running')
        if self.bench:
            self.bench.close()
        check_idle(native(m, 'FSGUI.exe'))
        key = args['build_id']
        project, result = self.verify(m, key)
        size = resolution(m, project.parent)
        seconds = args.get('seconds', 180)
        short_binary = m.shortpath(result['binary'])
        if not short_binary.isascii():
            raise ValueError('FSGUI requires ASCII paths or enabled Windows short names')
        pages = self.profiles.get(key)
        proc, store = simulator(m, project.parent, size, seconds, bool(pages))
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                if proc.poll() is not None:
                    raise ValueError('FSGUI exited before offline initialization')
                if windows(proc.pid) and confirmed(store, short_binary, m.shortpath(store/'Macro') if pages else None):
                    time.sleep(1)
                    if proc.poll() is None and windows(proc.pid):
                        break
                time.sleep(.25)
            else:
                raise TimeoutError('Could not verify FSGUI window, binary and SimPlc mode')
        except BaseException:
            finish(proc)
            raise
        with self.lock:
            self.proc = proc
            self.bench = bench.Bench(proc, store, pages, size, windows)
            self.info = dict(test_only=bool(pages), virtual_plc_profile=bench.PROFILE if pages else None, build_id=key, pid=proc.pid, data_dir=str(store), resolution=size,
                             mode='SimPlc', auto_stop_seconds=seconds, binary_verified=True, **result)
            self.timer = threading.Timer(seconds, self.stop, args=(proc,))
            self.timer.daemon = True
            self.timer.start()
            return self.status()

    def status(self):
        with self.lock:
            active = self.proc is not None and self.proc.poll() is None
            return dict(self.info, running=active, window_visible=active and bool(windows(self.proc.pid)))

    def stop(self, expected=None):
        with self.lock:
            if self.proc and (expected is None or self.proc is expected):
                if self.timer:
                    self.timer.cancel()
                if self.bench:
                    self.bench.close()
                finish(self.proc)
            return self.status()


session = Session()
atexit.register(session.stop)
