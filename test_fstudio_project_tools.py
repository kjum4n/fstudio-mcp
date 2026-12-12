import copy
import unittest
from unittest.mock import patch
import test_fstudio_mcp as base
m = base.m


class ProjectToolsTests(unittest.TestCase):
    setUp = base.Tests.setUp
    tearDown = base.Tests.tearDown
    cp = base.Tests.cp

    def prepared(self):
        r = m.xml(self.p / self.rel)
        for k, v in [('Width', '800'), ('Height', '480')]:
            m.ET.SubElement(r, m.Q(k)).text = v
        gs = r.find(m.Q('Graphicses'))
        c = gs[0]
        pos = m.ET.SubElement(c, m.Q('Position'))
        for k, v in [('X', '20'), ('Y', '30'), ('Width', '100'), ('Height', '40'), ('MinWidth', '10'), ('MaxWidth', '500')]:
            m.ET.SubElement(pos, m.Q(k)).text = v
        other = copy.deepcopy(c)
        other.find(m.Q('UniqueId')).text = 'g2'
        gs.append(other)
        m.atomic_xml(self.p / self.rel, r)
        return self.cp()

    def args(self, p, **extra):
        return dict(project_path=str(p), file=self.rel, control_id='g1', expected_sha256=m.SHA(p / self.rel), **extra)

    def test_offline_context_and_property_paths(self):
        p = self.prepared()
        before = m.fingerprint(p)
        with patch.object(m.reference, 'request', side_effect=AssertionError('No HTTP')):
            result = m.dispatch('fstudio_project_search', dict(project_path=str(p), query='ПУСК', limit=1))
            self.assertEqual(result['total'], 2)
            self.assertEqual(len(result['results']), 1)
            detail = m.dispatch('fstudio_control_inspect', dict(project_path=str(p), file=self.rel, control_id='g1', query='LabelContent'))
            self.assertEqual(detail['properties'], [{'path':'/LabelContent[1]', 'value':'Пуск'}])
            self.assertEqual(m.fingerprint(p), before)

    def test_exact_address_usage_matches_fields_on_same_binding(self):
        screen = self.p / self.rel
        root = m.xml(screen)
        control = root.find(m.Q('Graphicses'))[0]
        for number, register, device in [('123', '4', 'PLC-A'),
                                          ('123', '5', 'PLC-B'),
                                          ('1123', '4', 'PLC-B')]:
            raw = m.ET.SubElement(control.find(m.Q('ReadAddress')), m.Q('Raw'))
            for key, value in [('MainAddress', number), ('RegisterId', register),
                               ('DeviceId', device)]:
                m.ET.SubElement(raw, m.Q(key)).text = value
        m.atomic_xml(screen, root)
        before = m.SHA(screen)
        args = dict(project_path=str(self.p), address='123', register_id='4')
        run = lambda **filters: m.dispatch('fstudio_address_usage', dict(args, **filters))
        self.assertEqual(run()['total_bindings'], 2)
        self.assertEqual(run(device_id='PLC-B')['total'], 0)
        self.assertEqual(run(offset=1)['results'], [])
        result = run(device_id='PLC-A', screen='s1')
        self.assertEqual(result['total'], 1)
        self.assertEqual(result['results'][0]['addresses'][0]['property_path'],
                         '/ReadAddress[1]/Raw[2]')
        self.assertEqual(m.SHA(screen), before)

    def test_macro_search_line_numbers_and_validation(self):
        p = self.prepared()
        r = m.dispatch('fstudio_project_search', dict(project_path=str(p), query='return', kind='macros'))
        self.assertEqual(r['results'][0]['matching_lines'][0]['line'], 1)
        for args in [dict(query=' '), dict(query='a',kind='bad')]:
            with self.assertRaises(ValueError):
                m.dispatch('fstudio_project_search',dict(project_path=str(p),**args))

    def test_preview_then_edit_only_selected_control_and_fields(self):
        p = self.prepared()
        a = self.args(p, x=40, width=110, old_label='Пуск',new_label='Start',expected_matches=2)
        before = m.xml(p/self.rel)
        other = m.ET.tostring(before.find(m.Q('Graphicses'))[1])
        result = m.dispatch('fstudio_control_update',a)
        self.assertTrue(result['dry_run'])
        self.assertEqual(m.SHA(p/self.rel), a['expected_sha256'])
        result = m.dispatch('fstudio_control_update',dict(a,dry_run=False))
        after = m.xml(p/self.rel)
        self.assertEqual(m.ET.tostring(after.find(m.Q('Graphicses'))[1]),other)
        target = after.find(m.Q('Graphicses'))[0]
        self.assertEqual(m.text(target.find(m.Q('Position')),'X'),'40')
        self.assertEqual(m.text(target,'LabelContent'),'Start')
        self.assertEqual(m.ET.tostring(target.find(m.Q('ReadAddress'))),m.ET.tostring(before.find(m.Q('Graphicses'))[0].find(m.Q('ReadAddress'))))
        self.assertIn('xmlns:a=',(p/self.rel).read_text(encoding='utf-8'))
        self.assertNotEqual(result['before_sha256'],result['after_sha256'])
        self.assertIn('Пуск',(self.p/self.rel).read_text(encoding='utf-8'))

    def test_reject_source_stale_and_traversal(self):
        p = self.prepared()
        for a in [self.args(self.p,x=40),dict(self.args(p,x=40),expected_sha256='0'*64),dict(self.args(p,x=40),file='../escape.wcfg')]:
            with self.assertRaises(ValueError): m.dispatch('fstudio_control_update',dict(a,dry_run=False))

    def test_reject_invalid_rectangle_and_vendor_size(self):
        p = self.prepared();before=m.fingerprint(p)
        for changes in [dict(x=790),dict(width=0),dict(x=True),dict(width=600),dict(width=5),dict(y=-1)]:
            with self.assertRaises(ValueError):m.dispatch('fstudio_control_update',self.args(p,dry_run=False,**changes))
        self.assertEqual(m.fingerprint(p),before)

    def test_wrong_label_count_is_atomic_with_geometry(self):
        p=self.prepared();before=m.SHA(p/self.rel)
        with self.assertRaises(ValueError):m.dispatch('fstudio_control_update',self.args(p,x=40,old_label='Пуск',new_label='Start',expected_matches=1,dry_run=False))
        self.assertEqual(m.SHA(p/self.rel),before)

    def test_invalid_xml_label_never_writes(self):
        p=self.prepared();before=m.SHA(p/self.rel)
        with self.assertRaises(m.ET.ParseError):
            m.dispatch('fstudio_control_update',self.args(p,old_label='Пуск',new_label='bad\x00label',expected_matches=2,dry_run=False))
        self.assertEqual(m.SHA(p/self.rel),before)

    def test_duplicate_id_ambiguous_geometry_and_noop(self):
        p=self.prepared()
        for changes in [{},dict(x=20),dict(old_label='Пуск')]:
            with self.assertRaises(ValueError):m.dispatch('fstudio_control_update',self.args(p,**changes))
        r=m.xml(p/self.rel);gs=r.find(m.Q('Graphicses'));gs[0].append(copy.deepcopy(gs[0].find(m.Q('Position'))));m.atomic_xml(p/self.rel,r)
        with self.assertRaises(ValueError):m.dispatch('fstudio_control_update',self.args(p,x=40))
        gs[1].find(m.Q('UniqueId')).text='g1';m.atomic_xml(p/self.rel,r)
        with self.assertRaises(ValueError):m.dispatch('fstudio_control_inspect',dict(project_path=str(p),file=self.rel,control_id='g1'))


if __name__ == '__main__':unittest.main(verbosity=2)
