import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import scanner


class PowerPointScannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q', '-b', 'main')
        self.git('config', 'user.name', 'Synthetic Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        (self.repo / 'readme.txt').write_text('Synthetic fixture.\n')
        self.commit('Initial fixture')
        self.base = self.git('rev-parse', 'HEAD')
        self.policy = {'require_retired_history_guard': True,
                       'retired_commit_sha256': ['0' * 64], 'approved_findings': []}

    def git(self, *args):
        return subprocess.check_output(['git', '-C', str(self.repo), *args],
                                       stderr=subprocess.DEVNULL).decode().strip()

    def commit(self, message):
        self.git('add', '.')
        self.git('commit', '-qm', message)
        return self.git('rev-parse', 'HEAD')

    def test_slide_note_and_image_signals_are_redacted(self):
        (self.repo / 'deck.pptx').write_bytes(b'PK\x03\x04synthetic container')
        head = self.commit('Add synthetic deck')
        parts = [('ppt/slides/slide1.xml', 'slide@example.invalid'),
                 ('ppt/notesSlides/notesSlide1.xml', 'note@example.invalid'),
                 ('ppt/media/image1.png', 'image@example.invalid')]
        with patch.object(scanner._pptx, 'inspect_pptx', return_value={'segments':parts,'identifiers':[],'unread':[]}):
            result = scanner.scan(str(self.repo), self.base, head, self.policy)
        self.assertEqual(len(result['findings']), 3)
        self.assertEqual({f['kind'] for f in result['findings']}, {'email-address'})
        self.assertEqual({f['file_id'] for f in result['findings']},
                         {scanner.digest('deck.pptx')[:12]})
        self.assertEqual(len({f['part_id'] for f in result['findings']}), 3)
        serial = json.dumps(result)
        for value in ('slide@example.invalid', 'note@example.invalid',
                      'image@example.invalid', 'deck.pptx', 'slide1.xml'):
            self.assertNotIn(value, serial)

    def test_transient_powerpoint_content_is_still_scanned(self):
        p = self.repo / 'deck.pptx'
        p.write_bytes(b'PK\x03\x04first')
        first = self.commit('First synthetic deck')
        p.write_bytes(b'PK\x03\x04second')
        head = self.commit('Replace synthetic deck')
        with patch.object(scanner._pptx, 'inspect_pptx',
                          side_effect=[{'segments':[('slide', 'person@example.invalid')],'identifiers':[],'unread':[]},
                                       {'segments':[('slide', 'Clean synthetic content')],'identifiers':[],'unread':[]}]) as reader:
            result = scanner.scan(str(self.repo), self.base, head, self.policy)
        self.assertEqual(reader.call_count, 2)
        self.assertEqual(result['findings'][0]['commit'], first)

    def test_unreadable_or_unsupported_pptx_cannot_pass(self):
        (self.repo / 'deck.pptx').write_bytes(b'PK\x03\x04broken')
        head = self.commit('Add unsupported synthetic deck')
        with patch.object(scanner._pptx, 'inspect_pptx',
                          side_effect=scanner._pptx.IncompletePptx('resource-limit')):
            result = scanner.scan(str(self.repo), self.base, head, self.policy)
        self.assertEqual(result['findings'][0]['kind'], 'unscanned-file')

    def test_other_binary_files_remain_unscannable(self):
        (self.repo / 'deck.pptm').write_bytes(b'PK\x03\x04\x00macro-like fixture')
        head = self.commit('Add unsupported format')
        with patch.object(scanner._pptx, 'inspect_pptx') as reader:
            result = scanner.scan(str(self.repo), self.base, head, self.policy)
        reader.assert_not_called()
        self.assertEqual(result['findings'][0]['kind'], 'unscanned-file')

    def test_partial_metadata_keeps_text_identifier_and_unread_findings_redacted(self):
        (self.repo / 'deck.pptx').write_bytes(b'PK\x03\x04synthetic container')
        head = self.commit('Add synthetic metadata fixture')
        report = {'segments':[('image::icc/description','metadata@example.invalid')],
                  'identifiers':[('image::icc/device','123456789')],
                  'unread':[('image::icc/private','unsupported-icc-tag')]}
        with patch.object(scanner._pptx, 'inspect_pptx', return_value=report):
            result = scanner.scan(str(self.repo), self.base, head, self.policy)
        self.assertCountEqual([f['kind'] for f in result['findings']],
                              ['email-address','device-identifier','unscanned-file'])
        for value in ('metadata@example.invalid','123456789','image::icc','deck.pptx'):
            self.assertNotIn(value, json.dumps(result))

    def test_allowing_device_identifier_never_allows_unread_metadata(self):
        (self.repo / 'deck.pptx').write_bytes(b'PK\x03\x04synthetic container')
        head = self.commit('Add synthetic metadata fixture')
        part,value='image::icc/device','123456789'
        self.policy['approved_findings']=[{
            'fingerprint':scanner.fingerprint('device-identifier','deck.pptx::pptx/'+part,value),
            'reason':'Synthetic test only','reviewed_by':'synthetic fixture',
            'source':'https://example.invalid/synthetic-review'}]
        report={'segments':[],'identifiers':[(part,value)],
                'unread':[('image::icc/private','unsupported-icc-tag')]}
        with patch.object(scanner._pptx, 'inspect_pptx', return_value=report):
            result=scanner.scan(str(self.repo),self.base,head,self.policy)
        self.assertEqual([f['kind'] for f in result['findings']],['unscanned-file'])


if __name__ == '__main__':
    unittest.main()
