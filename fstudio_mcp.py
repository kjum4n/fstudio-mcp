"""Local FStudio MCP. Standard library only. No GUI or device actions.
Optional context queries use only a fixed loopback editor endpoint.
Upstream decoder: taoziliyouchong/dsh-plc-decode (MIT), pinned in UPSTREAM.json.
Source XML is authoritative for editing; SQLite may be an older editor cache.
"""
from pathlib import Path
from contextlib import closing
from itertools import chain
import argparse,copy,hashlib,json,os,re,shutil,sqlite3,subprocess,sys,tempfile,xml.etree.ElementTree as ET
import fstudio_reference as reference
import fstudio_project_tools as project_tools
import fstudio_links as links
import fstudio_audit as audit_tools
import fstudio_native as native_tools

HOME=Path(__file__).resolve().parent
NS='http://schemas.flexem.com/fs/model/1'
Q=lambda n:'{'+NS+'}'+n
SHA=lambda p:hashlib.sha256(p.read_bytes()).hexdigest()
READ_ROOTS=[]
WORK_ROOT=None
NATIVE_ROOT=None
MAX_FILE=16*1024*1024

def allowed(path,write=False):
 p=Path(path).expanduser().resolve()
 roots=[WORK_ROOT] if write else READ_ROOTS+[WORK_ROOT]
 if not any(r and p.is_relative_to(r) for r in roots):raise ValueError('Path outside configured roots')
 # Never write through symlinks/junctions outside work root (resolve above).
 return p

def project(path):
 p=allowed(path);p=p.parent if p.suffix.lower()=='.fsprj' else p
 files=list(p.glob('*.fsprj'))
 if len(files)!=1 or not (p/'HMI').is_dir():raise ValueError('Expected one .fsprj and HMI directory')
 return p

def xml(path):
 path=allowed(path)
 if path.stat().st_size>MAX_FILE:raise ValueError('XML exceeds size limit')
 data=path.read_bytes()
 if b'<!DOCTYPE' in data.upper() or b'<!ENTITY' in data.upper():raise ValueError('DTD/entities are not supported')
 return ET.fromstring(data)

def text(r,n,default=''):
 e=r.find(Q(n));return e.text if e is not None and e.text is not None else default

def db_info(p):
 f=allowed(p/'HMI/System/fs2.s3db')
 if not f.exists():return {'present':False}
 with closing(sqlite3.connect(f.as_uri()+'?mode=ro',uri=True,timeout=2)) as c:
  c.execute('pragma query_only=on')
  names=[r[0] for r in c.execute("select name from sqlite_master where type='table'")]
  counts={}
  for table in ['WindowsInfo','OperationRecordComponent','VariableTagDetailsV2']:
   counts[table]=c.execute('select count(*) from "'+table+'"').fetchone()[0] if table in names else None
  integrity=c.execute('pragma quick_check').fetchone()[0]
 return {'present':True,'integrity':integrity,'counts':counts,'note':'Editor database/cache; source XML may be newer'}

def source_files(p):
 candidates=[*p.rglob('*.cfg'),*p.rglob('*.wcfg'),*p.glob('*.fsprj')]
 return sorted(allowed(f) for f in candidates if not any(x.lower() in ['backups','bin','temp'] for x in f.relative_to(p).parts))

def fingerprint(p):return {f.relative_to(p).as_posix():SHA(f) for f in source_files(p)}

def screens(p):
 result=[]
 for f in sorted((p/'HMI/Frame').rglob('*.wcfg')):
  if 'Backups' in f.parts:continue
  r=xml(f);gs=r.find(Q('Graphicses'))
  result.append({'file':str(f.relative_to(p)),'sha256':SHA(f),'name':text(r,'Name'),'id':text(r,'UniqueId'),'kind':f.parent.name,'width':text(r,'Width'),'height':text(r,'Height'),'controls':len(gs) if gs is not None else 0})
 return result

