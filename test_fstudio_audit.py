import json
import unittest
from zipfile import ZipFile
import test_fstudio_mcp as base

m = base.m


class AuditTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def run_audit(self, **options):
        return m.dispatch('fstudio_project_audit', dict(project_path=str(self.p), **options))

    def csv(self, body, **options):
        f = self.p / 'map.csv'
        f.write_text('name,address,words,access\n' + body, encoding='utf8')
        return self.run_audit(plc_path=str(f), device_id='A', register_id='4', **options)

    def screen(self, *items):
        body = ''
        for i, (mode, device, addr) in enumerate(items):
            body += f'''<Control><UniqueId>c{i}</UniqueId><{mode}Address><Raw>
            <DeviceId>{device}</DeviceId><RegisterId>4</RegisterId><MainAddress>{addr}</MainAddress>
            </Raw></{mode}Address></Control>'''
        (self.p/self.rel).write_text(f'<Screen xmlns="{m.NS}"><Graphicses>{body}</Graphicses></Screen>')

    def macro(self, code):
        (self.p/'HMI/Macro/a.cfg').write_text(f'''<Macro xmlns="{m.NS}"><MacroAddressInfo>
        <Name>PR</Name><AddressType>Word</AddressType><WordAddress><DeviceId>A</DeviceId>
        <RegisterId>4</RegisterId><MainAddress>1</MainAddress></WordAddress></MacroAddressInfo>
        <SourceCode>{code}</SourceCode></Macro>''')

    def test_multiple_readers_and_other_devices(self):
        self.screen(('Read','A',7), ('Read','A',7), ('Write','A',7), ('Write','B',7))
        self.assertEqual(self.run_audit()['counts'], {})
        self.screen(('Write','A',7), ('Write','A',7))
        self.assertEqual(self.run_audit()['counts'], {'multiple_writers': 1})

    def test_dword_overlap_and_distinct_owners(self):
        self.screen(('Write','A',8))
        self.macro('SetDWord(@PR@,7,0); SetDWord(@PR@,7,1);')
        r = self.run_audit()
        self.assertEqual(r['counts'], {'multiple_writers': 1})
        self.assertEqual(r['findings'][0]['address'], 8)
        self.assertEqual(r['findings'][0]['owner_count'], 2)

    def test_wrappers_and_coverage(self):
        self.screen(('Read','A',11))
        self.macro('''#define PR_RD(words,addr,n) GetMem(words,@PR@,(addr),(n)*2)
        PR_RD(b,11,2); PR_RD(a,i+4,4); /* PR_RD(a,14,2); */
        SetMem(b,@PR@,13,4);''')
        before = m.fingerprint(self.p)
        r = self.csv('x,10,3,R\ny,13,2,R\nz,15,1,R', xml_delta=-1)
        self.assertEqual(r['matched_words'], 5)
        self.assertEqual(r['counts'], dict(access_mismatch=2, unresolved_reference=1, no_static_hmi_reference=1))
        self.assertEqual(m.fingerprint(self.p), before)

    def test_csv_overlap_pagination_and_access(self):
        self.screen(('Write','A',7), ('Read','A',10))
        body = 'x,7,2,R\ny,8,1,R\nz,11,1,R'
        r = self.csv(body, category='mismatch', limit=1, offset=1)
        self.assertEqual(r['total'], 2)
        self.assertEqual(r['counts']['plc_overlap'], 1)
        self.assertEqual(r['counts']['partial_word_coverage'], 1)
        self.assertEqual(r['findings'][0]['code'], 'not_in_plc_table')
        unused = self.csv(body, category='unused')['findings']
        self.assertEqual([i['variable']['name'] for i in unused], ['y', 'z'])

    def test_owle_skips_remote_and_rejects_ambiguity(self):
        self.screen(('Read','A',8))
        file = self.p/'test.owle'
        options = dict(plc_path=str(file), device_id='A', register_id='4')
        def write(types):
            settings = [dict(Discriminator=t, VariableModels=[dict(Name='v', Register=7, DataType=4)]) for t in types]
            with ZipFile(file, 'w') as z:
                z.writestr('Project', json.dumps(dict(other={}, root=dict(ProjectSettingModels=settings))))
        write([5,1])
        r = self.run_audit(**options)
        self.assertEqual((r['plc_variables'], r['matched_words'], r['plc_words']), (1,1,2))
        write([1,1])
        with self.assertRaises(ValueError):
            self.run_audit(**options)

    def test_fail_closed(self):
        for options in [dict(plc_path='anything'),dict(category='bad'),dict(xml_delta=1),
                        dict(plc_path=str(self.root/'outside.csv'),device_id='A',register_id='4')]:
            with self.assertRaises(ValueError):
                self.run_audit(**options)
        with self.assertRaises(ValueError):
            self.csv('x,7,0,R')
        (self.p/self.rel).write_text('<bad>')
        self.assertFalse(self.run_audit()['complete'])

    def test_control_bar_is_not_navigation(self):
        (self.p/'HMI/System/windows.cfg').write_text(
            f'<Root xmlns="{m.NS}"><Action><FuncType>ControlBar</FuncType><Window>system</Window>'
            '</Action><Action><FuncType>Close</FuncType><Window>popup</Window></Action><Action><Window>missing</Window></Action></Root>')
        r = self.run_audit(category='structure')
        self.assertEqual(r['total'], 1)
        self.assertEqual(r['findings'][0]['target']['id'], 'missing')
