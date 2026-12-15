"""Bounded, local-only PPTX text/image inspection. Never print document content."""
import io
import importlib.util
import os
import pathlib
import posixpath
import re
import selectors
import shutil
import stat
import struct
import subprocess
import tempfile
import time
import unicodedata
import urllib.parse
import xml.etree.ElementTree as ET
import zipfile
import zlib


MAX_INPUT_BYTES = 2_000_000
MAX_ENTRIES = 1000
MAX_PART_BYTES = 4 * 1024 * 1024
MAX_TOTAL_BYTES = 32 * 1024 * 1024
MAX_COMPRESSION_RATIO = 200
MAX_XML_ELEMENTS = 100_000
MAX_XML_DEPTH = 128
MAX_IMAGES = 64
MAX_DIMENSION = 12_000
MAX_PIXELS = 16_000_000
MAX_TOTAL_PIXELS = 64_000_000
MAX_OUTPUT_BYTES = 2 * 1024 * 1024
MAX_OCR_BYTES = 512 * 1024
MAX_TOTAL_ICC_BYTES = 4 * 1024 * 1024
OCR_TIMEOUT_SECONDS = 20
TOTAL_TIMEOUT_SECONDS = 60
SAFE_PATH = '/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin'
CONTENT_NS = 'http://schemas.openxmlformats.org/package/2006/content-types'
REL_NS = 'http://schemas.openxmlformats.org/package/2006/relationships'
MAIN_TYPE = 'application/vnd.openxmlformats-officedocument.presentationml.presentation.main+xml'
PNG_SIGNATURE = b'\x89PNG\r\n\x1a\n'
_CODES = frozenset({
    'invalid-zip', 'unsafe-entry', 'duplicate-entry', 'encrypted-entry',
    'unsupported-compression', 'resource-limit', 'invalid-package',
    'unsupported-part', 'invalid-xml', 'unsafe-xml', 'unsupported-content-type',
    'unsupported-relationship', 'external-image', 'missing-part',
    'invalid-image', 'unsupported-image', 'ocr-unavailable', 'ocr-failed',
    'ocr-output-limit', 'ocr-empty', 'timeout', 'unreadable-package',
    'invalid-icc', 'unsupported-icc', 'unsupported-icc-tag',
})

# Resolve only the helper next to this pinned controller, including under -I.
_icc_spec = importlib.util.spec_from_file_location('trusted_icc_reader', pathlib.Path(__file__).with_name('icc_reader.py'))
_icc = importlib.util.module_from_spec(_icc_spec)
_icc_spec.loader.exec_module(_icc)


class IncompletePptx(Exception):
    """Only a fixed code may cross the extraction boundary on failure."""
    def __init__(self, code='unreadable-package'):
        self.code = code if code in _CODES else 'unreadable-package'
        super().__init__('PPTX inspection incomplete: ' + self.code)


def _fail(code):
    raise IncompletePptx(code) from None


def _deadline_check(deadline):
    if time.monotonic() >= deadline:
        _fail('timeout')


def _safe_name(name):
    if (not name or len(name) > 512 or name.startswith('/') or '\\' in name
            or ':' in name or any(ord(char) < 32 or ord(char) == 127 for char in name)
            or any(part in ('', '.', '..') for part in name.rstrip('/').split('/'))):
        _fail('unsafe-entry')
    return unicodedata.normalize('NFC', name.rstrip('/')).casefold()