def controls(p,screen=None,*,address_paths=False):
 result=[]
 for s in screens(p):
  if screen is not None and screen not in [s['id'],s['name'],s['file']]:continue
  r=xml(p/s['file']);gs=r.find(Q('Graphicses'))
  for g in ([] if gs is None else gs):
   labels=[e.text for e in g.iter() if e.tag in [Q('LabelContent'),Q('Text')] and e.text]
   addresses=[]
   nodes=chain([('/',g)],project_tools.indexed_nodes(g)) if address_paths else ((None,e) for e in g.iter())
   for path,a in nodes:
    main=a.find(Q('MainAddress'));reg=a.find(Q('RegisterId'))
    if main is not None and reg is not None:
     addresses.append({'register':reg.text,'address':main.text,'device':text(a,'DeviceId'),'abbreviation':text(a,'Abbreviation'),'source_element':a.tag.split('}')[-1]})
     if path is not None:addresses[-1]['property_path']=path
   pos=g.find('.//'+Q('Position'))
   result.append({'screen':s['name'],'file':s['file'],'id':text(g,'UniqueId'),'type':g.get('{http://www.w3.org/2001/XMLSchema-instance}type',g.tag.split('}')[-1]),'labels':list(dict.fromkeys(labels)),'position':{k:text(pos,k) for k in ['X','Y','Width','Height']} if pos is not None else {},'addresses':addresses})
 return result

def macros(p,source=False):
 result=[]
 for f in sorted((p/'HMI/Macro').glob('*.cfg')):
  r=xml(f);s=text(r,'SourceCode')
  row={'name':text(r,'Name'),'id':text(r,'UniqueId'),'file':str(f.relative_to(p)),'sha256':SHA(f),'source_sha256':hashlib.sha256(s.encode()).hexdigest(),'source_length':len(s),'unresolved_aliases':sorted(set(re.findall(r'@(\w+)@',s)))}
  if source:row['source']=s
  result.append(row)
 return result

def snapshot(p,destination,*,clean=False):
 target=allowed(destination,True)
 if target.exists():raise ValueError('Destination must not exist')
 if target.is_relative_to(p):raise ValueError('Copy destination cannot be inside source')
 # Check all links before copying; no external directory link traversal.
 for current,dirs,files in os.walk(p,followlinks=False):
  for name in dirs+files:
   f=Path(current)/name
   if f.is_symlink() or (hasattr(f,'is_junction') and f.is_junction()):raise ValueError('Linked project entries are not supported')
 target.parent.mkdir(parents=True,exist_ok=True)
 tmp=Path(tempfile.mkdtemp(prefix='.copy-',dir=target.parent))
 try:
  def ignore(folder,names):
   skip=set(shutil.ignore_patterns('Backups','*.s3db','*.s3db-*')(folder,names))
   if clean and Path(folder)==p:skip.update(n for n in names if n.lower() in ('bin','temp'))
   return skip
  shutil.copytree(p,tmp,dirs_exist_ok=True,ignore=ignore)
  src=p/'HMI/System/fs2.s3db'
  if src.exists():
   with closing(sqlite3.connect(src.as_uri()+'?mode=ro',uri=True)) as a,closing(sqlite3.connect(tmp/'HMI/System/fs2.s3db')) as b:a.backup(b)
  if fingerprint(p)!=fingerprint(tmp):raise ValueError('Project changed during copy')
  tmp.rename(target)
 except Exception:
  shutil.rmtree(tmp);raise
 return target

def atomic_xml(f,r):
 ET.register_namespace('',NS);ET.register_namespace('i','http://www.w3.org/2001/XMLSchema-instance')
 # Preserve namespace used in QName-valued i:type attributes.
 if any(v.startswith('a:') for e in r.iter() for v in e.attrib.values()):r.set('xmlns:a','http://www.w3.org/2001/XMLSchema')
 data=ET.tostring(r,encoding='utf-8',xml_declaration=True)
 xml_tmp=f.with_name(f.name+'.tmp-'+os.urandom(6).hex())
 try:
  with xml_tmp.open('xb') as stream:stream.write(data);stream.flush();os.fsync(stream.fileno())
  os.replace(xml_tmp,f)
 finally:
  if xml_tmp.exists():xml_tmp.unlink()

