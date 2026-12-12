"""Offline test bench. No sockets, device clients or arbitrary process selection."""
import copy
import ctypes
import mmap
import os
from pathlib import Path
import re
import subprocess
import threading
import time
import uuid

PROFILE = 'shuku_pr103'
MARKER = 1999
# Only a standalone Windows simulator DLL uses this code. No network transport.
STUB = r"""
#include <stdio.h>
static int bench_transfer(void *data, unsigned addr, unsigned words, int write_mode){
 FILE *fp;
 unsigned char online;
 int ok;
 if(!words || words>65536 || addr>65536-words) return 0;
 fp=fopen("IMAGE_PATH","r+b");
 if(!fp) return 0;
 if(fread(&online,1,1,fp)!=1 || !online || fseek(fp,2+2*addr,SEEK_SET)){
   fclose(fp);return 0;
 }
 ok=(write_mode?fwrite(data,2,words,fp):fread(data,2,words,fp))==words;
 return fclose(fp)==0 && ok;
}
"""


def adapt(code, path):
    if not path.isascii() or any(c in path for c in '"\r\n'):
        raise ValueError('An ASCII short path is required for the virtual PLC')
    for op, fn, mode in [('RD', 'GetMem', 0), ('WR', 'SetMem', 1)]:
        prefix = f'#define PR_{op}(words,addr,n) '
        original = prefix + fn + '(words,@PR@,(addr),(n)*2)'
        if code.count(original) != 1:
            raise ValueError('Unsupported PR_RD/PR_WR definition')
        code = code.replace(original, prefix + f'bench_transfer((words),(addr),(n),{mode})')
    if '@PR@' in code:
        raise ValueError('Unmapped PR alias')
    return STUB.replace('IMAGE_PATH', path.replace(chr(92), '/')) + code


def instrument(m, p):
    macros = m.macros(p, True)
    if len(macros) != 1 or macros[0]['name'] != 'SHUKU_Exchange':
        raise ValueError('Expected a single SHUKU_Exchange macro')
    code = macros[0]['source']
    adapt(code, 'test')
    if '26007' not in code or re.search(r'@LW@,\s*1999\b', code):
        raise ValueError('Expected SHUKU 26007 profile with free LW1999')
    pages = {}
    for s in m.screens(p):
        if s['kind'] != 'Basic':
            continue
        f = p / s['file']
        root = m.xml(f)
        number = int(m.text(root, 'Id'))
        if not 1 <= number <= 65535 or number in pages or any(
                m.text(e, 'MainAddress') == '1999' and m.text(e, 'RegisterId') == '65791'
                for e in root.iter()):
            raise ValueError('Duplicate screen ID or occupied LW1999')
        actions = root.find(m.Q('Actions'))
        templates = [a for a in ([] if actions is None else actions)
                     if m.text(a,'ActionType') == 'WindowInit' and m.text(a,'ExecuteType') == 'WordSetting'
                     and m.text(a,'Description').startswith('LW1518 = ')]
        if len(templates) != 1:
            raise ValueError('Missing SHUKU window initialization template')
        marker = copy.deepcopy(templates[0])
        addr = marker.find(m.Q('WordAddress'))
        if m.text(addr, 'MainAddress') != '1518' or m.text(addr, 'RegisterId') != '65791':
            raise ValueError('Unexpected window action')
        for node in marker.iter(m.Q('Id')):
            node.text = str(uuid.uuid4())
        for field in ('MainAddress','Abbreviation','DeviceAndAbbreviation'):
            node = addr.find(m.Q(field))
            node.text = node.text.replace('1518',str(MARKER))
        marker.find(m.Q('Description')).text = f'LW{MARKER} = {number}'
        marker.find(m.Q('WordAddressConstant')).text = str(number)
        marker.find(m.Q('Index')).text = str(max(int(m.text(a,'Index','0')) for a in actions)+1)
        actions.append(marker)
        m.atomic_xml(f, root)
        buttons = {}
        for control in root.find(m.Q('Graphicses')):
            targets = list(control.iter(m.Q('Window')))
            pos = control.find('.//' + m.Q('Position'))
            if len(targets) == 1 and pos is not None:
                x,y,w,h = [float(m.text(pos,k)) for k in ('X','Y','Width','Height')]
                buttons.setdefault(targets[0].text, []).append((int(x+w/2),int(y+h/2)))
        pages[number] = dict(name=s['name'], uid=s['id'], buttons=buttons)
    if not pages:
        raise ValueError('No testable screens')
    return pages


