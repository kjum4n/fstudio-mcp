import unittest
from unittest.mock import patch, Mock
import test_fstudio_mcp as base
import fstudio_native as native

m = base.m


class NativeTests(unittest.TestCase):
    cp = base.Tests.cp
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown

    def test_clean_copy(self):
        for name in ('Bin', 'temp'):
            folder = self.p/name
            folder.mkdir()
            (folder/'fshmi.bin').write_bytes(b'old')
        before = native.digest(self.p)
        project = native.prepare(m, self.p)
        self.assertFalse((project.parent/'Bin').exists())
        self.assertFalse((project.parent/'temp').exists())
        self.assertEqual(native.digest(self.p), before)
        self.assertEqual(m.fingerprint(self.p), m.fingerprint(project.parent))
        self.assertTrue((self.cp()/'Bin/fshmi.bin').exists())

    def test_no_arbitrary_binary_or_pid(self):
        for name, args in [('build', dict(project_path=str(self.p), trusted_project=False)),
                           ('simulator_start', dict(build_id='x', run_trusted_macros=False)),
                           ('simulator_stop', dict(pid=42)), ('build_verify',dict(build_id='../Bin'))]:
            with self.assertRaises(ValueError):
                m.dispatch('fstudio_' + name, args)
        self.assertFalse(m.dispatch('fstudio_simulator_status', {})['running'])

    def test_modified_source_or_binary_rejected(self):
        session = native.Session()
        copy = native.prepare(m, self.p)
        folder = copy.parent/'Bin'
        folder.mkdir()
        binary = folder/'fshmi.bin'
        binary.write_bytes(b'a'*128)
        session.builds['test'] = self.p, native.digest(self.p), copy, native.digest(copy.parent)
        with patch.object(m,'macros',return_value=[]):
            self.assertEqual(session.verify(m,'test')[1]['files'],1)
            binary.write_bytes(b'b'*128)
            with self.assertRaises(ValueError):
                session.verify(m,'test')
            binary.write_bytes(b'a'*128)
            (self.p/'Demo.fsprj').write_text('changed')
            with self.assertRaises(ValueError):
                session.verify(m,'test')

    def test_required_macro_artifacts(self):
        b = self.p/'Bin'
        (b/'Macro').mkdir(parents=True)
        (b/'fshmi.bin').write_bytes(b'a'*128)
        uid = '1'*32
        with patch.object(m,'macros',return_value=[dict(id=uid,source='code')]):
            (b/'Macro'/('macro_'+uid+'.dll')).write_bytes(b'MZ')
            with self.assertRaises(ValueError):
                native.inspect_bin(m,self.p)
            (b/'Macro'/('macro_'+uid+'.so')).write_bytes(b'\x7fELF')
            self.assertEqual(native.inspect_bin(m,self.p)['macro_pairs'],1)

    def test_sim_log_requires_mode_path_and_memory(self):
        d = self.work/'MemFs'
        d.mkdir()
        log = d/'FglLog.txt'
        log.write_bytes(b'*GUI(1)*UserPrjDat:X\r\n*GUI(1)*RunMode:SimPlc\r\n')
        self.assertFalse(native.confirmed(self.work,'X'))
        (d/'lw.dat').write_bytes(b'x')
        self.assertTrue(native.confirmed(self.work,'X'))
        self.assertFalse(native.confirmed(self.work,'Y'))
        log.write_bytes(b'*GUI(1)*UserPrjDat:X\r\n')
        self.assertFalse(native.confirmed(self.work,'X'))

    def test_close_only_owned_process_on_timeout(self):
        session = native.Session()
        proc = Mock()
        with patch.object(native, 'native'), patch.object(native, 'check_idle'), \
             patch.object(native,'editor',return_value=proc), patch.object(native,'finish') as finish, \
             patch.object(native,'monitor',side_effect=TimeoutError):
            with self.assertRaises(TimeoutError):
                session.build(m,dict(project_path=str(self.p), trusted_project=True))
            finish.assert_called_once_with(proc)
            self.assertFalse(session.builds)

    def test_stale_timer_cannot_stop_new_session(self):
        session = native.Session()
        session.proc = Mock()
        session.proc.poll.return_value = None
        with patch.object(native,'finish') as finish, patch.object(native,'windows',return_value=[]):
            session.stop(Mock())
            finish.assert_not_called()
            session.stop()
            finish.assert_called_once_with(session.proc)
