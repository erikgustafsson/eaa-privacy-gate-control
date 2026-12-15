"""Synthetic end-to-end coverage of metadata, OCR and blocking findings."""
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tempfile
import unittest
import zlib
from unittest.mock import patch

import gate
import pptx_reader
import scanner
from test_icc_reader import profile, iccp, desc, mmod
from test_pptx_reader import pptx, png


def metadata_deck(copies=1, unknown=True):
    tags = [(b'desc', desc('Contact: metadata@example.invalid')),
            (b'mmod', mmod(serial=123456789))]
    if unknown:
        tags.append((b'vcgp', b'vcgp' + b'\0' * 4 + b'\1' + b'\0' * 47))
    data = profile(tags)
    image = png(colour=2,raw=b'\0\x80\x80\x80',extra_chunks=[(b'iCCP', iccp(data))])
    return pptx({f'ppt/media/image{n}.png':image for n in range(1,copies+1)}), data


class PptxIccTests(unittest.TestCase):
    def test_partial_profile_retains_text_and_identifier_but_never_clears(self):
        data,_ = metadata_deck()
        before = hashlib.sha256(data).hexdigest()
        result = pptx_reader.inspect_pptx(data, ocr=lambda *args: 'Synthetic visible text')
        self.assertIn('metadata@example.invalid', '\n'.join(t for _,t in result['segments']))
        self.assertEqual([v for _,v in result['identifiers']], ['123456789'])
        self.assertEqual([c for _,c in result['unread']], ['unsupported-icc-tag'])
        self.assertEqual(hashlib.sha256(data).hexdigest(), before)
        with self.assertRaises(pptx_reader.IncompletePptx):
            pptx_reader.extract_pptx(data, ocr=lambda *args: 'Synthetic visible text')

    def test_duplicate_profiles_keep_per_image_locations_and_budget(self):
        data,icc = metadata_deck(copies=2)
        result = pptx_reader.inspect_pptx(data, ocr=lambda *args: 'Synthetic visible text')
        self.assertEqual(result['icc_profiles'], 2)
        self.assertEqual(len({p for p,_ in result['identifiers']}), 2)
        self.assertEqual(len({p for p,_ in result['unread']}), 2)
        with patch.object(pptx_reader,'MAX_TOTAL_ICC_BYTES',2*len(icc)-1):
            with self.assertRaises(pptx_reader.IncompletePptx) as caught:
                pptx_reader.inspect_pptx(data, ocr=lambda *args: 'Synthetic visible text')
        self.assertEqual(caught.exception.code,'resource-limit')

    def test_empty_ocr_does_not_hide_readable_metadata_or_clear_other_image(self):
        data,_ = metadata_deck(copies=2)
        result = pptx_reader.inspect_pptx(data, ocr=lambda *args: '')
        self.assertEqual(len(result['identifiers']), 2)
        self.assertCountEqual([c for _,c in result['unread']],
                              ['unsupported-icc-tag']*2 + ['ocr-empty']*2)

    def test_iccp_must_precede_palette_and_pixel_data_and_exclude_srgb(self):
        data = profile([(b'desc',desc())])
        invalid_images = [png(colour=2,raw=b'\0\x80\x80\x80',extra_chunks=[(b'sRGB',b'\0'),(b'iCCP',iccp(data))]),
                          png(colour=2,raw=b'\0\x80\x80\x80',extra_chunks=[(b'PLTE',b'\0\0\0'),(b'iCCP',iccp(data))])]
        original=png(colour=2,raw=b'\0\x80\x80\x80')
        payload=iccp(data)
        chunk=struct.pack('>I',len(payload))+b'iCCP'+payload+struct.pack('>I',zlib.crc32(b'iCCP'+payload)&0xffffffff)
        invalid_images.append(original[:-12]+chunk+original[-12:])
        for image in invalid_images:
            with self.subTest():
                with self.assertRaises(pptx_reader.IncompletePptx):
                    pptx_reader.inspect_pptx(pptx({'ppt/media/image.png':image}),
                                             ocr=lambda *args:'Synthetic visible text')

    def test_real_metadata_parser_reaches_scanner_and_redacted_gate(self):
        data,_ = metadata_deck()
        with tempfile.TemporaryDirectory(prefix='eaa-icc-integration-') as name:
            repo = Path(name)
            def git(*args):
                return subprocess.check_output(['git','-C',name,*args],stderr=subprocess.DEVNULL).decode().strip()
            git('init','-q','-b','main')
            git('config','user.name','Synthetic Fixture')
            git('config','user.email','fixture@example.invalid')
            git('commit','--allow-empty','-qm','Initial fixture')
            base=git('rev-parse','HEAD')
            (repo/'deck.pptx').write_bytes(data)
            git('add','deck.pptx');git('commit','-qm','Add synthetic ICC fixture')
            head=git('rev-parse','HEAD')
            policy={'approved_findings':[],'require_retired_history_guard':True,
                    'retired_commit_sha256':['0'*64]}
            with patch.object(scanner._pptx,'_tesseract_ocr',return_value='Synthetic visible text'):
                result=scanner.scan(name,base,head,policy)
        self.assertCountEqual([f['kind'] for f in result['findings']],
                              ['email-address','device-identifier','unscanned-file'])
        self.assertEqual(gate.payload(result)['conclusion'],'failure')
        for value in ('metadata@example.invalid','123456789','deck.pptx','vcgp'):
            self.assertNotIn(value,json.dumps(result))
            self.assertNotIn(value,json.dumps(gate.payload(result)))


if __name__ == '__main__':
    unittest.main()