def _zip_layout(data, entries, directory_start):
    """Every byte before the central directory belongs to a validated entry."""
    cursor, spans = 0, {}
    for entry in sorted(entries, key=lambda item: item.header_offset):
        offset = entry.header_offset
        if offset != cursor or offset + 30 > directory_start or data[offset:offset + 4] != b'PK\x03\x04':
            _fail('invalid-zip')
        version, flags, method, _, _, crc, compressed, expanded, name_size, extra_size = struct.unpack_from('<5H3I2H', data, offset + 4)
        if entry.flag_bits & (1 | 0x40):
            _fail('encrypted-entry')
        if entry.extra or extra_size:
            _fail('unsupported-part')
        if (flags != entry.flag_bits or method != entry.compress_type or version != entry.extract_version
                or flags & ~(2 | 4 | 8 | 0x800)):
            _fail('invalid-zip')
        start = offset + 30 + name_size
        end = start + entry.compress_size
        if start > directory_start or end > directory_start:
            _fail('invalid-zip')
        encoding = 'utf-8' if flags & 0x800 else 'cp437'
        if data[offset + 30:start].decode(encoding) != entry.orig_filename or entry.orig_filename != entry.filename:
            _fail('invalid-zip')
        expected = (entry.CRC, entry.compress_size, entry.file_size)
        if flags & 8:
            if any(value not in (0, wanted) for value, wanted in zip((crc, compressed, expanded), expected)):
                _fail('invalid-zip')
            descriptor = end + (4 if data[end:end + 4] == b'PK\x07\x08' else 0)
            if descriptor + 12 > directory_start or struct.unpack_from('<3I', data, descriptor) != expected:
                _fail('invalid-zip')
            cursor = descriptor + 12
        else:
            if (crc, compressed, expanded) != expected:
                _fail('invalid-zip')
            cursor = end
        spans[offset] = (start, end)
    if cursor != directory_start:
        _fail('invalid-zip')
    return spans


def _read_archive(data, deadline):
    if not isinstance(data, bytes) or len(data) > MAX_INPUT_BYTES:
        _fail('resource-limit')
    if not data.startswith(b'PK\x03\x04'):
        _fail('invalid-zip')
    # Accept only a single-disk archive ending at its ordinary EOCD record.
    # ZipFile otherwise tolerates a trailing payload or a second archive.
    if len(data) < 22 or data[-22:-18] != b'PK\x05\x06':
        _fail('invalid-zip')
    disk, directory_disk, disk_count, entry_count, directory_size, directory_start, comment_size = struct.unpack_from('<4H2IH', data, len(data) - 18)
    if (disk or directory_disk or disk_count != entry_count or comment_size
            or directory_start + directory_size != len(data) - 22):
        _fail('invalid-zip')
    parts = {}
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            entries = archive.infolist()
            if len(entries) != entry_count:
                _fail('invalid-zip')
            if len(entries) > MAX_ENTRIES:
                _fail('resource-limit')
            if archive.comment:
                _fail('unsupported-part')
            spans = _zip_layout(data, entries, directory_start)
            seen = set()
            total = 0
            for entry in entries:
                _deadline_check(deadline)
                key = _safe_name(entry.filename)
                if entry.orig_filename != entry.filename:
                    _fail('unsafe-entry')
                if key in seen:
                    _fail('duplicate-entry')
                seen.add(key)
                if entry.flag_bits & 1:
                    _fail('encrypted-entry')
                if entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
                    _fail('unsupported-compression')
                mode = stat.S_IFMT(entry.external_attr >> 16)
                if mode not in (0, stat.S_IFREG, stat.S_IFDIR) or entry.comment:
                    _fail('unsafe-entry')
                total += entry.file_size
                if (entry.file_size > MAX_PART_BYTES or total > MAX_TOTAL_BYTES
                        or entry.file_size > max(1, entry.compress_size) * MAX_COMPRESSION_RATIO):
                    _fail('resource-limit')
                start, end = spans[entry.header_offset]
                compressed = data[start:end]
                if entry.compress_type == zipfile.ZIP_STORED:
                    content = compressed
                else:
                    decoder = zlib.decompressobj(-15)
                    content = decoder.decompress(compressed, MAX_PART_BYTES + 1)
                    if len(content) > MAX_PART_BYTES:
                        _fail('resource-limit')
                    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
                        _fail('invalid-zip')
                if len(content) > MAX_PART_BYTES:
                    _fail('resource-limit')
                if len(content) != entry.file_size or zlib.crc32(content) & 0xffffffff != entry.CRC:
                    _fail('invalid-zip')
                if entry.is_dir():
                    if entry.file_size:
                        _fail('unsafe-entry')
                    continue
                parts[entry.filename] = content
    except IncompletePptx:
        raise
    except (OSError, ValueError, RuntimeError, EOFError, zipfile.BadZipFile, zlib.error):
        _fail('invalid-zip')
    return parts


