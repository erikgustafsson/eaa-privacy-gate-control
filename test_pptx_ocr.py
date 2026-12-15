"""Real OCR smoke test uses only an image generated from synthetic test text."""
import os
from pathlib import Path
import shutil
import unittest

import pptx_reader
import scanner
from test_pptx_reader import pptx


class RealOcrTests(unittest.TestCase):
    def test_synthetic_image_reaches_existing_privacy_patterns(self):
        if not shutil.which('tesseract'):
            if os.environ.get('EAA_REQUIRE_OCR_TEST') == '1':
                self.fail('Required local OCR dependency is unavailable')
            self.skipTest('Tesseract unavailable locally; required in credential-free CI')
        image = (Path(__file__).parent / 'fixtures/ocr-contact.png').read_bytes()
        segments = pptx_reader.extract_pptx(pptx({'ppt/media/image1.png': image}))
        image_parts = [text for part, text in segments if part == 'ppt/media/image1.png']
        self.assertEqual(len(image_parts), 1)
        text = image_parts[0]
        self.assertIn('scan@example.invalid', text.lower())
        self.assertIn('email-address', scanner.signals(text))


if __name__ == '__main__':
    unittest.main()