def edit(a,macro=False):
 p=project(a['project_path']);allowed(p,True)
 rel=Path(a['file'])
 if rel.is_absolute() or '..' in rel.parts:raise ValueError('Expected project-relative file')
 f=allowed(p/rel,True)
 if not f.is_relative_to(p):raise ValueError('File outside project')
 if macro and (f.parent!=p/'HMI/Macro' or f.suffix!='.cfg'):raise ValueError('Expected macro cfg')
 if not macro and (not f.is_relative_to(p/'HMI/Frame') or f.suffix!='.wcfg'):raise ValueError('Expected screen wcfg')
 digest=SHA(f)
 if digest!=a['expected_sha256']:raise ValueError('File changed: expected SHA256 does not match')
 r=xml(f)
 if macro:
  e=r.find(Q('SourceCode'))
  if e is None:raise ValueError('SourceCode absent')
  e.text=a['source'];count=1
 else:
  found=[e for e in r.iter() if e.tag in [Q('LabelContent'),Q('Text')] and e.text==a['old_text']]
  count=len(found)
  if count!=a['expected_matches'] or count==0:raise ValueError('Label match count differs from reviewed count')
  for e in found:e.text=a['new_text']
 dry=a.get('dry_run',True)
 if not dry:
  if SHA(f)!=digest:raise ValueError('File changed during edit')
  atomic_xml(f,r)
 return {'dry_run':dry,'matches':count,'file':str(f),'before_sha256':digest,'after_sha256':SHA(f),'native_editor_save_and_build':'required; SQLite cache is not rewritten'}

def shortpath(p):
 p=Path(p)
 if os.name!='nt':return str(p)
 import ctypes
 # Filesystem path conversion for old vendor compilers, no UI automation.
 get=ctypes.windll.kernel32.GetShortPathNameW;get.argtypes=[ctypes.c_wchar_p,ctypes.c_wchar_p,ctypes.c_uint];get.restype=ctypes.c_uint
 buf=ctypes.create_unicode_buffer(32768)
 if p.exists() and get(str(p),buf,len(buf)):return buf.value
 if p.parent.exists() and get(str(p.parent),buf,len(buf)):return str(Path(buf.value)/p.name)
 return str(p)