def compile_stub(m, p, store):
    image = store / 'plc.dat'
    with image.open('xb') as f:
        f.truncate(2+65536*2)
    row, = m.macros(p, True)
    code = adapt(row['source'], m.shortpath(image))
    uid = row['id'].replace('-','')
    if not re.fullmatch('[a-fA-F0-9]{32}',uid):
        raise ValueError('Invalid macro ID')
    for item in m.xml(p / row['file']).iter(m.Q('MacroAddressInfo')):
        index = m.text(item,'AddressIndex')
        if not index.isdecimal():
            raise ValueError('Unexpected macro index')
        code = code.replace('@'+m.text(item,'Name')+'@', f'"{uid}", "{index}"')
    folder = store / 'Macro'
    folder.mkdir()
    dll = folder / ('macro_'+uid+'.dll')
    src = store / 'bench.c'
    src.write_text(code, encoding='utf8')
    gcc = m.NATIVE_ROOT/'Macro/Compiler/MinGW/bin/gcc.exe'
    run = subprocess.run([str(gcc),'-w','-shared','-std=gnu99','-I'+str(m.NATIVE_ROOT/'Macro/Config'),
                          str(src),'-o',str(dll),'-lm'],cwd=store,timeout=25,capture_output=True,
                         env=dict(os.environ,PATH=str(gcc.parent)+';'+os.environ['PATH']))
    if run.returncode or not dll.is_file():
        raise ValueError('Simulator DLL compilation failed: '+run.stderr.decode('utf8','replace')[-700:])
    return folder


def transfer(path, address, words, value=None, base=0):
    size = 2*words
    if words not in (1,2) or address < 0 or address+words > 65536:
        raise ValueError('Invalid word range')
    if value is not None and not 0 <= value < 1 << (size*8):
        raise ValueError('Value does not fit requested width')
    pos = base+2*address
    if path.is_symlink() or path.resolve() != path or not path.is_file():
        raise ValueError('Missing or linked simulator image')
    with path.open('r+b' if value is not None else 'rb') as f:
        if pos+size > os.fstat(f.fileno()).st_size:
            raise ValueError('Outside simulator image')
        access = mmap.ACCESS_WRITE if value is not None else mmap.ACCESS_READ
        with mmap.mmap(f.fileno(),0,access=access) as mem:
            if value is not None:
                mem[pos:pos+size] = value.to_bytes(size,'little')
            return int.from_bytes(mem[pos:pos+size],'little')