def _xml(data, deadline):
    try:
        text = data.decode('utf-8-sig')
        if '\0' in text or re.search(r'<!\s*(?:DOCTYPE|ENTITY)\b', text, re.I):
            _fail('unsafe-xml')
        declaration = re.match(r'\s*<\?xml\s+[^?]*encoding\s*=\s*[\"\']([^\"\']+)', text, re.I)
        if declaration and declaration.group(1).lower() not in ('utf-8', 'utf8', 'us-ascii'):
            _fail('invalid-xml')
        depth = count = 0
        parser = ET.iterparse(io.StringIO(text), events=('start', 'end', 'comment', 'pi'))
        for event, _ in parser:
            if event in ('comment', 'pi'):
                _fail('unsafe-xml')
            if event == 'start':
                depth += 1
                count += 1
                if depth > MAX_XML_DEPTH or count > MAX_XML_ELEMENTS:
                    _fail('resource-limit')
                if count % 1024 == 0:
                    _deadline_check(deadline)
            else:
                depth -= 1
        return parser.root
    except IncompletePptx:
        raise
    except (UnicodeError, ValueError, ET.ParseError):
        _fail('invalid-xml')


def _local(tag):
    return tag.rsplit('}', 1)[-1]


def _content_types(root, parts):
    if root.tag != '{' + CONTENT_NS + '}Types':
        _fail('invalid-package')
    defaults, overrides = {}, {}
    for element in root:
        content_type = element.get('ContentType', '')
        if not content_type:
            _fail('invalid-package')
        if element.tag == '{' + CONTENT_NS + '}Default':
            extension = element.get('Extension', '').lower()
            if not extension or extension in defaults:
                _fail('invalid-package')
            defaults[extension] = content_type
        elif element.tag == '{' + CONTENT_NS + '}Override':
            name = element.get('PartName', '')
            if not name.startswith('/'):
                _fail('invalid-package')
            name = name[1:]
            _safe_name(name)
            if name in overrides or name not in parts:
                _fail('invalid-package')
            overrides[name] = content_type
        else:
            _fail('invalid-package')
    types = {}
    for name in parts:
        if name == '[Content_Types].xml':
            continue
        extension = name.rsplit('.', 1)[-1].lower()
        value = overrides.get(name, defaults.get(extension, ''))
        lower = value.lower()
        if (not value or any(term in lower for term in ('macroenabled', 'vba', 'activex', 'oleobject'))):
            _fail('unsupported-content-type')
        if extension in ('png', 'jpg', 'jpeg'):
            if lower != ('image/png' if extension == 'png' else 'image/jpeg'):
                _fail('unsupported-content-type')
        elif extension in ('xml', 'rels'):
            if lower.startswith('image/') or not (lower in ('application/xml', 'text/xml') or lower.endswith('+xml')):
                _fail('unsupported-content-type')
        else:
            _fail('unsupported-part')
        types[name] = value
    if types.get('ppt/presentation.xml') != MAIN_TYPE:
        _fail('invalid-package')
    return types


def _relationships(name, root, parts):
    if root.tag != '{' + REL_NS + '}Relationships':
        _fail('invalid-package')
    if name == '_rels/.rels':
        directory = ''
    else:
        parent, filename = posixpath.split(name)
        if posixpath.basename(parent) != '_rels' or not filename.endswith('.rels'):
            _fail('invalid-package')
        directory = posixpath.dirname(parent)
        if posixpath.join(directory, filename[:-5]) not in parts:
            _fail('missing-part')
    seen = set()
    main_found = False
    for element in root:
        identifier, kind, target = (element.get(key, '') for key in ('Id', 'Type', 'Target'))
        if (element.tag != '{' + REL_NS + '}Relationship' or not identifier or identifier in seen
                or not kind or not target):
            _fail('invalid-package')
        seen.add(identifier)
        suffix = kind.rsplit('/', 1)[-1].lower()
        if suffix in ('oleobject', 'package', 'audio', 'video', 'media', 'control', 'vbaproject', 'vbadata'):
            _fail('unsupported-relationship')
        mode = element.get('TargetMode', 'Internal')
        if mode not in ('Internal', 'External'):
            _fail('invalid-package')
        parsed = urllib.parse.urlsplit(target)
        external = mode == 'External' or bool(parsed.scheme or parsed.netloc)
        if suffix == 'image' and external:
            _fail('external-image')
        if suffix == 'hyperlink':
            continue  # Retain its XML attribute as text; never fetch the target.
        if external:
            _fail('unsupported-relationship')
        if re.search(r'%(?![0-9a-fA-F]{2})', parsed.path):
            _fail('invalid-package')
        path = urllib.parse.unquote(parsed.path, errors='strict')
        if '\\' in path or '\0' in path:
            _fail('unsafe-entry')
        resolved = posixpath.normpath(path.lstrip('/') if path.startswith('/') else posixpath.join(directory, path))
        _safe_name(resolved)
        if resolved not in parts:
            _fail('missing-part')
        if suffix == 'image' and resolved.rsplit('.', 1)[-1].lower() not in ('png', 'jpg', 'jpeg'):
            _fail('unsupported-image')
        if name == '_rels/.rels' and suffix == 'officedocument' and resolved == 'ppt/presentation.xml':
            main_found = True
    if name == '_rels/.rels' and not main_found:
        _fail('invalid-package')