def call(name,a):
 if name=='fstudio_capabilities':return {'version':'0.8.0','upstream':'dsh-plc-decode 192abe413187a51991b52e9ad5b599c5a190f8c4','read':['source XML','SQLite read-only','macros','addresses','diff','installed system register catalogue','installed macro API help','offline project context','control property paths','address usage and literal macro offsets','system field search','project map','static audit and OWLE/CSV comparison'],'write':'scratch copies only, optimistic SHA256, dry run default; selected control geometry and labels','native_macro_compile':'available when native-root configured; isolated ARM .so only','native_dto_check':'available when native-root configured; structural serialization only','native_full_build':'Windows FStudio F6 on fresh work copy','offline_simulator':'FSGUI SimPlc with LW access. Optional test_profile shuku_pr103 for virtual registers and screen tests. Test copies must not be deployed.','editor_bridge':'optional fixed loopback HTTP; status and work-copy search only; live search not verified','gui_actions':'native build and offline simulation only','device_network_actions':False,'native_root':str(NATIVE_ROOT) if NATIVE_ROOT else None,'work_root':str(WORK_ROOT)}
 if name in ('fstudio_simulator_read','fstudio_simulator_write','fstudio_virtual_plc','fstudio_screen_test'):
  return native_tools.bench.run(native_tools.session,name,a)
 if name=='fstudio_build':return native_tools.session.build(argparse.Namespace(**globals()),a)
 if name=='fstudio_build_verify':return native_tools.session.verify(argparse.Namespace(**globals()),a['build_id'])[1]
 if name=='fstudio_simulator_start':return native_tools.session.start(argparse.Namespace(**globals()),a)
 if name=='fstudio_simulator_status':return native_tools.session.status()
 if name=='fstudio_simulator_stop':return native_tools.session.stop()
 if name=='fstudio_installation_info':return reference.installation(NATIVE_ROOT)
 if name=='fstudio_system_registers':return reference.registers(NATIVE_ROOT,**a)
 if name=='fstudio_macro_api':return reference.macro_api(NATIVE_ROOT,**a)
 if name=='fstudio_editor_status':return reference.editor_status()
 if name=='fstudio_project_copy':
  p=project(a['project_path']);before=fingerprint(p);dest=snapshot(p,a['destination'])
  return {'copy':str(dest),'source_preserved':before==fingerprint(p),'database':db_info(dest)}
 p=project(a['project_path'])
 if name=='fstudio_project_audit':return audit_tools.audit(argparse.Namespace(**globals()),p,a)
 if name=='fstudio_project_map':return links.project_map(argparse.Namespace(**globals()),p,a)
 if name=='fstudio_address_usage':return project_tools.address_usage(argparse.Namespace(**globals()),p,a)
 if name=='fstudio_project_search':return project_tools.search(argparse.Namespace(**globals()),p,a)
 if name=='fstudio_control_inspect':return project_tools.inspect(argparse.Namespace(**globals()),a)
 if name=='fstudio_control_update':return project_tools.update(argparse.Namespace(**globals()),a)
 if name=='fstudio_editor_search':
  allowed(p,True)
  return reference.editor_search(p,a['kind'],a['query'])
 if name=='fstudio_project_inspect':return {'project':str(p),'files':len(fingerprint(p)),'screens':screens(p),'macros':macros(p),'database':db_info(p)}
 if name=='fstudio_controls':
  rows=controls(p,a.get('screen'));start=a.get('offset',0);limit=a.get('limit',100)
  return {'total':len(rows),'offset':start,'controls':rows[start:start+limit],'address_source':'source XML, not binary regex inference'}
 if name=='fstudio_macros':return {'macros':macros(p,a.get('include_source',False))}
 if name=='fstudio_project_diff':
  x=fingerprint(p);y=fingerprint(project(a['other_project_path']))
  return {'added':sorted(y.keys()-x.keys()),'removed':sorted(x.keys()-y.keys()),'changed':sorted(k for k in x.keys()&y.keys() if x[k]!=y[k]),'scope':'source cfg/wcfg/fsprj, excludes SQLite/binaries/backups'}
 if name=='fstudio_validate':
  errors=[];ids=[];count=0
  for f in source_files(p):
   try:
    r=xml(f);count+=1
    # Global IDs repeat in references by design; check screen/control identities only.
    if f.suffix=='.wcfg':
     ids.append(text(r,'UniqueId'));gs=r.find(Q('Graphicses'))
     ids.extend(text(g,'UniqueId') for g in ([] if gs is None else gs))
   except Exception as e:errors.append({'file':str(f.relative_to(p)),'error':str(e)})
  duplicate=sorted(x for x in set(ids) if x and ids.count(x)>1)
  if duplicate:errors.append({'duplicate_screen_control_ids':duplicate})
  database=db_info(p)
  if database.get('integrity','ok')!='ok':errors.append({'database':database})
  return {'ok':not errors,'xml_files':count,'errors':errors,'database':database,'scope':'structural only, not native compiler'}
 if name=='fstudio_label_replace':return edit(a)
 if name=='fstudio_macro_replace':return edit(a,True)
 if name=='fstudio_native_dto_validate':
  if NATIVE_ROOT is None:raise ValueError('native-root not configured')
  for f in source_files(p):xml(f)
  exe=HOME/'native/HmiDtoCheck.exe'
  if not exe.exists():raise ValueError('Native read-only DTO helper absent')
  run=subprocess.run([str(exe),str(NATIVE_ROOT/'Bin'),str(p)],capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=40)
  return {'ok':run.returncode==0,'exit_code':run.returncode,'output':run.stdout[-6000:],'stderr':run.stderr[-2000:],'scope':'native DTO deserialization only; not complete application build or simulator'}
 if name=='fstudio_macro_compile':
  if NATIVE_ROOT is None:raise ValueError('native-root not configured')
  rows=macros(p,True);selected=[m for m in rows if a['macro'] in [m['name'],m['id'],m['file']]]
  if len(selected)!=1:raise ValueError('Select one macro by exact name, id or relative path')
  macro=selected[0];r=xml(p/macro['file']);s=macro['source'];mid=text(r,'UniqueId');aliases={}
  addresses=r.find(Q('AddressCollection'))
  for item in ([] if addresses is None else addresses):
   w=item.find(Q('WordAddress'))
   if w is not None:aliases[text(item,'Name')]=text(w,'Id')
  for alias in set(re.findall(r'@(\w+)@',s)):
   if alias not in aliases:raise ValueError('Undefined macro alias: '+alias)
   s=s.replace('@'+alias+'@',json.dumps(mid)+', '+json.dumps(aliases[alias]))
  out=allowed(a['output_directory'],True)
  if out.exists():raise ValueError('Output directory must be new')
  compiler=NATIVE_ROOT/'Macro/Compiler/armeabi-4.8.3/bin/arm-none-linux-gnueabi-gcc-4.8.3.exe'
  if not compiler.exists():raise ValueError('Vendor ARM GCC 4.8.3 unavailable')
  out.mkdir(parents=True);c=out/'macro.c';c.write_text(s,encoding='utf-8');so=out/'macro.so'
  cmd=[shortpath(compiler),'-fPIC','-shared',shortpath(c),'-o',shortpath(so),'-I'+shortpath(NATIVE_ROOT/'Macro/Config'),'-L'+shortpath(NATIVE_ROOT/'Macro/Compiler/armeabi-4.8.3/lib'),'-lfsmacro','-lm']
  env=dict(os.environ);env['PATH']=shortpath(compiler.parent)+os.pathsep+env.get('PATH','')
  run=subprocess.run(cmd,cwd=out,env=env,capture_output=True,text=True,encoding='utf-8',errors='replace',timeout=40)
  (out/'compiler.log').write_text(run.stdout+run.stderr,encoding='utf-8')
  valid=run.returncode==0 and so.exists() and so.read_bytes()[:4]==b'\x7fELF'
  return {'ok':valid,'exit_code':run.returncode,'artifact':str(so) if valid else None,'sha256':SHA(so) if valid else None,'log':str(out/'compiler.log'),'diagnostics':(run.stdout+run.stderr)[-6000:],'scope':'isolated ARM macro shared library only; no execution, no complete panel build'}
 if name=='fstudio_upstream_decode':
  out=allowed(a['output_directory'],True)
  if out.exists():raise ValueError('Output directory must be new')
  src=HOME/'upstream/assets/fstudio-tables.py';pin=json.loads((HOME/'UPSTREAM.json').read_text(encoding='utf-8'))
  if hashlib.sha256(src.read_text(encoding='utf-8').encode('utf-8')).hexdigest()!=pin['decoder_sha256']:raise ValueError('Upstream decoder differs from reviewed revision')
  out.parent.mkdir(parents=True,exist_ok=True)
  with tempfile.TemporaryDirectory(prefix='decode-',dir=WORK_ROOT) as temp:
   temp=Path(temp);snap=snapshot(p,temp/'project')
   run=subprocess.run([sys.executable,str(src),str(snap),str(temp/'export')],capture_output=True,text=True,encoding='utf-8',env=dict(os.environ,PYTHONUTF8='1'),timeout=40)
   if run.returncode:raise ValueError('Upstream decode failed: '+run.stderr[-3000:])
   shutil.copytree(temp/'export',out)
  return {'output':str(out),'files':[f.name for f in out.iterdir()],'warning':'Upstream may suppress SQL errors; use project_inspect/validate to diagnose. Binary address extraction is heuristic, not a binding proof.'}
 raise ValueError('Unknown tool')