class Bench:
    def __init__(self, proc, store, pages, size, windows):
        self.proc, self.store, self.pages = proc, store, pages
        self.size, self.windows = size, windows
        self.image = store/'plc.dat'
        self.lw = store/'MemFs/lw.dat'
        self.mode = 'offline'
        self.done = threading.Event()
        self.worker = None
        self.error = None
        self.custom = set()
        self.lock = threading.RLock()

    def close(self):
        self.done.set()
        if self.worker:
            self.worker.join(2)

    def active(self, profile=True):
        if self.proc.poll() is not None or self.done.is_set():
            raise ValueError('Simulator stopped')
        if profile and not self.pages:
            raise ValueError('Requires a new build with test_profile=shuku_pr103')
        if self.error:
            raise RuntimeError(self.error)

    def register(self, space, address, words=1, value=None):
        self.active(space != 'LW')
        if space not in ('LW','PLC'):
            raise ValueError('Use LW or PLC')
        if value is not None and self.pages:
            if space == 'LW' and address <= MARKER < address+words:
                raise ValueError('Screen marker is read-only')
            if space == 'PLC' and address < 16392 and address+words > 16390:
                raise ValueError('Heartbeat is managed by the virtual PLC')
        with self.lock:
            result = transfer(self.lw if space=='LW' else self.image, address, words, value,
                              0 if space=='LW' else 2)
            if value is not None and space=='PLC':
                self.custom.update(range(address,address+words))
            return result

    def tick(self):
        try:
            while not self.done.wait(.2) and self.proc.poll() is None:
                with self.lock:
                    if self.mode == 'online':
                        old = transfer(self.image,16390,2,base=2)
                        transfer(self.image,16390,2,(old+1)&0xffffffff,2)
        except Exception as e:
            self.error = str(e)

    def plc(self, action):
        self.active()
        with self.lock:
            if action not in ('online','freeze','offline','status'):
                raise ValueError('Unknown PLC mode')
            if action != 'status':
                if self.worker is None:
                    for addr,val in [(16386,33),(16668,0x3f800000),(17443,26007),
                                     (16850,0x534b1810),(16416,7)]:
                        if not self.custom.intersection((addr,addr+1)):
                            transfer(self.image,addr,2,val,2)
                    self.worker = threading.Thread(target=self.tick,daemon=True)
                    self.worker.start()
                transfer(self.image,0,1,int(action!='offline'))
                self.mode = action
            return dict(mode=self.mode, plc_heartbeat=self.register('PLC',16390,2),
                        panel_heartbeat=self.register('PLC',16514,2),
                        panel_session=self.register('PLC',16512,2),
                        link=self.register('LW',901),quality=self.register('LW',3720),
                        stage=self.register('LW',3986), screen_id=self.register('LW',MARKER))

    def touch(self, x, y):
        self.active()
        from ctypes import wintypes as wt
        user = ctypes.windll.user32
        handles = [h for h,_,on in self.windows(self.proc.pid) if on]
        if len(handles)!=1 or not (0<=x<self.size[0] and 0<=y<self.size[1]):
            raise ValueError('Expected one FSGUI window and valid button center')
        hwnd = wt.HWND(handles[0])
        rc = wt.RECT()
        if not user.GetClientRect(hwnd,ctypes.byref(rc)) or min(rc.right,rc.bottom)<=0:
            raise ValueError('Cannot measure simulator client')
        px,py = x*rc.right//self.size[0], y*rc.bottom//self.size[1]
        for msg,btn in [(0x200,0),(0x201,1),(0x202,0)]:
            owner = wt.DWORD()
            user.GetWindowThreadProcessId(hwnd,ctypes.byref(owner))
            if owner.value != self.proc.pid or self.proc.poll() is not None:
                raise ValueError('Simulator window changed')
            if not user.PostMessageW(hwnd,msg,btn,px|(py<<16)):
                raise OSError('FSGUI touch failed')
            time.sleep(.09)

    def route(self, names):
        self.active()
        if not 2 <= len(names) <= 20 or any(not n.strip() for n in names):
            raise ValueError('Expected 2 to 20 screen names')
        plan = []
        for name in names:
            ids = [i for i,p in self.pages.items() if p['name']==name.strip()]
            if len(ids)!=1:
                raise ValueError('Unknown or ambiguous screen: '+name)
            plan.append(ids[0])
        steps = []
        for src,dst in zip(plan,plan[1:]):
            coords = self.pages[src]['buttons'].get(self.pages[dst]['uid'],[])
            if src==dst or len(coords)!=1:
                raise ValueError('Expected one direct screen button for each transition')
            steps.append((src,dst,coords[0]))
        results = []
        for src,dst,xy in steps:
            actual = self.register('LW',MARKER)
            if actual!=src:
                return dict(passed=False,steps=results,expected_start=src,actual=actual)
            self.touch(*xy)
            start = time.monotonic()
            while time.monotonic()-start<3:
                time.sleep(.1)
                actual = self.register('LW',MARKER)
                if actual==dst:
                    time.sleep(.25)
                    actual = self.register('LW',MARKER)
                    break
            results.append(dict(screen=self.pages[dst]['name'],expected=dst,actual=actual,
                                xy=xy,passed=actual==dst))
            if actual!=dst:
                break
        return dict(passed=len(results)==len(steps) and all(r['passed'] for r in results),steps=results)

    def test_link(self):
        self.active()
        previous = self.mode
        steps = []
        try:
            for action in ('online','freeze','online','offline','online'):
                initial = self.plc(action)
                start = time.monotonic()
                live = action=='online'
                while True:
                    time.sleep(.08)
                    snapshot = self.plc('status')
                    elapsed = time.monotonic()-start
                    if live:
                        ok = (snapshot['link']==2 and snapshot['quality']==1
                              and snapshot['plc_heartbeat']!=initial['plc_heartbeat']
                              and snapshot['panel_heartbeat']!=initial['panel_heartbeat']
                              and snapshot['panel_session']!=0)
                    else:
                        ok = (snapshot['link']==0 and snapshot['stage']==0
                              and snapshot['plc_heartbeat']==initial['plc_heartbeat'])
                    if ok or elapsed>=5:
                        break
                steps.append(dict(snapshot,passed=ok,elapsed_ms=round(elapsed*1000)))
                if not ok:
                    break
        finally:
            self.plc(previous)
        return dict(passed=len(steps)==5 and all(s['passed'] for s in steps),
                    steps=steps, restored_mode=previous)


def run(session, name, args):
    bench = session.bench
    if bench is None or bench.proc is not session.proc:
        raise ValueError('Start this MCP session simulator first')
    if name == 'fstudio_virtual_plc':
        action = args['action']
        return bench.test_link() if action=='test' else bench.plc(action)
    if name == 'fstudio_screen_test':
        return bench.route(args['route'].split('>'))
    address, space = args['address'], args['space']
    words = args.get('words',1)
    result = bench.register(space,address,words,args.get('value'))
    return dict(space=space,address=address,words=words,value=result,
                written='value' in args,verified=result==args.get('value',result))
