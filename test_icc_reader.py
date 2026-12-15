"""Synthetic ICC fixtures only. No real profile, document, or external service."""

import contextlib
import io
import struct
import time
import unittest
import zlib
from unittest.mock import patch

import icc_reader as reader


def typed(signature, payload=b''):
    return signature + b'\0' * 4 + payload


def profile(tags=(), *, major=2, colour=b'RGB ', aliases=None):
    """Build a synthetic profile; aliases map additional tags to existing tags."""
    aliases = aliases or {}
    header = bytearray(128)
    header[4:8] = b'FICT'
    header[8:12] = bytes([major, 0x10, 0, 0])
    header[12:24] = b'mntr' + colour + b'XYZ '
    header[24:36] = struct.pack('>6H', 2025, 1, 2, 3, 4, 5)
    header[36:44] = b'acspAPPL'
    header[48:56] = b'FICTMODL'
    header[68:80] = struct.pack('>III', 0xf6d6, 0x10000, 0xd32d)
    header[80:84] = b'FICT'
    count = len(tags) + len(aliases)
    start = 132 + count * 12
    entries, spans, payload = [], {}, bytearray()
    for tag, data in tags:
        spans[tag] = (start + len(payload), len(data))
        entries.append(struct.pack('>4sII', tag, *spans[tag]))
        payload.extend(data)
        payload.extend(b'\0' * (-len(payload) % 4))
    for tag, target in aliases.items():
        entries.append(struct.pack('>4sII', tag, *spans[target]))
    result = header + struct.pack('>I', count) + b''.join(entries) + payload
    struct.pack_into('>I', result, 0, len(result))
    return bytes(result)


def iccp(data=None, *, name=b'Fixture profile', method=0):
    return name + b'\0' + bytes([method]) + zlib.compress(profile() if data is None else data)


def text(value='Fixture text'):
    data = value.encode('ascii') if isinstance(value, str) else value
    return typed(b'text', data + b'\0')


