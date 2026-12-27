"""Extract text from official EUM attachments for parcel verification."""
import io
from pathlib import Path
import re
import shutil
import struct
import zlib
import tempfile
from urllib.parse import urlencode
from zipfile import ZipFile
from xml.etree import ElementTree

import process_runtime

MAX_BYTES = 16_000_000
ATTACHMENT = re.compile(r"""download\('/web/FileDownload.do',\s*'(/[^'\r\n]+\.(?:pdf|hwp|hwpx|png|jpe?g))'\)""", re.I)


def attachments(page):
    files = dict.fromkeys(ATTACHMENT.findall(page))
    return sorted((path for path in files if '..' not in path.split('/')),
                  key=lambda p: ('고시' not in p, Path(p).suffix.lower() in ('.png', '.jpg', '.jpeg')))[:2]


def download(path):
    result = process_runtime.run(
        ['curl', '-fsS', '--max-time', '20', '--max-filesize', str(MAX_BYTES),
         '--data', urlencode({'file': path}, encoding='cp949'), 'https://www.eum.go.kr/web/FileDownload.do'],
        capture_output=True, timeout=25, check=True)
    return result.stdout


def _ocr(data, suffix):
    if not shutil.which('tesseract') or (suffix == '.pdf' and not shutil.which('pdftoppm')):
        return ''
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / ('notice' + suffix)
        path.write_bytes(data)
        images = [path]
        if suffix == '.pdf':
            prefix = Path(directory) / 'page'
            process_runtime.run(['pdftoppm', '-f', '1', '-l', '5', '-r', '160', '-png',
                                 str(path), str(prefix)], capture_output=True, check=True, timeout=30)
            images = sorted(Path(directory).glob('page-*.png'))
        return '\n'.join(process_runtime.run(
            ['tesseract', str(image), 'stdout', '-l', 'kor+eng'], capture_output=True,
            check=True, timeout=25).stdout.decode('utf-8') for image in images)


def extract(data, suffix):
    if not data or len(data) > MAX_BYTES:
        raise ValueError('missing or oversized attachment')
    if suffix == '.pdf':
        from pypdf import PdfReader
        reader = PdfReader(io.BytesIO(data))
        text = '\n'.join(page.extract_text() or '' for page in reader.pages[:30])
        return text if len(re.findall('[가-힣]', text)) >= 30 else _ocr(data, suffix)
    if suffix == '.hwp':
        return _hwp(data)
    if suffix == '.hwpx':
        with ZipFile(io.BytesIO(data)) as book:
            sections = [info for info in book.infolist() if re.fullmatch(r'Contents/section\d+\.xml', info.filename)]
            if sum(info.file_size for info in sections) > MAX_BYTES:
                raise ValueError('oversized HWPX text')
            return '\n'.join(' '.join(ElementTree.fromstring(book.read(info)).itertext()) for info in sections)
    return _ocr(data, suffix)

def _hwp(data):
    import olefile

    sections = []
    with olefile.OleFileIO(io.BytesIO(data)) as doc:
        header = doc.openstream('FileHeader').read(40)
        if not header.startswith(b'HWP Document File') or len(header) < 40:
            raise ValueError('invalid HWP document')
        flags = int.from_bytes(header[36:40], 'little')
        if flags & 6:
            raise ValueError('protected HWP document')
        for stream in doc.listdir():
            if len(stream) != 2 or stream[0] != 'BodyText' or not re.fullmatch(r'Section\d+', stream[1]):
                continue
            raw = doc.openstream(stream).read(MAX_BYTES + 1)
            if flags & 1:
                raw = zlib.decompressobj(-15).decompress(raw, MAX_BYTES + 1)
            if len(raw) > MAX_BYTES:
                raise ValueError('oversized HWP section')
            pos = 0
            while pos + 4 <= len(raw):
                word, = struct.unpack_from('<I', raw, pos)
                pos += 4
                size = word >> 20
                if size == 4095:
                    if pos + 4 > len(raw):
                        break
                    size, = struct.unpack_from('<I', raw, pos)
                    pos += 4
                if pos + size > len(raw):
                    break
                if word & 1023 == 67:
                    text = raw[pos:pos+size].decode('utf-16le', 'replace')
                    sections.append(re.sub(r'[\x00-\x1f]', ' ', text))
                pos += size
        if not sections and doc.exists('PrvText') and doc.get_size('PrvText') <= MAX_BYTES:
            sections.append(doc.openstream('PrvText').read().decode('utf-16le', 'replace'))
    return '\n'.join(sections)
