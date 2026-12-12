import json
import test_fstudio_mcp as base
import unittest

m = base.m


class ReferenceTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def run_tool(self, name, **args):
        return m.dispatch('fstudio_' + name, dict(project_path=str(self.p), **args))

    def config(self, path, content):
        (self.p / 'HMI' / path).write_text(
            f'<Root xmlns="{m.NS}">{content}</Root>', encoding='utf-8')

    def test_macro_offsets(self):
        self.config('Macro/a.cfg', '''<Name>Exchange</Name>
        <AddressCollection><MacroAddressInfo><Name>LW</Name><AddressType>Word</AddressType>
        <BitAddress><DeviceId>B</DeviceId><RegisterId>4</RegisterId></BitAddress>
        <WordAddress><DeviceId>A</DeviceId><RegisterId>4</RegisterId><MainAddress>22</MainAddress></WordAddress>
        </MacroAddressInfo></AddressCollection>
        <SourceCode>// SetWord(@LW@,910,0);
        /* SetWord(@LW@,910,0); */
        "GetWord(@LW@,910)";
        SetWord(@LW@,910,1); GetWord(@LW@, 910);
        SetWord(@LW@,910+i,0); GetWord(@LW@,1910);
        GetWord(@missing@,910);
        </SourceCode>''')
        r = self.run_tool('address_usage', address='910', register_id='4', device_id='A')
        self.assertEqual((r['literal_offsets'], r['xml_bindings']), (2, 0))
        calls = r['results'][0]['addresses']
        self.assertEqual([c['function'] for c in calls], ['SetWord', 'GetWord'])
        self.assertEqual((calls[0]['line'], calls[0]['base_address']), (4, '22'))
        self.assertNotEqual(calls[0]['column'], calls[1]['column'])
        self.assertEqual(self.run_tool('address_usage', address='910', device_id='B')['total'], 0)
        self.assertEqual(self.run_tool('address_usage', address='910')['literal_offsets'], 3)
        self.assertEqual(self.run_tool('address_usage', address='22', kind='macros')['xml_bindings'], 1)

    def test_config_scope_and_redaction(self):
        self.config('System/AlertAndEventConfigInfo.cfg', '''
        <AlertAndEventItems><Alarm><Name>Перегрев</Name><Raw><RegisterId>4</RegisterId>
        <DeviceId>A</DeviceId><MainAddress>123</MainAddress></Raw></Alarm></AlertAndEventItems>
        <Password><TagName>hidden123</TagName></Password><Other>hidden123</Other>''')
        before = m.fingerprint(self.p)
        self.assertEqual(self.run_tool('address_usage', address='123')['total'], 2)
        self.assertEqual(self.run_tool('address_usage', address='123', screen='s1')['total'], 1)
        result = self.run_tool('address_usage', address='123', kind='system')
        self.assertEqual(result['results'][0]['addresses'][0]['property_path'],
                         '/AlertAndEventItems[1]/Alarm[1]/Raw[1]')
        self.assertEqual(self.run_tool('project_search', query='перегрев', kind='system')['total'], 1)
        self.assertEqual(self.run_tool('project_search', query='hidden123')['total'], 0)
        self.assertNotIn('hidden123', json.dumps(self.run_tool('project_map')))
        self.assertEqual(before, m.fingerprint(self.p))

    def test_map_resolves_references_and_paginates(self):
        self.config('Macro/a.cfg', '<UniqueId>m1</UniqueId><Name>Exchange</Name>')
        self.config('System/PlanTaskConfigInfo.cfg', '''
        <MacroId>m1</MacroId><Window>s1</Window><WindowId>missing</WindowId>
        <TagName>motor</TagName><AddressLabelId>00000000-0000-0000-0000-000000000000</AddressLabelId>''')
        r = self.run_tool('project_map', relation='screen', limit=1)
        self.assertEqual(r['counts'], {'screen': 2})
        self.assertEqual(r['edges'][0]['target']['name'], 'Обзор')
        page = self.run_tool('project_map', relation='screen', offset=1)
        self.assertFalse(page['edges'][0]['target']['resolved'])
        self.assertEqual(self.run_tool('project_map', query='exchange')['counts'], {'macro': 1})
        self.assertEqual(self.run_tool('project_map', relation='label')['total'], 0)
        self.assertEqual(self.run_tool('project_map', relation='tag')['total'], 1)
        edge = self.run_tool('project_map', relation='address')['edges'][0]
        self.assertEqual(edge['source']['control_id'], 'g1')

    def test_invalid_options(self):
        with self.assertRaises(ValueError):
            self.run_tool('project_map', relation='bad')
        with self.assertRaises(ValueError):
            self.run_tool('address_usage', kind='system', address='123', screen='s1')

    def test_sampling_and_device_filter(self):
        self.config('System/DataSampleConfigInfo.cfg', '''
        <DataSampleInfos><Item><Name>Температура</Name><Raw>
        <MainAddress>910</MainAddress><DeviceId>PLC2</DeviceId><RegisterId>4</RegisterId>
        </Raw></Item></DataSampleInfos>''')
        args = dict(kind='system', address='910', register_id='4')
        self.assertEqual(self.run_tool('address_usage', **args, device_id='PLC1')['total'], 0)
        self.assertEqual(self.run_tool('address_usage', **args, device_id='PLC2')['total'], 1)
        self.assertEqual(self.run_tool('project_search', query='температура')['total'], 1)