P={'type':'string'};B={'type':'boolean'};I={'type':'integer','minimum':1}
def tool(name,description,properties,required,write=False):return {'name':name,'description':description,'inputSchema':{'type':'object','properties':properties,'required':required,'additionalProperties':False},'annotations':{'readOnlyHint':not write,'destructiveHint':write,'openWorldHint':False}}
REGISTER_ARGS={'space':{'type':'string','enum':['LW','PLC']}, 'address':{'type':'integer','minimum':0,'maximum':65535},'words':{'type':'integer','minimum':1,'maximum':2}}
TOOLS=[
 tool('fstudio_capabilities','Server capabilities and native build/simulation scope.',{},[]),
 tool('fstudio_simulator_read','Read one or two unsigned little-endian words in active FSGUI LW or virtual PLC. PLC requires shuku_pr103.',REGISTER_ARGS,['space','address']),
 tool('fstudio_simulator_write','Write and read back one or two unsigned little-endian words in this session simulator only. PLC requires shuku_pr103.',{**REGISTER_ARGS,'value':{'type':'integer','minimum':0,'maximum':4294967295}},['space','address','value'],True),
 tool('fstudio_virtual_plc','Local PR103 register model for SHUKU 26007. Online drives heartbeat, freeze holds it, offline breaks transfer. Test checks loss and recovery and restores mode. No PLC code execution.',{'action':{'type':'string','enum':['online','freeze','offline','status','test']}},['action'],True),
 tool('fstudio_screen_test','Test shuku_pr103 FSGUI buttons and WindowInit markers. Pass 2-20 Basic screen names in order separated by > starting with current screen. Stops at first failure.',{'route':P},['route'],True),
 tool('fstudio_build','Compile trusted project in a new copy without Bin using installed Windows FStudio F6. Opens and closes its own editor. Requires interactive desktop and no running editor. Returns session build_id. Optional shuku_pr103 creates an instrumented test-only copy. Never deploy that copy.',{'project_path':P,'test_profile':{'type':'string','enum':['shuku_pr103']},'trusted_project':B,'timeout_seconds':{'type':'integer','minimum':20,'maximum':180}},['project_path','trusted_project'],True),
 tool('fstudio_build_verify','Verify source, copy, Bin and macro hashes for this session build.',{'build_id':P},['build_id']),
 tool('fstudio_simulator_start','Open verified FSGUI SimPlc offline. Runs native macro code on this computer. Only for trusted projects. Auto-stops after seconds or session exit.',{'build_id':P,'run_trusted_macros':B,'seconds':{'type':'integer','minimum':10,'maximum':1800}},['build_id','run_trusted_macros'],True),
 tool('fstudio_simulator_status','Inspect only the simulator started by this MCP session.',{},[]),
 tool('fstudio_simulator_stop','Close only the simulator started by this MCP session.',{},[],True),
 tool('fstudio_installation_info','Inspect configured native installation and AI/MCP component presence. Does not start applications.',{},[]),
 tool('fstudio_system_registers','Search installed vendor system register reference. Exact addresses include containing register ranges; no device reads or writes.',{'query':P,'language':{'type':'string','enum':['en','zh']},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100}},[]),
 tool('fstudio_macro_api','Search installed vendor macro function help, parameter types and examples. Does not compile or execute macros.',{'query':P,'language':{'type':'string','enum':['en','zh']},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':20}},[]),
 tool('fstudio_editor_status','Check fixed local FStudio AI macro HTTP bridge on 127.0.0.1:8273. Does not start editor or authenticate.',{},[]),
 tool('fstudio_editor_search','Search native editor context after verifying current project is the requested work copy. Requires already running native bridge; live compatibility not yet verified.',{'project_path':P,'kind':{'type':'string','enum':['tags','aliases','registers','functions','devices']},'query':P},['project_path','kind','query']),
 tool('fstudio_project_audit','Read-only structure and multiple writer audit. For missing, overlapping or unused PLC words supply plc_path (PR103 OWLE or UTF-8 CSV name,address,words,access), device_id and register_id. Add xml_delta and macro_delta separately to normalize addresses. Static candidates only. Counts cover all categories.',{'project_path':P,'plc_path':P,'device_id':P,'register_id':P,'xml_delta':{'type':'integer','minimum':-65535,'maximum':65535},'macro_delta':{'type':'integer','minimum':-65535,'maximum':65535},'category':{'type':'string','enum':['all','structure','conflict','coverage','unused','mismatch']},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100}},['project_path']),
 tool('fstudio_project_map','Read source-to-target references with counts, file paths and IDs. Optional literal query matches either endpoint. Macro offsets are static candidates.',{'project_path':P,'relation':{'type':'string','enum':['all','screen','macro','address','tag','label','device']},'query':P,'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100}},['project_path']),
 tool('fstudio_address_usage','Find XML MainAddress bindings and separately marked literal macro offsets. Filter by register/device. Screen restricts to controls. Paginated by control or file.',{'project_path':P,'address':P,'kind':{'type':'string','enum':['all','controls','macros','system']},'register_id':P,'device_id':P,'screen':P,'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100}},['project_path','address']),
 tool('fstudio_project_search','Offline literal context search in source controls, address fields, macro code and selected system settings. No AI account or running editor required.',{'project_path':P,'query':P,'kind':{'type':'string','enum':['all','controls','macros','system']},'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':100}},['project_path','query']),
 tool('fstudio_control_inspect','Inspect one top-level control by ID, indexed property paths and geometry candidates from source XML.',{'project_path':P,'file':P,'control_id':P,'query':P,'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':500}},['project_path','file','control_id']),
 tool('fstudio_control_update','Preview or update geometry/exact labels of one control in a work copy. Requires SHA256; rejects ambiguous geometry and rectangles outside screen. Native resave/build required.',{'project_path':P,'file':P,'control_id':P,'expected_sha256':P,'x':{'type':'integer','minimum':0,'maximum':32768},'y':{'type':'integer','minimum':0,'maximum':32768},'width':{'type':'integer','minimum':1,'maximum':32768},'height':{'type':'integer','minimum':1,'maximum':32768},'old_label':P,'new_label':P,'expected_matches':I,'dry_run':B},['project_path','file','control_id','expected_sha256'],True),
 tool('fstudio_project_inspect','Read source screens/macros and read-only SQLite counts; cache can be stale.',{'project_path':P},['project_path']),
 tool('fstudio_controls','Read screen controls, labels, geometry and XML address bindings; paginated.',{'project_path':P,'screen':P,'offset':{'type':'integer','minimum':0},'limit':{'type':'integer','minimum':1,'maximum':500}},['project_path']),
 tool('fstudio_macros','Read macro metadata and optionally source without execution.',{'project_path':P,'include_source':B},['project_path']),
 tool('fstudio_validate','Structural XML/identity/SQLite check, not native compilation.',{'project_path':P},['project_path']),
 tool('fstudio_project_diff','Compare project sources; no DB or binary equivalence claim.',{'project_path':P,'other_project_path':P},['project_path','other_project_path']),
 tool('fstudio_project_copy','Create new verified work copy; backup SQLite using its API.',{'project_path':P,'destination':P},['project_path','destination'],True),
 tool('fstudio_label_replace','Replace reviewed exact labels in work-copy wcfg only; SHA256 and match count required. Dry run default.',{'project_path':P,'file':P,'expected_sha256':P,'old_text':P,'new_text':P,'expected_matches':I,'dry_run':B},['project_path','file','expected_sha256','old_text','new_text','expected_matches'],True),
 tool('fstudio_macro_replace','Replace macro source in work-copy cfg only; no execution or native build. Dry run default.',{'project_path':P,'file':P,'expected_sha256':P,'source':P,'dry_run':B},['project_path','file','expected_sha256','source'],True),
 tool('fstudio_upstream_decode','Run pinned reviewed upstream decoder on disposable project copy; output only in work root.',{'project_path':P,'output_directory':P},['project_path','output_directory'],True),
 tool('fstudio_native_dto_validate','Read project using native ONI DTO library. Not full application build.',{'project_path':P},['project_path']),
 tool('fstudio_macro_compile','Compile one macro with vendor ARM GCC into new work directory. Never execute it or contact devices; not complete HMI build.',{'project_path':P,'macro':P,'output_directory':P},['project_path','macro','output_directory'],True),
]

def dispatch(name,args):
 schema=next((t['inputSchema'] for t in TOOLS if t['name']==name),None)
 if schema is None:raise ValueError('Unknown tool')
 if not isinstance(args,dict):raise ValueError('Arguments must be object')
 if set(args)-set(schema['properties']) or set(schema['required'])-set(args):raise ValueError('Unknown or missing arguments')
 for k,v in args.items():
  s=schema['properties'][k];typ=s['type']
  if (typ=='string' and not isinstance(v,str)) or (typ=='boolean' and type(v) is not bool) or (typ=='integer' and (type(v) is not int or v<s.get('minimum',-2**31) or v>s.get('maximum',2**31))):raise ValueError('Invalid argument type: '+k)
 return call(name,args)

def handle(m):
 if not isinstance(m,dict):return {'jsonrpc':'2.0','id':None,'error':{'code':-32600,'message':'Expected request object'}}
 if 'id' not in m:return None
 result={};method=m.get('method');params=m.get('params') or {}
 if method=='initialize':result={'protocolVersion':params.get('protocolVersion','2024-11-05'),'capabilities':{'tools':{}},'serverInfo':{'name':'fstudio','version':'0.8.0'},'instructions':'No device actions or downloads. Native Windows builds and SimPlc open windows and require trusted projects. Simulation executes native macros. Vendor reference lookup works offline. Optional editor context search uses only fixed loopback and verified work copies. Edits require scratch copy and native editor resave/build.'}
 elif method=='tools/list':result={'tools':TOOLS}
 elif method=='ping':pass
 elif method=='tools/call':
  try:result={'content':[{'type':'text','text':json.dumps(dispatch(params.get('name'),params.get('arguments',{})),ensure_ascii=False)}],'isError':False}
  except Exception as e:result={'content':[{'type':'text','text':json.dumps({'error':str(e)},ensure_ascii=False)}],'isError':True}
 else:return {'jsonrpc':'2.0','id':m['id'],'error':{'code':-32601,'message':'Method not found'}}
 return {'jsonrpc':'2.0','id':m['id'],'result':result}

def main():
 global READ_ROOTS,WORK_ROOT,NATIVE_ROOT
 ap=argparse.ArgumentParser();ap.add_argument('--read-root',action='append',required=True);ap.add_argument('--work-root',required=True);ap.add_argument('--native-root');args=ap.parse_args()
 READ_ROOTS=[Path(p).resolve() for p in args.read_root];WORK_ROOT=Path(args.work_root).resolve();WORK_ROOT.mkdir(parents=True,exist_ok=True)
 NATIVE_ROOT=Path(args.native_root).resolve() if args.native_root else None
 for line in sys.stdin.buffer:
  if len(line)>MAX_FILE:raise ValueError('Request too large')
  try:m=json.loads(line);r=handle(m)
  except (ValueError,TypeError) as e:r={'jsonrpc':'2.0','id':None,'error':{'code':-32700,'message':str(e)}}
  if r is not None:sys.stdout.buffer.write((json.dumps(r,ensure_ascii=False)+'\n').encode('utf-8'));sys.stdout.buffer.flush()

if __name__=='__main__':main()