def _validate_png_stream(chunks, width, height, depth, colour, interlace, deadline):
    channels = {0: 1, 2: 3, 3: 1, 4: 2, 6: 4}[colour]
    bits_per_pixel = channels * depth
    passes = ((0, 0, 1, 1),) if not interlace else (
        (0, 0, 8, 8), (4, 0, 8, 8), (0, 4, 4, 8), (2, 0, 4, 4),
        (0, 2, 2, 4), (1, 0, 2, 2), (0, 1, 1, 2),
    )
    expected = 0
    for x_start, y_start, x_step, y_step in passes:
        columns = max(0, (width - x_start + x_step - 1) // x_step)
        rows = max(0, (height - y_start + y_step - 1) // y_step)
        if columns and rows:
            # Each scanline has one filter byte and tightly packed samples.
            expected += rows * (1 + (columns * bits_per_pixel + 7) // 8)
    decoder = zlib.decompressobj()
    decoded = 0

    def consume(piece):
        nonlocal decoded
        _deadline_check(deadline)
        output = decoder.decompress(piece, min(65536, expected - decoded + 1))
        decoded += len(output)
        if decoded > expected or decoder.unused_data:
            _fail('invalid-image')
        return len(output)

    try:
        for chunk in chunks:
            for offset in range(0, len(chunk), 32768):
                pending = chunk[offset:offset + 32768]
                while pending:
                    if decoder.eof:
                        _fail('invalid-image')
                    previous_size = len(pending)
                    produced = consume(pending)
                    pending = decoder.unconsumed_tail
                    if not produced and len(pending) == previous_size:
                        _fail('invalid-image')
        # Drain only bounded output; flush() could allocate an unbounded result.
        while not decoder.eof and consume(b''):
            pass
        if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail or decoded != expected:
            _fail('invalid-image')
    except zlib.error:
        _fail('invalid-image')


def _image_dimensions(data, image_type, deadline=None, metadata=None):
    if deadline is None:
        deadline = time.monotonic() + TOTAL_TIMEOUT_SECONDS
    if image_type == 'png':
        if not data.startswith(PNG_SIGNATURE):
            _fail('invalid-image')
        offset, dimensions, image_data, ended = 8, None, False, False
        seen_chunks = set()
        idat_chunks, idat_closed = [], False
        chunks = 0
        while offset < len(data):
            _deadline_check(deadline)
            chunks += 1
            if chunks > 10_000 or offset + 12 > len(data):
                _fail('invalid-image')
            size = struct.unpack_from('>I', data, offset)[0]
            kind = data[offset + 4:offset + 8]
            end = offset + 12 + size
            if end > len(data):
                _fail('invalid-image')
            payload = data[offset + 8:end - 4]
            checksum = struct.unpack_from('>I', data, end - 4)[0]
            if zlib.crc32(kind + payload) & 0xffffffff != checksum:
                _fail('invalid-image')
            if chunks == 1:
                if kind != b'IHDR' or size != 13:
                    _fail('invalid-image')
                width, height, depth, colour, compression, filtering, interlace = struct.unpack('>IIBBBBB', payload)
                valid_depths = {0: (1, 2, 4, 8, 16), 2: (8, 16), 3: (1, 2, 4, 8), 4: (8, 16), 6: (8, 16)}
                if depth not in valid_depths.get(colour, ()) or compression or filtering or interlace not in (0, 1):
                    _fail('unsupported-image')
                dimensions = (width, height)
            elif kind == b'IHDR':
                _fail('invalid-image')
            if kind in (b'acTL', b'fcTL', b'fdAT'):
                _fail('unsupported-image')
            allowed = {b'IHDR', b'PLTE', b'IDAT', b'IEND', b'cHRM', b'gAMA',
                       b'sRGB', b'sBIT', b'tRNS', b'pHYs', b'bKGD', b'hIST', b'tIME', b'iCCP'}
            # ICC is separately parsed; other unparsed metadata remains blocked.
            if kind not in allowed:
                _fail('unsupported-image')
            if kind in seen_chunks and kind != b'IDAT':
                _fail('invalid-image')
            seen_chunks.add(kind)
            if kind == b'iCCP':
                if image_data or b'PLTE' in seen_chunks or b'sRGB' in seen_chunks:
                    _fail('invalid-image')
                try:
                    profile = _icc.read_iccp(payload, colour, deadline)
                except _icc.IncompleteIcc as error:
                    _fail(error.code)
                if metadata is None:
                    if profile['unread']:
                        _fail('unsupported-icc')
                else:
                    metadata.append(profile)
            elif kind == b'sRGB' and b'iCCP' in seen_chunks:
                _fail('invalid-image')
            fixed_sizes = {b'cHRM': 32, b'gAMA': 4, b'sRGB': 1, b'pHYs': 9, b'tIME': 7}
            if kind in fixed_sizes and size != fixed_sizes[kind]:
                _fail('invalid-image')
            if kind == b'PLTE' and (not size or size > 768 or size % 3):
                _fail('invalid-image')
            if kind == b'sRGB' and payload[0] > 3:
                _fail('invalid-image')
            if kind == b'pHYs' and payload[-1] > 1:
                _fail('invalid-image')
            if kind == b'sBIT':
                required = {0: 1, 2: 3, 3: 3, 4: 2, 6: 4}[colour]
                if size != required or any(not value or value > (8 if colour == 3 else depth) for value in payload):
                    _fail('invalid-image')
            if kind == b'tRNS' and not ((colour == 0 and size == 2) or (colour == 2 and size == 6) or (colour == 3 and 0 < size <= 256)):
                _fail('invalid-image')
            if kind == b'bKGD' and size != {0: 2, 2: 6, 3: 1, 4: 2, 6: 6}[colour]:
                _fail('invalid-image')
            if kind == b'hIST' and (not size or size > 512 or size % 2):
                _fail('invalid-image')
            if kind == b'IDAT':
                if idat_closed:
                    _fail('invalid-image')
                image_data = True
                idat_chunks.append(payload)
            elif image_data:
                idat_closed = True
            if kind == b'IEND':
                if size or end != len(data):
                    _fail('invalid-image')
                ended = True
            offset = end
        if not dimensions or not image_data or not ended:
            _fail('invalid-image')
    else:
        if not data.startswith(b'\xff\xd8') or not data.endswith(b'\xff\xd9'):
            _fail('invalid-image')
        offset, dimensions, scan_found, in_scan, ended = 2, None, False, False, False
        while offset < len(data):
            if in_scan:
                marker_start = data.find(b'\xff', offset)
                if marker_start < 0:
                    _fail('invalid-image')
                offset = marker_start + 1
                while offset < len(data) and data[offset] == 0xff:
                    offset += 1
                if offset >= len(data):
                    _fail('invalid-image')
                if data[offset] == 0 or 0xd0 <= data[offset] <= 0xd7:
                    offset += 1
                    continue
                offset = marker_start
                in_scan = False
            if data[offset] != 0xff:
                _fail('invalid-image')
            while offset < len(data) and data[offset] == 0xff:
                offset += 1
            if offset >= len(data):
                _fail('invalid-image')
            marker = data[offset]
            offset += 1
            if marker == 0xd9:
                if offset != len(data):
                    _fail('invalid-image')
                ended = True
                break
            if marker not in (0xc0, 0xc1, 0xc2, 0xc4, 0xdb, 0xdd, 0xda, 0xe0):
                _fail('unsupported-image')
            if marker in (0x00, 0x01, 0xd8) or 0xd0 <= marker <= 0xd7 or offset + 2 > len(data):
                _fail('invalid-image')
            size = struct.unpack_from('>H', data, offset)[0]
            if size < 2 or offset + size > len(data):
                _fail('invalid-image')
            payload = data[offset + 2:offset + size]
            if marker == 0xe0:
                # JFIF contains fixed numeric rendering fields. A JFIF/JFXX
                # thumbnail or any other APP/COM payload needs separate review.
                if (len(payload) != 14 or not payload.startswith(b'JFIF\0')
                        or payload[5] != 1 or payload[6] > 2 or payload[7] > 2
                        or payload[12:] != b'\0\0'):
                    _fail('unsupported-image')
            elif 0xe1 <= marker <= 0xef or marker == 0xfe:
                _fail('unsupported-image')
            if marker in (0xc0, 0xc1, 0xc2):
                if size < 8 or dimensions:
                    _fail('invalid-image')
                if data[offset + 2] != 8:
                    _fail('unsupported-image')
                height, width = struct.unpack_from('>HH', data, offset + 3)
                dimensions = (width, height)
            elif 0xc0 <= marker <= 0xcf and marker not in (0xc4, 0xc8, 0xcc):
                _fail('unsupported-image')
            if marker == 0xda:
                if not dimensions or not payload or len(payload) != 4 + 2 * payload[0]:
                    _fail('invalid-image')
                scan_found = True
                in_scan = True
            offset += size
        if not dimensions or not scan_found or not ended:
            _fail('invalid-image')
    width, height = dimensions
    if not width or not height or max(width, height) > MAX_DIMENSION or width * height > MAX_PIXELS:
        _fail('resource-limit')
    if image_type == 'png':
        _validate_png_stream(idat_chunks, width, height, depth, colour, interlace, deadline)
    return width * height


def _tesseract_ocr(data, image_type, timeout):
    executable = shutil.which('tesseract', path=SAFE_PATH)
    if not executable:
        _fail('ocr-unavailable')
    deadline = time.monotonic() + timeout
    with tempfile.TemporaryDirectory(prefix='eaa-pptx-ocr-') as directory:
        filename = 'input.png' if image_type == 'png' else 'input.jpg'
        pathlib.Path(directory, filename).write_bytes(data)
        environment = {'PATH': SAFE_PATH, 'LANG': 'C', 'LC_ALL': 'C', 'OMP_THREAD_LIMIT': '1', 'TMPDIR': directory}
        process = None
        try:
            process = subprocess.Popen(
                [executable, filename, 'stdout', '-l', 'eng+swe'], cwd=directory,
                env=environment, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL, shell=False, close_fds=True,
            )
            output = bytearray()
            with selectors.DefaultSelector() as selector:
                selector.register(process.stdout, selectors.EVENT_READ)
                while True:
                    _deadline_check(deadline)
                    if not selector.select(timeout=max(0, min(0.1, deadline - time.monotonic()))):
                        continue
                    chunk = os.read(process.stdout.fileno(), min(65536, MAX_OCR_BYTES + 1 - len(output)))
                    if not chunk:
                        break
                    output.extend(chunk)
                    if len(output) > MAX_OCR_BYTES:
                        _fail('ocr-output-limit')
            status = process.wait(timeout=max(0.001, deadline - time.monotonic()))
            if status:
                _fail('ocr-failed')
            return output.decode('utf-8')
        except IncompletePptx:
            raise
        except subprocess.TimeoutExpired:
            _fail('timeout')
        except (OSError, ValueError, UnicodeError, subprocess.SubprocessError):
            _fail('ocr-failed')
        finally:
            if process is not None:
                if process.poll() is None:
                    process.kill()
                    process.wait(timeout=5)
                if process.stdout is not None:
                    process.stdout.close()


def inspect_pptx(data, ocr=None):
    """Return text, identifiers and blocking unread locations separately.

    ``ocr`` is an optional trusted callback accepting (bytes, 'png'|'jpeg',
    timeout_seconds) and returning str. No package code or external URL is run.
    """
    deadline = time.monotonic() + TOTAL_TIMEOUT_SECONDS
    try:
        parts = _read_archive(data, deadline)
        required = ('[Content_Types].xml', '_rels/.rels', 'ppt/presentation.xml')
        if any(name not in parts for name in required):
            _fail('invalid-package')
        xml_parts, images, profiles = {}, [], []
        total_pixels = total_elements = total_icc_bytes = 0
        for name, content in sorted(parts.items()):
            _deadline_check(deadline)
            lower = name.lower()
            if any(term in lower for term in ('/embeddings/', '/activex/', 'vbaproject', 'vbadata')):
                _fail('unsupported-part')
            extension = lower.rsplit('.', 1)[-1]
            if extension in ('xml', 'rels'):
                xml_parts[name] = _xml(content, deadline)
                total_elements += sum(1 for _ in xml_parts[name].iter())
                if total_elements > MAX_XML_ELEMENTS:
                    _fail('resource-limit')
            elif extension in ('png', 'jpg', 'jpeg'):
                if len(images) >= MAX_IMAGES:
                    _fail('resource-limit')
                image_type = 'png' if extension == 'png' else 'jpeg'
                image_profiles = []
                total_pixels += _image_dimensions(content, image_type, deadline, image_profiles)
                if total_pixels > MAX_TOTAL_PIXELS:
                    _fail('resource-limit')
                for profile in image_profiles:
                    total_icc_bytes += profile['decompressed_bytes']
                    if total_icc_bytes > MAX_TOTAL_ICC_BYTES:
                        _fail('resource-limit')
                    profiles.append((name, profile))
                images.append((name, content, image_type))
            else:
                _fail('unsupported-part')
        _content_types(xml_parts['[Content_Types].xml'], parts)
        for name, root in xml_parts.items():
            if name.lower().endswith('.rels'):
                _relationships(name, root, parts)
        output, identifiers, unread, output_bytes = [], [], [], 0

        def append_text(chunks, text):
            nonlocal output_bytes
            if not text or not text.strip():
                return
            size = len(text.encode('utf-8')) + 1
            output_bytes += size
            if output_bytes > MAX_OUTPUT_BYTES:
                _fail('resource-limit')
            chunks.append(text)

        for name, root in xml_parts.items():
            _deadline_check(deadline)
            chunks = []
            for element in root.iter():
                if _local(element.tag) == 'p':
                    # Preserve meaningful spaces inside text runs, but ignore
                    # XML pretty-print whitespace between split run elements.
                    text_runs = [child for child in element.iter() if _local(child.tag) == 't']
                    if any(len(child) for child in text_runs):
                        _fail('invalid-xml')
                    joined = ''.join(child.text or '' for child in text_runs)
                    append_text(chunks, joined)
                append_text(chunks, element.text)
                append_text(chunks, element.tail)
                for value in element.attrib.values():
                    append_text(chunks, value)
            if chunks:
                output.append((name, '\n'.join(chunks)))
        for name, profile in profiles:
            for location, text in profile['texts']:
                chunks = []
                append_text(chunks, text)
                if chunks:
                    output.append((name + '::icc/' + location, '\n'.join(chunks)))
            for location, value in profile['identifiers']:
                chunks = []
                append_text(chunks, value)
                identifiers.append((name + '::icc/' + location, '\n'.join(chunks)))
            for location, code in profile['unread']:
                if code not in _CODES:
                    _fail('unsupported-icc')
                unread.append((name + '::icc/' + location, code))
        recognize = _tesseract_ocr if ocr is None else ocr
        for name, content, image_type in images:
            _deadline_check(deadline)
            timeout = min(OCR_TIMEOUT_SECONDS, deadline - time.monotonic())
            try:
                text = recognize(content, image_type, timeout)
            except IncompletePptx as error:
                unread.append((name, error.code))
                continue
            except Exception:
                unread.append((name, 'ocr-failed'))
                continue
            _deadline_check(deadline)
            if not isinstance(text, str):
                unread.append((name, 'ocr-failed'))
                continue
            if not text.strip():
                unread.append((name, 'ocr-empty'))
                continue
            if len(text.encode('utf-8')) > MAX_OCR_BYTES:
                unread.append((name, 'ocr-output-limit'))
                continue
            chunks = []
            append_text(chunks, text)
            output.append((name, '\n'.join(chunks)))
        _deadline_check(deadline)
        return {'segments': output, 'identifiers': identifiers, 'unread': unread,
                'icc_profiles': len(profiles)}
    except IncompletePptx:
        raise
    except Exception:
        _fail('unreadable-package')


def extract_pptx(data, ocr=None):
    """Compatibility reader: never silently return an incomplete extraction."""
    report = inspect_pptx(data, ocr=ocr)
    if report['unread']:
        _fail(report['unread'][0][1])
    return report['segments']
