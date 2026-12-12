import tempfile
from pathlib import Path
import unittest
from unittest.mock import Mock, patch

import fstudio_bench as b
import fstudio_mcp as m


class BenchTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        (self.root/'MemFs').mkdir()
        self.proc = Mock()
        self.proc.poll.return_value = None
        pages = {1:dict(name='A',uid='a',buttons={'b':[(10,20)]}),
                 2:dict(name='B',uid='b',buttons={})}
        self.bench = b.Bench(self.proc,self.root,pages,(100,100),Mock())
        self.addCleanup(self.bench.close)
        self.bench.lw.write_bytes(bytes(16000))
        self.bench.image.write_bytes(bytes(131074))

    def test_separate_images_and_width(self):
        reg = self.bench.register
        reg('LW',3,2,0x1234abcd)
        reg('PLC',3,1,13)
        self.assertEqual((reg('LW',3),reg('LW',4)),(0xabcd,0x1234))
        self.assertEqual(reg('PLC',3),13)
        self.assertEqual(reg('PLC',65534,2,4294967295),4294967295)

    def test_invalid_ranges_and_reserved_words(self):
        for args in [('LW',8000,1,0),('PLC',65535,2,1),('PLC',-1,1,0),('LW',1998,2,0),
                     ('LW',0,1,65536),('PLC',16389,2,0),('BAD',0,1,0)]:
            with self.assertRaises(ValueError):
                self.bench.register(*args)

    def test_ordinary_session_and_shutdown(self):
        self.bench.pages = None
        self.assertEqual(self.bench.register('LW',10,1,12),12)
        with self.assertRaises(ValueError):
            self.bench.plc('online')
        self.proc.poll.return_value = 0
        with self.assertRaises(ValueError):
            self.bench.register('LW',10)

    def test_profiles_reject_unknown_macros(self):
        for code in ('', '@PR@'):
            with self.assertRaises(ValueError):
                b.adapt(code,'img')
        source = '#define PR_RD(words,addr,n) GetMem(words,@PR@,(addr),(n)*2)\n#define PR_WR(words,addr,n) SetMem(words,@PR@,(addr),(n)*2)'
        self.assertNotIn('@PR@',b.adapt(source,'img'))
        with self.assertRaises(ValueError):
            b.adapt(source+'\nGetWord(@PR@,1)','img')

    def test_freeze_and_offline(self):
        self.bench.register('PLC',16416,2,4)
        self.bench.plc('freeze')
        self.assertEqual(b.transfer(self.bench.image,0,1),1)
        self.assertEqual(self.bench.register('PLC',16416,2),4)
        self.bench.plc('offline')
        self.assertEqual(b.transfer(self.bench.image,0,1),0)

    def test_screen_preconditions(self):
        with patch.object(self.bench,'touch') as touch:
            self.assertFalse(self.bench.route(['A','B'])['passed'])
            for route in (['B','A'],['A'],['A','X'],['A','A']):
                with self.assertRaises(ValueError):
                    self.bench.route(route)
            touch.assert_not_called()

    def test_route_checks_actual_marker(self):
        b.transfer(self.bench.lw,b.MARKER,1,1)
        with patch.object(self.bench,'touch',side_effect=lambda x,y:b.transfer(self.bench.lw,b.MARKER,1,2)):
            self.assertTrue(self.bench.route(['A','B'])['passed'])

    def test_mcp_guards(self):
        with self.assertRaises(ValueError):
            m.dispatch('fstudio_simulator_read',dict(space='LW',address=1))
        with self.assertRaises(ValueError):
            m.dispatch('fstudio_simulator_write',dict(space='LW',address=1,value=True))
        with self.assertRaises(ValueError):
            m.dispatch('fstudio_build',dict(project_path='x',trusted_project=True,test_profile='bad'))
