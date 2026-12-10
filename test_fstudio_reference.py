import importlib.util
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import fstudio_reference as ref
from test_fstudio_mcp import m


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        (self.root / 'Device/HMI').mkdir(parents=True)
        (self.root / 'Macro/Config').mkdir(parents=True)
        (self.root / 'Device/HMI/SysRegs.CFG').write_text('''<SpecialRegisters><Group>
        <Language Lang="en" Name="Network"/>
        <Register RegId="256" MainAddress="10" AddressWidth="Word" RegCount="4">
        <Language Lang="en" Name="SRW10: MAC Address">Four words</Language></Register>
        <Register RegId="256" MainAddress="100" AddressWidth="Word">
        <Language Lang="en" Name="SRW100: Other">Other</Language></Register>
        </Group></SpecialRegisters>''', encoding='utf-8')
        (self.root / 'Macro/Config/InputHelper.cfg').write_text('''<HelpTree><Node>
        <Name Lang="en">Read</Name><Node><Name Lang="en">Read word</Name>
        <Function>GetWord</Function><Tip Lang="en">Read a word</Tip>
        <Paras Lang="en"><Para PID="1" AddressWidth="Word"/><Ret DataType="unsigned short"/></Paras>
        </Node></Node></HelpTree>''', encoding='utf-8')

    def tearDown(self):
        self.tmp.cleanup()

    def test_containing_range_and_exact_address(self):
        self.assertEqual(ref.registers(self.root, 'SRW11')['registers'][0]['count'], 4)
        self.assertEqual(ref.registers(self.root, 'SRW1')['total'], 0)
        self.assertEqual(ref.registers(self.root, 'SRW14')['total'], 0)
        self.assertEqual(ref.registers(self.root, 'SRW100')['total'], 1)

    def test_language_fallback_and_macro_parameter_types(self):
        self.assertEqual(ref.registers(self.root, 'SRW11', language='zh')['registers'][0]['description'], 'Four words')
        row = ref.macro_api(self.root, 'getword')['functions'][0]
        self.assertEqual(row['return']['DataType'], 'unsigned short')
        self.assertEqual(row['parameters'][0]['AddressWidth'], 'Word')

    def test_no_unknown_endpoints_or_cloud(self):
        for endpoint in ['/api/ai/gettoken', '/api/Compile', 'https://example.org']:
            with self.assertRaises(ValueError):
                ref.request('POST', endpoint)

    def test_mismatched_editor_project_never_searches(self):
        with patch.object(ref, 'editor_status', return_value={'available': True, 'active_hmi_directory': str(self.root / 'other/HMI')}), patch.object(ref, 'request') as request:
            with self.assertRaises(ValueError):
                ref.editor_search(self.root, 'functions', 'GetWord')
            request.assert_not_called()

    def test_text_error_is_not_success(self):
        with patch.object(ref, 'editor_status', return_value={'available': True, 'active_hmi_directory': str(self.root / 'HMI')}), patch.object(ref, 'request', return_value='Query failed: localhost:8273'):
            with self.assertRaises(ValueError):
                ref.editor_search(self.root, 'functions', 'GetWord')

    def test_valid_native_search_shape(self):
        with patch.object(ref, 'editor_status', return_value={'available': True, 'active_hmi_directory': str(self.root / 'HMI')}), patch.object(ref, 'request', return_value=[{'Name': 'GetWord'}]) as request:
            result = ref.editor_search(self.root, 'functions', 'GetWord')
            self.assertEqual(result['results'][0]['Name'], 'GetWord')
            request.assert_called_once_with('POST', '/api/BuiltInFunc/Search', {'Query': 'GetWord'})

    def test_absent_bridge_is_explicit(self):
        with patch.object(ref, 'request', side_effect=ConnectionRefusedError('test refusal')):
            self.assertFalse(ref.editor_status()['available'])
            with self.assertRaises(ValueError):
                ref.editor_search(self.root, 'functions', 'GetWord')


class WorkCopyGuardTests(unittest.TestCase):
    def test_editor_search_refuses_source_before_http(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary).resolve()
            source = root / 'source'
            (source / 'HMI').mkdir(parents=True)
            (source / 'Test.fsprj').write_text('<Project/>')
            with patch.object(m, 'READ_ROOTS', [source]), patch.object(m, 'WORK_ROOT', root / 'work'), patch.object(ref, 'editor_search') as request:
                with self.assertRaises(ValueError):
                    m.dispatch('fstudio_editor_search', {'project_path': str(source), 'kind': 'functions', 'query': 'GetWord'})
                request.assert_not_called()


if __name__ == '__main__':
    unittest.main(verbosity=2)
