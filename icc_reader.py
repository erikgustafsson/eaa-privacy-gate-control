"""Bounded, read-only PNG iCCP metadata inspection; never print source values.

This is a metadata reader, not a colour renderer or a full ICC conformance
validator. Numeric bit-steganography is outside its scope. Unknown tag/type
pairs always remain unread, including private fields in otherwise familiar
profiles. There are no profile hashes or blanket numeric-type exemptions.

Layouts: PNG section 11.3.2.3; ICC.1:2001-04 (v2) sections 6.1, 6.2,
6.4 and 6.5; ICC.1:2022 (v4) sections 7, 9 and 10. Apple extensions use
ColorSyncDeprecated.h: CMMultiLocalizedUniCodeType, CMParametricCurveType,
CMVideoCardGammaType, CMNativeDisplayInfoType and CMMakeAndModelType.
https://www.w3.org/TR/png/#11iCCP
https://archive.color.org/specification/ICC.1-2001-04.pdf
https://archive.color.org/specifications/ICC.1-2022-05.pdf
"""

import datetime
import math
import struct
import time
import zlib


MAX_PROFILE_BYTES = 1024 * 1024
MAX_COMPRESSED_BYTES = MAX_PROFILE_BYTES + 64 * 1024
MAX_TAGS = 128
MAX_LOCALE_RECORDS = 256
MAX_TEXT_BYTES = 128 * 1024  # UTF-8 bytes returned, including repeated aliases.
_CODES = frozenset({'invalid-icc', 'unsupported-icc', 'resource-limit', 'timeout'})
_XYZ_TAGS = frozenset({b'rXYZ', b'gXYZ', b'bXYZ', b'wtpt', b'bkpt', b'lumi'})
_CURVE_TAGS = frozenset({b'rTRC', b'gTRC', b'bTRC', b'kTRC'})
_APPLE_CURVES = frozenset({b'aarg', b'aagg', b'aabg'})
_DESC_TAGS = frozenset({b'desc', b'dmnd', b'dmdd', b'vued', b'scrd'})
_TEXT_TYPES = frozenset({b'text', b'desc', b'mluc'})
_D50 = struct.pack('>III', 0x0000f6d6, 0x00010000, 0x0000d32d)


class IncompleteIcc(Exception):
    """Only a fixed code may cross the inspection boundary on failure."""

    def __init__(self, code='invalid-icc'):
        self.code = code if code in _CODES else 'invalid-icc'
        super().__init__('ICC inspection incomplete: ' + self.code)


def _fail(code='invalid-icc'):
    raise IncompleteIcc(code) from None


def _check(deadline):
    if time.monotonic() >= deadline:
        _fail('timeout')


def _u16(data, offset):
    return struct.unpack_from('>H', data, offset)[0]


def _u32(data, offset):
    return struct.unpack_from('>I', data, offset)[0]


def _zero(data):
    if any(data):
        _fail()


def _size(data, expected):
    if len(data) != expected:
        _fail()


def _coverage(data, start, spans, *, alignment):
    """Cover every byte, allowing exact aliases and only zero alignment bytes."""
    cursor = start
    for begin, end in sorted(set(spans)):
        if begin < cursor or end < begin or end > len(data):
            _fail()
        gap = begin - cursor
        if gap and (not alignment or gap != (-cursor) % alignment):
            _fail()
        _zero(data[cursor:begin])
        cursor = end
    gap = len(data) - cursor
    if gap and (not alignment or gap != (-cursor) % alignment):
        _fail()
    _zero(data[cursor:])


def _inflate(data, deadline):
    if not data:
        _fail()
    if len(data) > MAX_COMPRESSED_BYTES:
        _fail('resource-limit')
    decoder = zlib.decompressobj()
    output = bytearray()
    for offset in range(0, len(data), 16384):
        _check(deadline)
        chunk = data[offset:offset + 16384]
        output.extend(decoder.decompress(chunk, MAX_PROFILE_BYTES - len(output) + 1))
        if len(output) > MAX_PROFILE_BYTES:
            _fail('resource-limit')
        if decoder.unused_data or decoder.unconsumed_tail:
            _fail()
        if decoder.eof and offset + len(chunk) != len(data):
            _fail()
        _check(deadline)
    if not decoder.eof:
        _fail()
    return bytes(output)