def desc(ascii_text='Fixture description', unicode_text=None, mac_text=None, *, language=0, script=0):
    ascii_data = ascii_text.encode('ascii') + b'\0'
    unicode_data = b'' if unicode_text is None else unicode_text.encode('utf-16-be') + b'\0\0'
    mac_data = b'' if mac_text is None else mac_text.encode('mac_roman') + b'\0'
    return (typed(b'desc', struct.pack('>I', len(ascii_data)) + ascii_data)
            + struct.pack('>II', language, len(unicode_data) // 2) + unicode_data
            + struct.pack('>HB', script, len(mac_data)) + mac_data.ljust(67, b'\0'))


def mluc(records=((b'enUS', 'Fixture description'),)):
    entries, payload = [], bytearray()
    start = 16 + 12 * len(records)
    for locale, value in records:
        data = value.encode('utf-16-be')
        entries.append(locale + struct.pack('>II', len(data), start + len(payload)))
        payload.extend(data)
    return typed(b'mluc', struct.pack('>II', len(records), 12) + b''.join(entries) + payload)


def mmod(serial=0):
    return typed(b'mmod', b'FICTMDL1' + struct.pack('>II', serial, 0) + b'\0' * 16)


def para(function=0):
    parameters = (1, 3, 4, 5, 7)[function]
    return typed(b'para', struct.pack('>HH', function, 0) + struct.pack('>i', 65536) * parameters)


def ndin(channels=0, count=0, entry_size=0):
    table = b'\0' * (channels * count * entry_size)
    return typed(b'ndin', struct.pack('>I', 54 + len(table)) + b'\0' * 44
                 + struct.pack('>3H', channels, count, entry_size) + table)


class IccReaderTests(unittest.TestCase):
    def read(self, data=None, *, tags=(), major=2, colour=2, name=b'Fixture profile'):
        if data is None:
            data = profile(tags, major=major, colour=b'GRAY' if colour in (0, 4) else b'RGB ')
        return reader.read_iccp(iccp(data, name=name), colour, time.monotonic() + 5)

    def incomplete(self, payload, code='invalid-icc', *, colour=2, deadline=None):
        with self.assertRaises(reader.IncompleteIcc) as caught:
            reader.read_iccp(payload, colour, time.monotonic() + 5 if deadline is None else deadline)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(str(caught.exception), 'ICC inspection incomplete: ' + code)
        return caught.exception

    def test_keyword_and_all_identifying_header_signatures_are_returned(self):
        result = self.read(name=b'Caf\xe9 profile')
        fields = dict(result['texts'])
        self.assertEqual(fields['png/profile-name'], 'Café profile')
        self.assertEqual(set(fields), {'png/profile-name'} | {
            'icc/header/' + name for name in ('cmm', 'device-class', 'colour-space', 'pcs',
                                              'signature', 'platform', 'manufacturer', 'model', 'creator')})
        self.assertEqual(fields['icc/header/manufacturer'], 'FICT')
        self.assertEqual(result['decompressed_bytes'], len(profile()))
        self.assertEqual(result['unread'], [])

    def test_all_legacy_desc_representations_and_copyright_are_retained(self):
        result = self.read(tags=[(b'desc', desc('ASCII fixture@example.invalid',
                                             'Unicode Åsa 😀', 'MacRoman Åsa', language=12)),
                                 (b'cprt', text('Copyright fixture'))])
        values = [value for _, value in result['texts']]
        for expected in ('ASCII fixture@example.invalid', 'Unicode Åsa 😀', 'MacRoman Åsa', 'Copyright fixture'):
            self.assertIn(expected, values)
        self.assertTrue(any('/unicode-0000000c' in location for location, _ in result['texts']))
        self.assertEqual(result['unread'], [])

    def test_every_v4_locale_is_read_including_repeated_locale_and_empty_string(self):
        result = self.read(major=4, tags=[(b'desc', mluc([
            (b'enUS', 'First fixture'), (b'svSE', 'Andra åäö'), (b'jaJP', '第三'),
            (b'enUS', 'fixture@example.invalid'), (b'en\0\0', '')]))])
        localized = [(loc, value) for loc, value in result['texts'] if '/locale-' in loc]
        self.assertEqual([value for _, value in localized],
                         ['First fixture', 'Andra åäö', '第三', 'fixture@example.invalid', ''])
        self.assertEqual(len({loc for loc, _ in localized}), 5)
        self.assertEqual(result['unread'], [])

    def test_apple_dscm_is_read_in_v2(self):
        result = self.read(tags=[(b'dscm', mluc([(b'enUS', 'A'), (b'svSE', 'B')]))])
        self.assertEqual(len([v for p, v in result['texts'] if '/locale-' in p]), 2)
        self.assertEqual(result['unread'], [])

    def test_mluc_exact_string_aliases_are_read_for_each_locale(self):
        payload = bytearray(mluc([(b'enUS', 'same'), (b'enGB', 'same')]))
        struct.pack_into('>I', payload, 36, 40)
        payload = payload[:-8]
        result = self.read(tags=[(b'dscm', bytes(payload))])
        self.assertEqual([v for p, v in result['texts'] if '/locale-' in p], ['same', 'same'])

    def test_tag_exact_aliases_are_allowed_and_text_is_not_dropped(self):
        data = profile([(b'dmnd', desc('fixture@example.invalid'))], aliases={b'dmdd': b'dmnd'})
        result = self.read(data)
        self.assertEqual(sum(v == 'fixture@example.invalid' for _, v in result['texts']), 2)
        self.assertEqual(result['unread'], [])

    def test_serial_is_a_separate_identifier_even_when_no_text_matches(self):
        result = self.read(tags=[(b'mmod', mmod(123456))])
        self.assertEqual(result['identifiers'], [('icc/tag-6d6d6f64/type-6d6d6f64/serial-number', '123456')])
        self.assertEqual(self.read(tags=[(b'mmod', mmod())])['identifiers'], [])
        self.assertEqual(result['unread'], [])

    def test_known_text_serial_and_private_vcgp_are_reported_together(self):
        result = self.read(tags=[(b'desc', desc('fixture@example.invalid')),
                                 (b'dscm', mluc([(b'enUS', 'First'), (b'svSE', 'Andra')])),
                                 (b'mmod', mmod(123456)),
                                 (b'vcgp', typed(b'vcgp', b'\0' * 48))])
        self.assertIn('fixture@example.invalid', [v for _, v in result['texts']])
        self.assertEqual([v for p, v in result['texts'] if '/locale-' in p], ['First', 'Andra'])
        self.assertEqual(len(result['identifiers']), 1)
        self.assertEqual(result['unread'], [('icc/tag-76636770/type-76636770', 'unsupported-icc-tag')])

    def test_documented_numeric_tag_pairs_and_apple_aliases(self):
        tags = [(tag, typed(b'XYZ ', b'\0' * 12)) for tag in reader._XYZ_TAGS]
        tags += [(b'rTRC', typed(b'curv', struct.pack('>I', 3) + b'\0' * 6)),
                 (b'aarg', para(3)), (b'chad', typed(b'sf32', b'\0' * 36)),
                 (b'vcgt', typed(b'vcgt', struct.pack('>I', 1) + b'\0' * 36)),
                 (b'ndin', ndin())]
        data = profile(tags, aliases={b'gTRC': b'rTRC', b'bTRC': b'rTRC', b'aabg': b'aarg', b'aagg': b'aarg'})
        self.assertEqual(self.read(data)['unread'], [])
        for function in range(5):
            with self.subTest(function=function):
                self.assertEqual(self.read(tags=[(b'kTRC', para(function))], major=4)['unread'], [])

    def test_gamma_tables_for_one_or_three_channels_and_supported_entry_sizes(self):
        for channels in (1, 3):
            for entry_size in (1, 2):
                table = typed(b'vcgt', struct.pack('>I3H', 0, channels, 4, entry_size)
                              + b'\0' * (channels * 4 * entry_size))
                result = self.read(tags=[(b'vcgt', table), (b'ndin', ndin(channels, 4, entry_size))])
                self.assertEqual(result['unread'], [])

    def test_unknown_vcgp_and_unknown_numeric_tags_are_always_unread(self):
        for tag, payload in [(b'vcgp', typed(b'vcgp', b'\0' * 48)),
                             (b'priv', typed(b'XYZ ', b'\0' * 12)),
                             (b'rXYZ', typed(b'priv', b'\0' * 12))]:
            with self.subTest(tag=tag):
                result = self.read(tags=[(tag, payload)])
                self.assertEqual(result['unread'], [
                    ('icc/tag-' + tag.hex() + '/type-' + payload[:4].hex(), 'unsupported-icc-tag')])

    def test_unknown_text_tags_are_scanned_but_remain_unread(self):
        result = self.read(tags=[(b'priv', text('fixture@example.invalid'))])
        self.assertIn('fixture@example.invalid', [v for _, v in result['texts']])
        self.assertEqual(len(result['unread']), 1)

    def test_known_numeric_tag_cannot_be_relabelled_as_text_and_considered_complete(self):
        result = self.read(tags=[(b'rXYZ', text('fixture@example.invalid'))])
        self.assertTrue(result['unread'])
        self.assertIn('fixture@example.invalid', [v for _, v in result['texts']])

    def test_all_png_colour_types_match_the_profile_space(self):
        for colour in (0, 2, 3, 4, 6):
            self.assertEqual(self.read(colour=colour)['unread'], [])
        self.incomplete(iccp(profile()), colour=0)
        self.incomplete(iccp(profile(colour=b'GRAY')), colour=2)
        self.incomplete(iccp(profile()), colour=1)

    def test_png_name_constraints_and_unknown_compression(self):
        for name in (b'', b'x' * 80, b' leading', b'trailing ', b'double  space', b'\x1f', b'\x7f', b'\xa0'):
            with self.subTest(name=name):
                self.incomplete(iccp(name=name))
        self.assertFalse(self.read(name=b'x' * 79)['unread'])
        self.incomplete(iccp(method=1), 'unsupported-icc')
        self.incomplete(b'name\0\0')

    def test_zlib_stream_is_exact_and_checked_even_after_complete_profile(self):
        valid = iccp()
        for payload in (valid[:-1], valid + b'junk', valid + zlib.compress(b'another stream'),
                        b'name\0\0garbage', valid[:-2] + b'xx'):
            self.incomplete(payload)

    def test_zlib_bomb_and_compressed_input_limits(self):
        self.incomplete(iccp(b'\0' * (reader.MAX_PROFILE_BYTES + 1)), 'resource-limit')
        self.incomplete(b'x\0\0' + b'x' * (reader.MAX_COMPRESSED_BYTES + 1), 'resource-limit')

    def test_invalid_header_fields_and_nonzero_reserved_bytes(self):
        for offset, value in [(0, struct.pack('>I', 131)), (10, b'\x01'), (36, b'bad!'),
                              (24, b'\0\0'), (26, b'\0\x0d'), (44, b'\0\0\0\x04'),
                              (60, b'\0\0\0\x10'), (64, b'\0\0\0\x04'),
                              (68, b'\0\0\0\0'), (84, b'\x01'), (127, b'\x01')]:
            with self.subTest(offset=offset):
                data = bytearray(profile())
                data[offset:offset + len(value)] = value
                self.incomplete(iccp(bytes(data)))

    def test_supported_versions_and_reserved_v4_header(self):
        data = bytearray(profile(major=4))
        data[84:100] = b'\x12' * 16  # optional v4 profile ID, not text
        self.assertFalse(self.read(bytes(data))['unread'])
        data[100] = 1
        self.incomplete(iccp(bytes(data)))
        for major in (1, 3, 5):
            self.incomplete(iccp(profile(major=major)), 'unsupported-icc')
        data = bytearray(profile())
        data[9] = 0x50
        self.incomplete(iccp(bytes(data)), 'unsupported-icc')

    def test_invalid_tag_table_bounds_duplicate_signatures_and_header_overlap(self):
        base = profile([(b'cprt', text('one')), (b'desc', desc('two'))])
        for offset, value in [(128, struct.pack('>I', 10)), (144, b'cprt'),
                              (136, struct.pack('>I', 128)), (136, struct.pack('>I', 159)),
                              (140, struct.pack('>I', 7)), (140, struct.pack('>I', 999999))]:
            with self.subTest(offset=offset, value=value):
                data = bytearray(base)
                data[offset:offset + len(value)] = value
                self.incomplete(iccp(bytes(data)))

    def test_tag_count_limit_applies_before_table_allocation(self):
        data = bytearray(profile())
        struct.pack_into('>I', data, 128, reader.MAX_TAGS + 1)
        self.incomplete(iccp(bytes(data)), 'resource-limit')

    def test_partial_tag_overlap_is_rejected(self):
        data = bytearray(profile([(b'rXYZ', typed(b'XYZ ', b'\0' * 12)),
                                  (b'gXYZ', typed(b'XYZ ', b'\0' * 12))]))
        first = struct.unpack_from('>I', data, 136)[0]
        struct.pack_into('>I', data, 148, first + 4)
        self.incomplete(iccp(bytes(data)))

    def test_unindexed_gap_and_trailing_payload_are_rejected(self):
        base = bytearray(profile([(b'cprt', text('hello'))]))
        offset = struct.unpack_from('>I', base, 136)[0]
        gap = base[:offset] + b'\0' * 4 + base[offset:]
        struct.pack_into('>I', gap, 136, offset + 4)
        struct.pack_into('>I', gap, 0, len(gap))
        self.incomplete(iccp(bytes(gap)))
        for trailer in (b'\0' * 4, b'fixture@example.invalid'):
            data = base + trailer
            struct.pack_into('>I', data, 0, len(data))
            self.incomplete(iccp(bytes(data)))

    def test_only_required_zero_alignment_is_allowed(self):
        base = bytearray(profile([(b'cprt', text('ab'))]))  # tag size 11, one pad byte
        self.assertEqual(self.read(bytes(base))['unread'], [])
        base[-1] = 1
        self.incomplete(iccp(bytes(base)))
        base = bytearray(profile([(b'cprt', text('ab'))]))[:-1]
        struct.pack_into('>I', base, 0, len(base))
        self.assertEqual(self.read(bytes(base))['unread'], [])  # final pad is optional

    def test_tag_reserved_fields_are_checked_even_for_unknown_types(self):
        for tag in (b'cprt', b'priv'):
            item = bytearray(text('Fixture'))
            item[4] = 1
            self.incomplete(iccp(profile([(tag, bytes(item))])))

    def test_numeric_lengths_and_reserved_fields_cannot_hide_a_trailer(self):
        pairs = [(b'rXYZ', typed(b'XYZ ', b'\0' * 12)),
                 (b'rTRC', typed(b'curv', struct.pack('>I', 1) + b'\1\0')),
                 (b'aarg', para(3)), (b'chad', typed(b'sf32', b'\0' * 36)),
                 (b'vcgt', typed(b'vcgt', struct.pack('>I', 1) + b'\0' * 36)),
                 (b'ndin', ndin()), (b'mmod', mmod())]
        for tag, item in pairs:
            for changed in (item[:-1], item + b'\0'):
                with self.subTest(tag=tag, size=len(changed)):
                    self.incomplete(iccp(profile([(tag, changed)])))
        item = bytearray(para())
        item[10] = 1
        self.incomplete(iccp(profile([(b'aarg', bytes(item))])))
        item = bytearray(mmod())
        item[24] = 1
        self.incomplete(iccp(profile([(b'mmod', bytes(item))])))

    def test_unknown_numeric_discriminators_and_unsupported_table_widths(self):
        self.incomplete(iccp(profile([(b'vcgt', typed(b'vcgt', struct.pack('>I', 2)))])), 'unsupported-icc')
        self.incomplete(iccp(profile([(b'aarg', typed(b'para', struct.pack('>HH', 5, 0)))])), 'unsupported-icc')
        item = typed(b'vcgt', struct.pack('>I3H', 0, 1, 1, 3) + b'\0' * 3)
        self.incomplete(iccp(profile([(b'vcgt', item)])), 'unsupported-icc')
        self.incomplete(iccp(profile([(b'ndin', ndin(0, 1, 0))])))
        self.incomplete(iccp(profile([(b'ndin', ndin(2, 1, 1))])))

    def test_text_must_be_ascii_and_have_one_terminal_null(self):
        for item in (typed(b'text', b'not terminated'), typed(b'text', b'a\0hidden\0'), text(b'\xff'),
                     typed(b'text', b'')):
            self.incomplete(iccp(profile([(b'cprt', item)])))

    def test_desc_validates_counts_all_terminators_and_unused_mac_storage(self):
        base = desc('ASCII', 'Unicode', 'Mac')
        ascii_end = 12 + len('ASCII') + 1
        unicode_end = ascii_end + 8 + (len('Unicode') + 1) * 2
        for offset, value in [(8, struct.pack('>I', 0)), (8, struct.pack('>I', 99999)),
                              (ascii_end - 1, b'X'), (unicode_end - 2, b'\0X'),
                              (unicode_end + 2, b'\x44'), (unicode_end + 3 + 3, b'X'),
                              (len(base) - 1, b'X')]:
            with self.subTest(offset=offset):
                item = bytearray(base)
                item[offset:offset + len(value)] = value
                self.incomplete(iccp(profile([(b'desc', bytes(item))])))
        self.incomplete(iccp(profile([(b'desc', desc(mac_text='Mac', script=1))])), 'unsupported-icc')

    def test_desc_rejects_malformed_utf16_and_wrong_endianness(self):
        item = bytearray(desc('A', 'B'))
        start = 12 + 2 + 8
        item[start:start + 2] = b'\xd8\0'
        self.incomplete(iccp(profile([(b'desc', bytes(item))])))
        item[start:start + 2] = b'\xff\xfe'
        self.incomplete(iccp(profile([(b'desc', bytes(item))])), 'unsupported-icc')

    def test_mluc_record_and_text_limits_are_aggregate_across_tags(self):
        self.incomplete(iccp(profile([(b'dscm', mluc([(b'enUS', '')] * (reader.MAX_LOCALE_RECORDS + 1)))])),
                        'resource-limit')
        item = mluc([(b'enUS', '')] * (reader.MAX_LOCALE_RECORDS // 2 + 1))
        self.incomplete(iccp(profile([(b'desc', item), (b'cprt', item)], major=4)), 'resource-limit')
        self.incomplete(iccp(profile([(b'cprt', text('a' * reader.MAX_TEXT_BYTES))])), 'resource-limit')
        wide = '€' * (reader.MAX_TEXT_BYTES // 3)
        self.incomplete(iccp(profile([(b'dscm', mluc([(b'enUS', wide)]))])), 'resource-limit')

    def test_locale_boundary_and_alias_expansion_budget(self):
        result = self.read(tags=[(b'dscm', mluc([(b'enUS', '')] * reader.MAX_LOCALE_RECORDS))])
        self.assertEqual(sum('/locale-' in location for location, _ in result['texts']),
                         reader.MAX_LOCALE_RECORDS)
        item = desc('x' * (reader.MAX_TEXT_BYTES // 2))
        data = profile([(b'dmnd', item)], aliases={b'dmdd': b'dmnd'})
        self.incomplete(iccp(data), 'resource-limit')

    def test_mluc_truncated_records_lengths_locales_and_encoding(self):
        base = mluc([(b'enUS', 'hello')])
        for offset, value, code in [(12, struct.pack('>I', 16), 'unsupported-icc'),
                                    (16, b'xx1!', 'invalid-icc'),
                                    (20, struct.pack('>I', 9), 'invalid-icc'),
                                    (24, struct.pack('>I', 20), 'invalid-icc'),
                                    (24, struct.pack('>I', 29), 'invalid-icc'),
                                    (28, b'\xd8\0', 'invalid-icc'), (28, b'\0\0', 'invalid-icc')]:
            with self.subTest(offset=offset, value=value):
                item = bytearray(base)
                item[offset:offset + len(value)] = value
                self.incomplete(iccp(profile([(b'dscm', bytes(item))])), code)

    def test_mluc_partial_overlap_gaps_and_unindexed_trailers(self):
        base = mluc([(b'enUS', 'abc'), (b'svSE', 'def')])
        for offset in (42, 48):
            item = bytearray(base)
            struct.pack_into('>I', item, 36, offset)
            self.incomplete(iccp(profile([(b'dscm', bytes(item))])))
        self.incomplete(iccp(profile([(b'dscm', base + b'\0\0')])))

    def test_deadlines_checked_at_entry_and_during_decompression(self):
        self.incomplete(iccp(), 'timeout', deadline=time.monotonic() - 1)
        with patch.object(reader.time, 'monotonic', side_effect=[0, 0, 2]):
            self.incomplete(iccp(), 'timeout', deadline=1)
        for deadline in (float('nan'), float('inf'), 'tomorrow'):
            self.incomplete(iccp(), deadline=deadline)

    def test_failures_and_safe_locations_do_not_disclose_values(self):
        secret = b'fixture@example.invalid'
        output = io.StringIO()
        with contextlib.redirect_stdout(output), contextlib.redirect_stderr(output):
            caught = self.incomplete(iccp(profile([(b'cprt', typed(b'text', secret + b'\xff\0'))])))
            result = self.read(tags=[(b'\xff\x01\0@', text(secret))])
        self.assertEqual(output.getvalue(), '')
        self.assertNotIn(secret.decode(), str(caught))
        self.assertNotIn(secret.decode(), repr(caught))
        self.assertEqual(result['unread'][0][0], 'icc/tag-ff010040/type-74657874')
        self.assertEqual(str(reader.IncompleteIcc(secret.decode())), 'ICC inspection incomplete: invalid-icc')


if __name__ == '__main__':
    unittest.main()
