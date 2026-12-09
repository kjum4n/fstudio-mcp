from pathlib import Path
import hashlib,importlib.util,json,os,sqlite3,subprocess,sys,tempfile,unittest
HOME=Path(__file__).resolve().parent
spec=importlib.util.spec_from_file_location('server',HOME/'fstudio_mcp.py');m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)
NS=m.NS

class Tests(unittest.TestCase):
 def setUp(self):
  self.tmp=tempfile.TemporaryDirectory();self.root=Path(self.tmp.name).resolve();self.work=self.root/'work';self.work.mkdir();m.READ_ROOTS=[self.root/'source'];m.WORK_ROOT=self.work
  self.p=m.READ_ROOTS[0];(self.p/'HMI/Frame/Basic').mkdir(parents=True);(self.p/'HMI/System').mkdir();(self.p/'HMI/Macro').mkdir()
  (self.p/'Demo.fsprj').write_text('<Project/>')
  self.rel='HMI/Frame/Basic/a.wcfg';(self.p/self.rel).write_text(f'<HMIWindowInfo xmlns="{NS}" xmlns:i="http://www.w3.org/2001/XMLSchema-instance" xmlns:a="http://www.w3.org/2001/XMLSchema"><UniqueId>s1</UniqueId><Name>Обзор</Name><Graphicses><GraphicsBase i:type="a:unsignedInt"><UniqueId>g1</UniqueId><LabelContent>Пуск</LabelContent><Text>Пуск</Text><ReadAddress><Raw><RegisterId>4</RegisterId><MainAddress>123</MainAddress></Raw></ReadAddress></GraphicsBase></Graphicses></HMIWindowInfo>',encoding='utf-8')
  (self.p/'HMI/Macro/a.cfg').write_text(f'<Macro xmlns="{NS}"><Name>Logic</Name><SourceCode>int MacroMain(){{return 0;}}</SourceCode></Macro>',encoding='utf-8')
  c=sqlite3.connect(self.p/'HMI/System/fs2.s3db');c.execute('create table WindowsInfo(WindowId,Name,FullName,WindowType,OrderId)');c.commit();c.close()
 def tearDown(self):self.tmp.cleanup()
 def cp(self):return m.snapshot(self.p,self.work/'copy')
 def test_read_does_not_change_source(self):
  before={str(f):m.SHA(f) for f in self.p.rglob('*') if f.is_file()};r=m.call('fstudio_project_inspect',{'project_path':str(self.p)});self.assertEqual(r['screens'][0]['name'],'Обзор');self.assertEqual(before,{str(f):m.SHA(f) for f in self.p.rglob('*') if f.is_file()})
 def test_addresses_source(self):self.assertEqual(m.controls(self.p)[0]['addresses'][0]['address'],'123')
 def test_read_root_blocks_escape(self):
  with self.assertRaises(ValueError):m.allowed(self.root/'secret')
 def test_copy_source_and_database(self):
  p=self.cp();self.assertEqual(m.fingerprint(p),m.fingerprint(self.p));self.assertEqual(m.db_info(p)['integrity'],'ok')
 def test_copy_no_overwrite(self):
  self.cp()
  with self.assertRaises(ValueError):self.cp()
 def test_source_edit_denied(self):
  with self.assertRaises(ValueError):m.edit({'project_path':str(self.p),'file':self.rel,'expected_sha256':m.SHA(self.p/self.rel),'old_text':'Пуск','new_text':'Start','expected_matches':2,'dry_run':False})
 def args(self,p):return dict(project_path=str(p),file=self.rel,expected_sha256=m.SHA(p/self.rel),old_text='Пуск',new_text='Start',expected_matches=2)
 def test_dry_default(self):
  p=self.cp();a=self.args(p);r=m.edit(a);self.assertTrue(r['dry_run']);self.assertEqual(m.SHA(p/self.rel),a['expected_sha256'])
 def test_exact_label_change_preserves_qname(self):
  p=self.cp();a=self.args(p);a['dry_run']=False;r=m.edit(a);s=(p/self.rel).read_text(encoding='utf-8');self.assertIn('xmlns:a=',s);self.assertEqual(s.count('>Start<'),2);self.assertNotEqual(r['before_sha256'],r['after_sha256']);self.assertIn('Пуск',(self.p/self.rel).read_text(encoding='utf-8'))
 def test_stale_sha_blocks(self):
  p=self.cp();a=self.args(p);a['expected_sha256']='0'*64
  with self.assertRaises(ValueError):m.edit(a)
 def test_count_blocks(self):
  p=self.cp();a=self.args(p);a['expected_matches']=1
  with self.assertRaises(ValueError):m.edit(a)
 def test_traversal_blocks(self):
  p=self.cp();a=self.args(p);a['file']='../source/Demo.fsprj'
  with self.assertRaises(ValueError):m.edit(a)
 def test_bad_types(self):
  with self.assertRaises(ValueError):m.dispatch('fstudio_controls',{'project_path':str(self.p),'limit':True})
  with self.assertRaises(ValueError):m.dispatch('fstudio_controls',{'project_path':str(self.p),'limit':10000})
 def test_diff(self):
  p=self.cp();a=self.args(p);a['dry_run']=False;m.edit(a);r=m.call('fstudio_project_diff',{'project_path':str(self.p),'other_project_path':str(p)});self.assertEqual(r['changed'],[self.rel])
 def test_macro_guarded(self):
  p=self.cp();f=p/'HMI/Macro/a.cfg';a=dict(project_path=str(p),file=str(f.relative_to(p)),expected_sha256=m.SHA(f),source='int MacroMain(){return 1;}',dry_run=False);m.edit(a,True);self.assertIn('return 1',m.macros(p,True)[0]['source'])
 def test_dtd_denied(self):
  f=self.p/'x.cfg';f.write_text('<!DOCTYPE x><x/>')
  with self.assertRaises(ValueError):m.xml(f)
 def test_sql_error_not_hidden(self):
  (self.p/'HMI/System/fs2.s3db').write_bytes(b'bad database')
  with self.assertRaises(sqlite3.DatabaseError):m.db_info(self.p)
 def test_structural_not_build(self):
  r=m.call('fstudio_validate',{'project_path':str(self.p)});self.assertTrue(r['ok']);self.assertIn('not native compiler',r['scope'])
 def test_protocol_errors(self):
  self.assertEqual(m.handle({'id':1,'method':'bad'})['error']['code'],-32601)
  self.assertTrue(m.handle({'id':1,'method':'tools/call','params':{'name':'fstudio_controls','arguments':{'project_path':'bad'}}})['result']['isError'])
 def test_duplicate_ids(self):
  f=self.p/self.rel;s=f.read_text(encoding='utf-8').replace('<UniqueId>g1</UniqueId>','<UniqueId>s1</UniqueId>');f.write_text(s,encoding='utf-8');self.assertFalse(m.call('fstudio_validate',{'project_path':str(self.p)})['ok'])

 def test_pinned_upstream_runs_on_copy(self):
  before=m.fingerprint(self.p)
  result=m.call('fstudio_upstream_decode',{'project_path':str(self.p),'output_directory':str(self.work/'export')})
  self.assertEqual(m.fingerprint(self.p),before)
  self.assertEqual(len(result['files']),4)

if __name__=='__main__':unittest.main(verbosity=2)
