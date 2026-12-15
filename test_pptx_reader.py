"""Synthetic package/OCR fixtures only; no external data, OCR model or network."""
import contextlib
import io
import os
import pathlib
import stat
import struct
import subprocess
import sys
import unittest
import warnings
import zipfile
import zlib
from unittest.mock import patch

import pptx_reader as reader


A_NS = 'http://schemas.openxmlformats.org/drawingml/2006/main'
P_NS = 'http://schemas.openxmlformats.org/presentationml/2006/main'
OFFICE_REL = 'http://schemas.openxmlformats.org/officeDocument/2006/relationships/'
BASE_PARTS = {
    '[Content_Types].xml': (
        '<Types xmlns="' + reader.CONTENT_NS + '">'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="png" ContentType="image/png"/>'
        '<Default Extension="jpg" ContentType="image/jpeg"/>'
        '<Default Extension="jpeg" ContentType="image/jpeg"/>'
        '<Override PartName="/ppt/presentation.xml" ContentType="' + reader.MAIN_TYPE + '"/>'
        '</Types>'
    ).encode(),
    '_rels/.rels': (
        '<Relationships xmlns="' + reader.REL_NS + '">'
        '<Relationship Id="rId1" Type="' + OFFICE_REL + 'officeDocument" Target="ppt/presentation.xml"/>'
        '</Relationships>'
    ).encode(),
    'ppt/presentation.xml': ('<p:presentation xmlns:p="' + P_NS + '"/>').encode(),
}


def pptx(extra=None, compression=zipfile.ZIP_STORED):
    parts = dict(BASE_PARTS)
    parts.update(extra or {})
    output = io.BytesIO()
    with zipfile.ZipFile(output, 'w', compression=compression) as archive:
        for name, value in parts.items():
            archive.writestr(name, value)
    return output.getvalue()


def png(width=1, height=1, extra_chunks=(), *, raw=b'\0\x80', depth=8, colour=0, interlace=0, idat_parts=None):
    def chunk(kind, payload):
        return struct.pack('>I', len(payload)) + kind + payload + struct.pack('>I', zlib.crc32(kind + payload) & 0xffffffff)
    header = struct.pack('>IIBBBBB', width, height, depth, colour, 0, 0, interlace)
    if idat_parts is None:
        idat_parts = [zlib.compress(raw)]
    return (reader.PNG_SIGNATURE + chunk(b'IHDR', header)
            + b''.join(chunk(kind, payload) for kind, payload in extra_chunks)
            + b''.join(chunk(b'IDAT', content) for content in idat_parts) + chunk(b'IEND', b''))


def jpeg():
    # A one-pixel, one-component JPEG with DC=0 and an end-of-block AC symbol.
    def segment(marker, payload):
        return b'\xff' + bytes([marker]) + struct.pack('>H', len(payload) + 2) + payload
    counts = b'\x01' + b'\0' * 15
    return (b'\xff\xd8' + segment(0xdb, b'\0' + b'\x01' * 64)
            + segment(0xc0, b'\x08\0\x01\0\x01\x01\x01\x11\0')
            + segment(0xc4, b'\0' + counts + b'\0')
            + segment(0xc4, b'\x10' + counts + b'\0')
            + segment(0xda, b'\x01\x01\0\0\x3f\0') + b'\x3f\xff\xd9')


def relationship(kind, target, external=False):
    return (
        '<Relationships xmlns="' + reader.REL_NS + '">'
        '<Relationship Id="rId1" Type="' + OFFICE_REL + kind + '" Target="' + target + '"'
        + (' TargetMode="External"' if external else '') + '/></Relationships>'
    ).encode()


def insert_zip_bytes(data, position, payload):
    """Keep the central directory index coherent while adding unindexed bytes."""
    directory = struct.unpack_from('<I', data, len(data) - 6)[0]
    result = bytearray(data[:position] + payload + data[position:])
    directory += len(payload)
    struct.pack_into('<I', result, len(result) - 6, directory)
    cursor = directory
    while result[cursor:cursor + 4] == b'PK\x01\x02':
        offset = struct.unpack_from('<I', result, cursor + 42)[0]
        if offset >= position:
            struct.pack_into('<I', result, cursor + 42, offset + len(payload))
        name, extra, comment = struct.unpack_from('<3H', result, cursor + 28)
        cursor += 46 + name + extra + comment
    return result


