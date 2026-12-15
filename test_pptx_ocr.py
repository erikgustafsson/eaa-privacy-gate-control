"""Real OCR smoke test uses only an image generated from synthetic test text."""
import os
from pathlib import Path
import shutil
import struct
import unittest
import zlib

import pptx_reader
import scanner
from test_pptx_reader import pptx
from test_icc_reader import profile, iccp, desc, mmod


class RealOcrTests(unittest.TestCase):
    def setUp(self):
        if not shutil.which('tesseract'):
            if os.environ.get('EAA_REQUIRE_OCR_TEST') == '1':
                self.fail('Required local OCR dependency is unavailable')
            self.skipTest('Tesseract unavailable locally; required in credential-free CI')

    def test_synthetic_image_reaches_existing_privacy_patterns(self):
        image = (Path(__file__).parent / 'fixtures/ocr-contact.png').read_bytes()
        segments = pptx_reader.extract_pptx(pptx({'ppt/media/image1.png': image}))
        image_parts = [text for part, text in segments if part == 'ppt/media/image1.png']
        self.assertEqual(len(image_parts), 1)
        text = image_parts[0]
        self.assertIn('scan@example.invalid', text.lower())
        self.assertIn('email-address', scanner.signals(text))

    def test_real_ocr_with_metadata_still_requires_unread_and_identifier_review(self):
        # Only the synthetic fixture is composed here; no source presentation
        # or original image is changed or included in this repository.
        image=(Path(__file__).parent/'fixtures/ocr-contact.png').read_bytes()
        tags=[(b'desc',desc('Contact: metadata@example.invalid')),
              (b'mmod',mmod(serial=123456789)),
              (b'vcgp',b'vcgp'+b'\0'*4+b'\1'+b'\0'*47)]
        payload=iccp(profile(tags))
        icc=struct.pack('>I',len(payload))+b'iCCP'+payload+struct.pack('>I',zlib.crc32(b'iCCP'+payload)&0xffffffff)
        composed=image[:8];offset=8
        while offset<len(image):
            size=struct.unpack_from('>I',image,offset)[0];end=offset+12+size
            kind=image[offset+4:offset+8]
            if kind!=b'sRGB':composed+=image[offset:end]
            if kind==b'IHDR':composed+=icc
            offset=end
        report=pptx_reader.inspect_pptx(pptx({'ppt/media/image1.png':composed}))
        visible=[t for p,t in report['segments'] if p=='ppt/media/image1.png']
        self.assertEqual(len(visible),1)
        self.assertIn('scan@example.invalid',visible[0].lower())
        self.assertIn('metadata@example.invalid','\n'.join(t for _,t in report['segments']))
        self.assertEqual(len(report['identifiers']),1)
        self.assertEqual([c for _,c in report['unread']],['unsupported-icc-tag'])


if __name__ == '__main__':
    unittest.main()