class _Reader:
    def __init__(self, deadline):
        self.deadline = deadline
        self.texts = []
        self.identifiers = []
        self.unread = []
        self.text_bytes = 0
        self.locale_records = 0

    def text(self, location, data, encoding):
        _check(self.deadline)
        # Bound both the input allocation and the actual UTF-8 output. Latin-1,
        # MacRoman and UTF-16 can expand; no lossy decoding is permitted.
        if len(data) > MAX_TEXT_BYTES * 2:
            _fail('resource-limit')
        value = data.decode(encoding, errors='strict')
        if '\ufffe' in value:
            _fail('unsupported-icc')
        self.text_bytes += len(value.encode('utf-8'))
        if self.text_bytes > MAX_TEXT_BYTES:
            _fail('resource-limit')
        self.texts.append((location, value))

    def terminated(self, location, data, encoding, unit=1):
        if len(data) < unit or len(data) % unit or data[-unit:] != b'\0' * unit:
            _fail()
        body = data[:-unit]
        if any(body[i:i + unit] == b'\0' * unit for i in range(0, len(body), unit)):
            _fail()
        self.text(location, body, encoding)

    def header(self, data, colour):
        if len(data) < 132 or _u32(data, 0) != len(data) or data[36:40] != b'acsp':
            _fail()
        major = data[8]
        if major not in (2, 4) or data[9] >> 4 > 4:
            _fail('unsupported-icc')
        if data[9] & 15 > 9:
            _fail()
        _zero(data[10:12])
        _zero(data[84 if major == 2 else 100:128])
        if data[12:16] not in (b'scnr', b'mntr', b'prtr', b'spac', b'nmcl'):
            _fail('unsupported-icc')
        expected = b'GRAY' if colour in (0, 4) else b'RGB '
        if colour not in (0, 2, 3, 4, 6) or data[16:20] != expected:
            _fail()
        if data[20:24] not in (b'XYZ ', b'Lab '):
            _fail('unsupported-icc')
        datetime.datetime(*struct.unpack_from('>6H', data, 24))
        if _u32(data, 44) & 0x0000fffc or _u32(data, 60) & 0xfffffff0:
            _fail()
        if _u32(data, 64) > 3 or data[68:80] != _D50:
            _fail()
        for offset, label in ((4, 'cmm'), (12, 'device-class'), (16, 'colour-space'),
                              (20, 'pcs'), (36, 'signature'), (40, 'platform'),
                              (48, 'manufacturer'), (52, 'model'), (80, 'creator')):
            # Manufacturer/model signatures may be binary vendor identifiers;
            # Latin-1 preserves all four bytes for the caller's text scanner.
            self.text('icc/header/' + label, data[offset:offset + 4], 'latin-1')
        return major

    def desc(self, data, location):
        count = _u32(data, 8)
        if not count or count > len(data) - 90:
            _fail()
        self.terminated(location + '/ascii', data[12:12 + count], 'ascii')
        cursor = 12 + count
        language, units = struct.unpack_from('>II', data, cursor)
        cursor += 8
        end = cursor + units * 2
        if end + 70 != len(data):
            _fail()
        if units:
            self.terminated(location + '/unicode-' + format(language, '08x'),
                            data[cursor:end], 'utf-16-be', 2)
        elif language:
            _fail()
        script, count = struct.unpack_from('>HB', data, end)
        if script:
            _fail('unsupported-icc')
        if count > 67:
            _fail()
        if count:
            self.terminated(location + '/macroman', data[end + 3:end + 3 + count], 'mac_roman')
        _zero(data[end + 3 + count:])

    def mluc(self, data, location):
        count, record_size = struct.unpack_from('>II', data, 8)
        self.locale_records += count
        if self.locale_records > MAX_LOCALE_RECORDS:
            _fail('resource-limit')
        if record_size != 12:
            _fail('unsupported-icc')
        start = 16 + count * record_size
        if start > len(data):
            _fail()
        spans, records = [], []
        for index in range(count):
            _check(self.deadline)
            cursor = 16 + index * 12
            locale = data[cursor:cursor + 4]
            # Retain locale identity safely in the location; no locale is
            # selected or omitted. Country zero means no specific country.
            if (not all(97 <= b <= 122 for b in locale[:2])
                    or (locale[2:] != b'\0\0' and not all(65 <= b <= 90 for b in locale[2:]))):
                _fail()
            size, offset = struct.unpack_from('>II', data, cursor + 4)
            if size % 2 or offset % 2 or offset < start or offset + size > len(data):
                _fail()
            if size:
                spans.append((offset, offset + size))
            records.append((index, locale, offset, size))
        # mluc strings are packed UTF-16, not individually four-byte aligned.
        _coverage(data, start, spans, alignment=0)
        for index, locale, offset, size in records:
            text = data[offset:offset + size]
            if any(text[i:i + 2] == b'\0\0' for i in range(0, size, 2)):
                _fail()
            self.text(location + '/locale-' + locale.hex() + '/record-' + str(index), text, 'utf-16-be')

    def numeric(self, tag, kind, data, location):
        """Return True only for an explicitly supported numeric tag/type pair."""
        if tag in _XYZ_TAGS and kind == b'XYZ ':
            _size(data, 20)
        elif tag in _CURVE_TAGS and kind == b'curv':
            _size(data, 12 + 2 * _u32(data, 8))
        elif tag in _CURVE_TAGS | _APPLE_CURVES and kind == b'para':
            function = _u16(data, 8)
            _zero(data[10:12])
            if function > 4:
                _fail('unsupported-icc')
            _size(data, 12 + 4 * (1, 3, 4, 5, 7)[function])
        elif tag == b'chad' and kind == b'sf32':
            _size(data, 44)
        elif tag == b'vcgt' and kind == b'vcgt':
            discriminator = _u32(data, 8)
            if discriminator == 0:
                channels, count, entry_size = struct.unpack_from('>3H', data, 12)
                self.gamma_table(data, 18, channels, count, entry_size)
            elif discriminator == 1:
                _size(data, 48)
            else:
                _fail('unsupported-icc')
        elif tag == b'ndin' and kind == b'ndin':
            if len(data) < 62 or _u32(data, 8) != len(data) - 8:
                _fail()
            channels, count, entry_size = struct.unpack_from('>3H', data, 56)
            if channels == 0:
                if count or entry_size:
                    _fail()
                _size(data, 62)
            else:
                self.gamma_table(data, 62, channels, count, entry_size)
        elif tag == b'mmod' and kind == b'mmod':
            _size(data, 40)
            _zero(data[24:40])
            self.text(location + '/manufacturer', data[8:12], 'latin-1')
            self.text(location + '/model', data[12:16], 'latin-1')
            serial = _u32(data, 16)
            if serial:
                self.identifiers.append((location + '/serial-number', str(serial)))
        else:
            return False
        return True

    @staticmethod
    def gamma_table(data, start, channels, count, entry_size):
        if channels not in (1, 3) or not count:
            _fail()
        if entry_size not in (1, 2):
            _fail('unsupported-icc')
        _size(data, start + channels * count * entry_size)

    def profile(self, data, colour):
        major = self.header(data, colour)
        count = _u32(data, 128)
        if count > MAX_TAGS:
            _fail('resource-limit')
        table_end = 132 + count * 12
        if table_end > len(data):
            _fail()
        tags, spans, seen = [], [], set()
        for index in range(count):
            _check(self.deadline)
            tag, offset, size = struct.unpack_from('>4sII', data, 132 + index * 12)
            if tag in seen or offset % 4 or offset < table_end or size < 8 or offset + size > len(data):
                _fail()
            seen.add(tag)
            spans.append((offset, offset + size))
            tags.append((tag, offset, size))
        _coverage(data, table_end, spans, alignment=4)
        for tag, offset, size in tags:
            _check(self.deadline)
            item = data[offset:offset + size]
            kind = item[:4]
            _zero(item[4:8])
            location = 'icc/tag-' + tag.hex() + '/type-' + kind.hex()
            supported = False
            if kind in _TEXT_TYPES:
                if kind == b'text':
                    self.terminated(location + '/ascii', item[8:], 'ascii')
                    supported = tag == b'targ' or (tag == b'cprt' and major == 2)
                elif kind == b'desc':
                    self.desc(item, location)
                    supported = tag in _DESC_TAGS and major == 2
                else:
                    self.mluc(item, location)
                    supported = tag == b'dscm' or (major == 4 and tag in (_DESC_TAGS - {b'scrd'}) | {b'cprt'})
            else:
                supported = self.numeric(tag, kind, item, location)
            if not supported:
                self.unread.append((location, 'unsupported-icc-tag'))