class PptxReaderTests(unittest.TestCase):
    def assert_incomplete(self, data, code=None, ocr=None):
        with self.assertRaises(reader.IncompletePptx) as caught:
            reader.extract_pptx(data, ocr=ocr)
        if code:
            self.assertEqual(caught.exception.code, code)
        self.assertIn(caught.exception.code, reader._CODES)
        return caught.exception

    def test_slide_paragraphs_join_split_runs_in_shapes_groups_and_tables(self):
        slide = (
            '<p:sld xmlns:p="' + P_NS + '" xmlns:a="' + A_NS + '">'
            '<p:spTree><p:grpSp><p:sp><a:p>\n'
            '<a:r><a:t>fixture@</a:t></a:r>\n'
            '<a:r><a:t>example.invalid</a:t></a:r>\n'
            '</a:p></p:sp></p:grpSp><a:tbl><a:tr><a:tc><a:p>'
            '<a:r><a:t>209913</a:t></a:r><a:r><a:t>99-9999</a:t></a:r>'
            '</a:p></a:tc></a:tr></a:tbl></p:spTree></p:sld>'
        )
        parts = dict(reader.extract_pptx(pptx({'ppt/slides/slide1.xml': slide})))
        lines = parts['ppt/slides/slide1.xml'].splitlines()
        self.assertIn('fixture@example.invalid', lines)
        self.assertIn('20991399-9999', lines)

    def test_notes_comments_properties_attributes_and_relationship_targets(self):
        data = pptx({
            'ppt/notesSlides/notesSlide1.xml': '<notes><text>notes@example.invalid</text></notes>',
            'ppt/comments/comment1.xml': '<comments><text>comment@example.invalid</text></comments>',
            'docProps/core.xml': '<properties><creator>creator@example.invalid</creator></properties>',
            'ppt/slides/slide1.xml': '<slide description="alternative@example.invalid"/>',
            'ppt/slides/_rels/slide1.xml.rels': relationship('hyperlink', 'mailto:link@example.invalid', external=True),
        })
        parts = dict(reader.extract_pptx(data))
        for name, text in (
            ('ppt/notesSlides/notesSlide1.xml', 'notes@example.invalid'),
            ('ppt/comments/comment1.xml', 'comment@example.invalid'),
            ('docProps/core.xml', 'creator@example.invalid'),
            ('ppt/slides/slide1.xml', 'alternative@example.invalid'),
            ('ppt/slides/_rels/slide1.xml.rels', 'mailto:link@example.invalid'),
        ):
            self.assertIn(text, parts[name])

    def test_text_only_does_not_require_ocr(self):
        with patch.object(reader, '_tesseract_ocr', side_effect=AssertionError('OCR must not run')):
            self.assertTrue(reader.extract_pptx(pptx()))

    def test_every_png_jpeg_and_orphan_image_is_ocr_scanned(self):
        calls = []
        images = {'ppt/media/orphan.png': png(), 'docProps/thumbnail.jpeg': jpeg()}
        def ocr(data, image_type, timeout):
            calls.append((data, image_type, timeout))
            return 'synthetic-image@example.invalid'
        parts = dict(reader.extract_pptx(pptx(images), ocr=ocr))
        self.assertEqual({kind for _, kind, _ in calls}, {'png', 'jpeg'})
        self.assertEqual(len(calls), 2)
        self.assertTrue(all(0 < timeout <= reader.OCR_TIMEOUT_SECONDS for _, _, timeout in calls))
        for name in images:
            self.assertEqual(parts[name], 'synthetic-image@example.invalid')

    def test_normal_internal_image_relationship(self):
        data = pptx({
            'ppt/slides/slide1.xml': '<slide/>',
            'ppt/slides/_rels/slide1.xml.rels': relationship('image', '../media/image.png'),
            'ppt/media/image.png': png(),
        })
        self.assertIn(('ppt/media/image.png', 'synthetic OCR'), reader.extract_pptx(data, ocr=lambda *_: 'synthetic OCR'))

    def test_external_image_links_fail_with_or_without_target_mode(self):
        for external in (True, False):
            with self.subTest(external=external):
                data = pptx({
                    'ppt/slides/slide1.xml': '<slide/>',
                    'ppt/slides/_rels/slide1.xml.rels': relationship('image', 'https://example.invalid/image.png', external),
                })
                self.assert_incomplete(data, 'external-image')

    def test_missing_image_part_fails(self):
        data = pptx({
            'ppt/slides/slide1.xml': '<slide/>',
            'ppt/slides/_rels/slide1.xml.rels': relationship('image', '../media/missing.png'),
        })
        self.assert_incomplete(data, 'missing-part')

    def test_unsupported_images_media_objects_and_macros_fail(self):
        for name in ('ppt/media/image.svg', 'ppt/media/image.gif', 'ppt/media/image.wmf',
                     'ppt/media/audio.wav', 'ppt/media/movie.mp4', 'ppt/embeddings/object.xml',
                     'ppt/activeX/control.xml', 'ppt/vbaProject.bin'):
            with self.subTest(name=name):
                self.assert_incomplete(pptx({name: b'<synthetic/>'}), 'unsupported-part')
        macro = BASE_PARTS['[Content_Types].xml'].replace(reader.MAIN_TYPE.encode(), b'application/vnd.ms-powerpoint.presentation.macroEnabled.main+xml')
        self.assert_incomplete(pptx({'[Content_Types].xml': macro}), 'unsupported-content-type')

    def test_unsupported_relationships_fail_even_without_embedded_file(self):
        for kind in ('oleObject', 'package', 'audio', 'video', 'media', 'control', 'vbaProject'):
            with self.subTest(kind=kind):
                data = pptx({
                    'ppt/slides/slide1.xml': '<slide/>',
                    'ppt/slides/_rels/slide1.xml.rels': relationship(kind, 'https://example.invalid/object', True),
                })
                self.assert_incomplete(data, 'unsupported-relationship')

    def test_gif_disguised_as_png_fails(self):
        self.assert_incomplete(pptx({'ppt/media/image.png': b'GIF89a' + b'\0' * 32}), 'invalid-image')

    def test_png_corruption_and_animation_fail(self):
        invalid = bytearray(png())
        invalid[29] ^= 1
        self.assert_incomplete(pptx({'ppt/media/image.png': bytes(invalid)}), 'invalid-image')
        animated = png(extra_chunks=[(b'acTL', struct.pack('>II', 2, 0))])
        self.assert_incomplete(pptx({'ppt/media/image.png': animated}), 'unsupported-image')

    def test_png_idat_trailer_second_stream_and_incomplete_stream_fail_before_ocr(self):
        stream = zlib.compress(b'\0\x80')
        cases = (
            [stream + b'synthetic@example.invalid'],
            [stream, b'synthetic@example.invalid'],
            [stream + zlib.compress(b'synthetic@example.invalid')],
            [stream, zlib.compress(b'synthetic@example.invalid')],
            [stream[:-1]],
        )
        for number, compressed in enumerate(cases):
            with self.subTest(case=number):
                image = png(idat_parts=compressed)
                self.assert_incomplete(pptx({'ppt/media/image.png': image}), 'invalid-image',
                                       ocr=lambda *_: self.fail('Malformed PNG reached OCR'))

    def test_png_one_stream_can_span_multiple_idat_chunks(self):
        stream = zlib.compress(b'\0\x80')
        image = png(idat_parts=[stream[:2], stream[2:5], b'', stream[5:], b''])
        result = reader.extract_pptx(pptx({'ppt/media/image.png': image}), ocr=lambda *_: 'synthetic OCR')
        self.assertIn(('ppt/media/image.png', 'synthetic OCR'), result)

    def test_png_expected_decoded_size_is_enforced_with_bounded_output(self):
        for raw in (b'\0', b'\0\x80\x80', b'\0' * 200_000):
            with self.subTest(size=len(raw)):
                self.assert_incomplete(pptx({'ppt/media/image.png': png(raw=raw)}), 'invalid-image')
        # Four 16-bit RGBA samples plus one filter byte per scanline.
        image = png(2, 2, depth=16, colour=6, raw=b'\0' * 34)
        self.assertEqual(reader._image_dimensions(image, 'png'), 4)
        # One-bit samples use a rounded-up byte count per scanline.
        image = png(9, 2, depth=1, raw=b'\0' * 6)
        self.assertEqual(reader._image_dimensions(image, 'png'), 18)

    def test_png_adam7_expected_decoded_size_includes_each_pass_filter_row(self):
        # 8x8, eight-bit greyscale: 64 sample bytes and 15 filter bytes.
        image = png(8, 8, interlace=1, raw=b'\0' * 79)
        self.assertEqual(reader._image_dimensions(image, 'png'), 64)
        # A 1x1 image contributes only to the first Adam7 pass.
        self.assertEqual(reader._image_dimensions(png(interlace=1), 'png'), 1)
        self.assert_incomplete(pptx({'ppt/media/image.png': png(8, 8, interlace=1, raw=b'\0' * 78)}), 'invalid-image')

    def test_png_decompression_checks_shared_deadline(self):
        with patch.object(reader.time, 'monotonic', side_effect=[0, 2]):
            with self.assertRaises(reader.IncompletePptx) as caught:
                reader._validate_png_stream([zlib.compress(b'\0' * 200_000)], 9999, 20, 8, 0, 0, 1)
        self.assertEqual(caught.exception.code, 'timeout')

    def test_png_text_exif_icc_and_unknown_metadata_fail_closed(self):
        for kind in (b'tEXt', b'zTXt', b'iTXt', b'eXIf', b'iCCP', b'zzZZ'):
            with self.subTest(kind=kind):
                image = png(extra_chunks=[(kind, b'synthetic@example.invalid')])
                expected = 'invalid-icc' if kind == b'iCCP' else 'unsupported-image'
                self.assert_incomplete(pptx({'ppt/media/image.png': image}), expected)

    def test_jpeg_app_and_comment_metadata_before_or_after_scan_fail_closed(self):
        payload = b'synthetic@example.invalid'
        for marker in (0xe1, 0xe2, 0xee, 0xfe):
            segment = b'\xff' + bytes([marker]) + struct.pack('>H', len(payload) + 2) + payload
            for after_scan in (False, True):
                with self.subTest(marker=marker, after_scan=after_scan):
                    image = jpeg()[:-2] + segment + b'\xff\xd9' if after_scan else jpeg()[:2] + segment + jpeg()[2:]
                    self.assert_incomplete(pptx({'ppt/media/image.jpg': image}), 'unsupported-image')

    def test_jpeg_unknown_reserved_and_unsupported_markers_fail_closed(self):
        payload = b'synthetic@example.invalid'
        for marker in (0xf1, 0xc8, 0xcc, 0xdc, 0xde):
            segment = b'\xff' + bytes([marker]) + struct.pack('>H', len(payload) + 2) + payload
            for after_scan in (False, True):
                with self.subTest(marker=marker, after_scan=after_scan):
                    image = jpeg()[:-2] + segment + b'\xff\xd9' if after_scan else jpeg()[:2] + segment + jpeg()[2:]
                    self.assert_incomplete(pptx({'ppt/media/image.jpg': image}), 'unsupported-image')

    def test_standard_jfif_without_thumbnail_is_allowed(self):
        payload = b'JFIF\0\x01\x02\0\0\x01\0\x01\0\0'
        segment = b'\xff\xe0' + struct.pack('>H', len(payload) + 2) + payload
        image = jpeg()[:2] + segment + jpeg()[2:]
        result = reader.extract_pptx(pptx({'ppt/media/image.jpg': image}), ocr=lambda *_: 'synthetic OCR')
        self.assertIn(('ppt/media/image.jpg', 'synthetic OCR'), result)
        thumbnail_payload = payload[:-2] + b'\x01\x01' + b'\0\0\0'
        segment = b'\xff\xe0' + struct.pack('>H', len(thumbnail_payload) + 2) + thumbnail_payload
        self.assert_incomplete(pptx({'ppt/media/image.jpg': jpeg()[:2] + segment + jpeg()[2:]}), 'unsupported-image')

    def test_traversal_absolute_and_backslash_zip_names_fail(self):
        for name in ('../outside.xml', '/absolute.xml', 'ppt/../../outside.xml',
                     'ppt\\outside.xml', 'C:/outside.xml', 'ppt/./outside.xml'):
            with self.subTest(name=name):
                self.assert_incomplete(pptx({name: b'<synthetic/>'}), 'unsafe-entry')

    def test_duplicate_and_case_ambiguous_names_fail(self):
        data = io.BytesIO(pptx())
        with warnings.catch_warnings():
            warnings.simplefilter('ignore', UserWarning)
            with zipfile.ZipFile(data, 'a') as archive:
                archive.writestr('ppt/presentation.xml', BASE_PARTS['ppt/presentation.xml'])
        self.assert_incomplete(data.getvalue(), 'duplicate-entry')
        self.assert_incomplete(pptx({'ppt/PRESENTATION.xml': '<synthetic/>'}), 'duplicate-entry')

    def test_symlink_entry_fails(self):
        data = io.BytesIO(pptx())
        with zipfile.ZipFile(data, 'a') as archive:
            entry = zipfile.ZipInfo('ppt/link.xml')
            entry.create_system = 3
            entry.external_attr = (stat.S_IFLNK | 0o777) << 16
            archive.writestr(entry, '../outside')
        self.assert_incomplete(data.getvalue(), 'unsafe-entry')

    def test_encrypted_flag_and_corrupt_archive_fail(self):
        encrypted = bytearray(pptx())
        central = encrypted.index(b'PK\x01\x02')
        flags = struct.unpack_from('<H', encrypted, central + 8)[0]
        struct.pack_into('<H', encrypted, central + 8, flags | 1)
        self.assert_incomplete(bytes(encrypted), 'encrypted-entry')
        corrupt = bytearray(pptx())
        corrupt[corrupt.index(b'<Types')] ^= 1
        self.assert_incomplete(bytes(corrupt), 'invalid-zip')
        self.assert_incomplete(pptx()[:-12], 'invalid-zip')

    def test_unsupported_zip_compression_and_non_pptx_packages_fail(self):
        self.assert_incomplete(pptx(compression=zipfile.ZIP_BZIP2), 'unsupported-compression')
        self.assert_incomplete(b'synthetic non-zip document', 'invalid-zip')
        output = io.BytesIO()
        with zipfile.ZipFile(output, 'w') as archive:
            archive.writestr('only.xml', '<synthetic/>')
        self.assert_incomplete(output.getvalue(), 'invalid-package')

    def test_zip_trailing_payload_comment_and_inexact_directory_boundary_fail(self):
        self.assert_incomplete(pptx() + b'synthetic@example.invalid', 'invalid-zip')
        self.assert_incomplete(pptx() + pptx(), 'invalid-zip')
        commented = io.BytesIO(pptx())
        with zipfile.ZipFile(commented, 'a') as archive:
            archive.comment = b'synthetic@example.invalid'
        self.assert_incomplete(commented.getvalue(), 'invalid-zip')
        invalid = bytearray(pptx())
        size = struct.unpack_from('<I', invalid, len(invalid) - 10)[0]
        struct.pack_into('<I', invalid, len(invalid) - 10, size + 1)
        self.assert_incomplete(bytes(invalid), 'invalid-zip')

    def test_zip_central_and_local_extra_fields_fail_closed(self):
        payload = b'synthetic@example.invalid'
        extra = struct.pack('<2H', 0xbeef, len(payload)) + payload
        data = io.BytesIO(pptx())
        with zipfile.ZipFile(data, 'a') as archive:
            entry = zipfile.ZipInfo('docProps/custom.xml')
            entry.extra = extra
            archive.writestr(entry, '<synthetic/>')
        self.assert_incomplete(data.getvalue(), 'unsupported-part')
        base = pptx()
        name_size = struct.unpack_from('<H', base, 26)[0]
        local_only = insert_zip_bytes(base, 30 + name_size, extra)
        struct.pack_into('<H', local_only, 28, len(extra))
        self.assert_incomplete(bytes(local_only), 'unsupported-part')

    def test_zip_unindexed_local_entry_and_arbitrary_gaps_fail_closed(self):
        orphan = io.BytesIO()
        with zipfile.ZipFile(orphan, 'w') as archive:
            archive.writestr('orphan.xml', '<synthetic>hidden@example.invalid</synthetic>')
        orphan_data = orphan.getvalue()
        orphan_directory = struct.unpack_from('<I', orphan_data, len(orphan_data) - 6)[0]
        base = pptx()
        directory = struct.unpack_from('<I', base, len(base) - 6)[0]
        for payload in (orphan_data[:orphan_directory], b'synthetic@example.invalid'):
            with self.subTest(payload_kind='entry' if payload.startswith(b'PK') else 'gap'):
                self.assert_incomplete(bytes(insert_zip_bytes(base, directory, payload)), 'invalid-zip')
        first_name_size = struct.unpack_from('<H', base, 26)[0]
        first_compressed_size = struct.unpack_from('<I', base, 18)[0]
        between_entries = 30 + first_name_size + first_compressed_size
        self.assert_incomplete(bytes(insert_zip_bytes(base, between_entries, b'synthetic gap')), 'invalid-zip')

    def test_zip_local_header_mismatch_and_overlapping_index_fail_closed(self):
        base = pptx()
        for field in (6, 8, 14, 18, 22, 30):
            with self.subTest(field=field):
                modified = bytearray(base)
                modified[field] ^= 2
                self.assert_incomplete(bytes(modified), 'invalid-zip')
        modified = bytearray(base)
        directory = struct.unpack_from('<I', modified, len(modified) - 6)[0]
        name, extra, comment = struct.unpack_from('<3H', modified, directory + 28)
        second_entry = directory + 46 + name + extra + comment
        struct.pack_into('<I', modified, second_entry + 42, 0)
        self.assert_incomplete(bytes(modified), 'invalid-zip')

    def test_zip_deflate_stream_cannot_hide_trailing_data(self):
        base = pptx(compression=zipfile.ZIP_DEFLATED)
        name_size = struct.unpack_from('<H', base, 26)[0]
        compressed_size = struct.unpack_from('<I', base, 18)[0]
        payload = b'synthetic@example.invalid'
        modified = insert_zip_bytes(base, 30 + name_size + compressed_size, payload)
        struct.pack_into('<I', modified, 18, compressed_size + len(payload))
        directory = struct.unpack_from('<I', modified, len(modified) - 6)[0]
        struct.pack_into('<I', modified, directory + 20, compressed_size + len(payload))
        self.assert_incomplete(bytes(modified), 'invalid-zip')

    def test_zip_streamed_data_descriptors_are_validated(self):
        class Unseekable(io.BytesIO):
            def seek(self, *args):
                raise OSError('Synthetic unseekable stream')
        data = Unseekable()
        with zipfile.ZipFile(data, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for name, value in BASE_PARTS.items():
                archive.writestr(name, value)
        self.assertTrue(reader.extract_pptx(data.getvalue()))
        corrupted = bytearray(data.getvalue())
        descriptor = corrupted.index(b'PK\x07\x08')
        corrupted[descriptor + 4] ^= 1
        self.assert_incomplete(bytes(corrupted), 'invalid-zip')

    def test_dtd_entities_utf16_and_malformed_xml_fail(self):
        dangerous = b'<!DOCTYPE data [<!ENTITY x "synthetic@example.invalid">]><data>&x;</data>'
        self.assert_incomplete(pptx({'docProps/custom.xml': dangerous}), 'unsafe-xml')
        self.assert_incomplete(pptx({'docProps/custom.xml': '<data/>'.encode('utf-16')}), 'invalid-xml')
        self.assert_incomplete(pptx({'docProps/custom.xml': b'<data>private@example.invalid'}), 'invalid-xml')

    def test_xml_comments_and_processing_instructions_fail_but_declaration_is_allowed(self):
        for xml in ('<root><!-- synthetic@example.invalid --></root>',
                    '<?private synthetic@example.invalid?><root/>',
                    '<root><?private synthetic@example.invalid?></root>'):
            with self.subTest(xml=xml):
                self.assert_incomplete(pptx({'docProps/custom.xml': xml}), 'unsafe-xml')
        result = dict(reader.extract_pptx(pptx({'docProps/custom.xml': '<?xml version="1.0" encoding="UTF-8"?><root>synthetic</root>'})))
        self.assertEqual(result['docProps/custom.xml'], 'synthetic')

    def test_nested_text_run_markup_fails(self):
        self.assert_incomplete(pptx({'ppt/slides/slide1.xml': '<root><p><t>fixture@<t>example.invalid</t></t></p></root>'}), 'invalid-xml')

    def test_input_part_total_entry_and_ratio_limits(self):
        data = pptx()
        for limit, value in (('MAX_INPUT_BYTES', len(data) - 1), ('MAX_PART_BYTES', 16),
                             ('MAX_TOTAL_BYTES', 16), ('MAX_ENTRIES', 2)):
            with self.subTest(limit=limit), patch.object(reader, limit, value):
                self.assert_incomplete(data, 'resource-limit')
        compressed = pptx({'docProps/custom.xml': '<root>' + 'A' * 100_000 + '</root>'}, compression=zipfile.ZIP_DEFLATED)
        self.assert_incomplete(compressed, 'resource-limit')

    def test_xml_depth_element_and_output_limits(self):
        nested = '<x>' * (reader.MAX_XML_DEPTH + 1) + '</x>' * (reader.MAX_XML_DEPTH + 1)
        self.assert_incomplete(pptx({'docProps/custom.xml': nested}), 'resource-limit')
        with patch.object(reader, 'MAX_XML_ELEMENTS', 10):
            self.assert_incomplete(pptx({'docProps/custom.xml': '<root>' + '<x/>' * 11 + '</root>'}), 'resource-limit')
        with patch.object(reader, 'MAX_OUTPUT_BYTES', 1500):
            self.assert_incomplete(pptx({'docProps/custom.xml': '<root>' + 'X' * 2000 + '</root>'}), 'resource-limit')

    def test_xml_element_limit_is_shared_across_parts(self):
        xml = '<root>' + '<child/>' * 5 + '</root>'
        with patch.object(reader, 'MAX_XML_ELEMENTS', 20):
            self.assert_incomplete(pptx({'docProps/one.xml': xml, 'docProps/two.xml': xml}), 'resource-limit')

    def test_image_count_dimension_pixel_and_total_pixel_limits(self):
        two_images = pptx({'ppt/media/one.png': png(), 'ppt/media/two.png': png()})
        with patch.object(reader, 'MAX_IMAGES', 1):
            self.assert_incomplete(two_images, 'resource-limit')
        with patch.object(reader, 'MAX_TOTAL_PIXELS', 1):
            self.assert_incomplete(two_images, 'resource-limit')
        self.assert_incomplete(pptx({'ppt/media/image.png': png(reader.MAX_DIMENSION + 1, 1)}), 'resource-limit')
        with patch.object(reader, 'MAX_PIXELS', 3):
            self.assert_incomplete(pptx({'ppt/media/image.png': png(2, 2)}), 'resource-limit')

    def test_missing_failing_nontext_and_empty_ocr_fail_closed(self):
        data = pptx({'ppt/media/image.png': png()})
        with patch.object(reader.shutil, 'which', return_value=None):
            self.assert_incomplete(data, 'ocr-unavailable')
        for value, code in ((None, 'ocr-failed'), (b'text', 'ocr-failed'), ('', 'ocr-empty'), (' \n\t', 'ocr-empty')):
            with self.subTest(value=value):
                self.assert_incomplete(data, code, ocr=lambda *_, value=value: value)
        def failing(*_):
            raise RuntimeError('private@example.invalid')
        self.assert_incomplete(data, 'ocr-failed', ocr=failing)

    def test_ocr_output_and_total_deadline_limits(self):
        data = pptx({'ppt/media/image.png': png()})
        with patch.object(reader, 'MAX_OCR_BYTES', 4):
            self.assert_incomplete(data, 'ocr-output-limit', ocr=lambda *_: '12345')
        now = [0]
        def slow(*_):
            now[0] = reader.TOTAL_TIMEOUT_SECONDS + 1
            return 'synthetic OCR'
        with patch.object(reader.time, 'monotonic', side_effect=lambda: now[0]):
            self.assert_incomplete(data, 'timeout', ocr=slow)

    def test_errors_and_stdout_do_not_disclose_extracted_content(self):
        value = 'private@example.invalid'
        data = pptx({'docProps/core.xml': '<root>' + value + '</root>', 'ppt/media/image.png': png()})
        def failing(*_):
            raise RuntimeError(value)
        output, errors = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
            failure = self.assert_incomplete(data, 'ocr-failed', ocr=failing)
        self.assertEqual(output.getvalue(), '')
        self.assertEqual(errors.getvalue(), '')
        self.assertNotIn(value, str(failure))
        self.assertEqual(reader.IncompletePptx(value).code, 'unreadable-package')


class LocalOcrProcessTests(unittest.TestCase):
    def run_stub(self, script, timeout=2):
        original_popen = subprocess.Popen
        observed = {}
        def launch(args, **kwargs):
            observed.update(kwargs)
            observed['args'] = args
            self.assertEqual(pathlib.Path(kwargs['cwd'], 'input.png').read_bytes(), png())
            return original_popen([sys.executable, '-c', script], **kwargs)
        with patch.object(reader.shutil, 'which', return_value='/synthetic/tesseract'), \
             patch.object(reader.subprocess, 'Popen', side_effect=launch), \
             patch.dict(os.environ, {'EAA_GATE_PRIVATE_KEY': 'synthetic-key', 'GH_TOKEN': 'synthetic-token', 'TESSDATA_PREFIX': '/untrusted'}):
            result = reader._tesseract_ocr(png(), 'png', timeout)
        return result, observed

    def test_local_ocr_uses_fixed_names_no_shell_and_allowlisted_environment(self):
        text, observed = self.run_stub("print('synthetic@example.invalid')")
        self.assertEqual(text.strip(), 'synthetic@example.invalid')
        self.assertEqual(observed['args'], ['/synthetic/tesseract', 'input.png', 'stdout', '-l', 'eng+swe'])
        self.assertFalse(observed['shell'])
        self.assertEqual(set(observed['env']), {'PATH', 'LANG', 'LC_ALL', 'OMP_THREAD_LIMIT', 'TMPDIR'})
        self.assertEqual(observed['stdin'], subprocess.DEVNULL)
        self.assertEqual(observed['stderr'], subprocess.DEVNULL)
        self.assertFalse(pathlib.Path(observed['cwd']).exists())

    def test_local_ocr_nonzero_and_invalid_utf8_fail(self):
        for script in ("import sys; print('private@example.invalid', file=sys.stderr); sys.exit(1)",
                       "import sys; sys.stdout.buffer.write(b'\\xff')"):
            with self.subTest(script=script), self.assertRaises(reader.IncompletePptx) as caught:
                self.run_stub(script)
            self.assertEqual(caught.exception.code, 'ocr-failed')
            self.assertNotIn('private@example.invalid', str(caught.exception))

    def test_local_ocr_timeout_and_streaming_output_limit(self):
        with self.assertRaises(reader.IncompletePptx) as caught:
            self.run_stub('import time; time.sleep(2)', timeout=0.05)
        self.assertEqual(caught.exception.code, 'timeout')
        with patch.object(reader, 'MAX_OCR_BYTES', 4), self.assertRaises(reader.IncompletePptx) as caught:
            self.run_stub("print('12345')")
        self.assertEqual(caught.exception.code, 'ocr-output-limit')


if __name__ == '__main__':
    unittest.main()