def read_iccp(payload: bytes, png_colour_type: int, deadline: float) -> dict:
    """Read an iCCP payload under a monotonic deadline, without external I/O.

    ``texts`` and ``identifiers`` contain source values: callers must scan them
    without logging. ``unread`` always blocks completion. The caller must also
    apply its aggregate decompressed/text budgets across images and profiles.
    All failures are IncompleteIcc with a fixed, non-source-bearing code.
    """
    try:
        if not isinstance(payload, bytes):
            _fail()
        if not isinstance(deadline, (float, int)) or not math.isfinite(deadline):
            _fail()
        _check(deadline)
        if len(payload) > MAX_COMPRESSED_BYTES + 81:
            _fail('resource-limit')
        separator = payload.find(b'\0', 0, 80)
        if not 1 <= separator <= 79 or separator + 2 >= len(payload):
            _fail()
        name = payload[:separator]
        if (name.startswith(b' ') or name.endswith(b' ') or b'  ' in name
                or any(not (32 <= b <= 126 or 161 <= b <= 255) for b in name)):
            _fail()
        if payload[separator + 1] != 0:
            _fail('unsupported-icc')
        profile = _inflate(payload[separator + 2:], deadline)
        reader = _Reader(deadline)
        reader.text('png/profile-name', name, 'latin-1')
        reader.profile(profile, png_colour_type)
        _check(deadline)
        return {'texts': reader.texts, 'identifiers': reader.identifiers,
                'unread': reader.unread, 'decompressed_bytes': len(profile)}
    except IncompleteIcc:
        raise
    except MemoryError:
        _fail('resource-limit')
    except (ValueError, TypeError, IndexError, OverflowError, struct.error, zlib.error):
        _fail()
