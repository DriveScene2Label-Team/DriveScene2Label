"""Download a bounded KITTI camera subset from the public source ZIPs.

HTTP Range avoids downloading the 12.6 GB image archive. zipfile reads the
ZIP/ZIP64 directory, and every extracted member is verified against its CRC.
Only explicitly selected image/calibration/label members are written.
"""
import argparse
import concurrent.futures
import hashlib
import io
import json
from pathlib import Path
import struct
import zipfile
import zlib

import requests
from PIL import Image

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / '.local/kitti-ingest'
BASE = 'https://s3.eu-central-1.amazonaws.com/avg-kitti/'
SOURCES = {
    'image_2': BASE + 'data_object_image_2.zip',
    'calib': BASE + 'data_object_calib.zip',
    'label_2': BASE + 'data_object_label_2.zip',
}


def save_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False, allow_nan=False) + '\n', encoding='utf-8')


def sha256(data):
    return hashlib.sha256(data).hexdigest()


class RemoteZip(io.RawIOBase):
    def __init__(self, url):
        self.url = url
        response = requests.head(url, timeout=30)
        response.raise_for_status()
        self.size = int(response.headers['Content-Length'])
        self.etag = response.headers['ETag']
        self.pos = 0

    def readable(self):
        return True

    def seekable(self):
        return True

    def tell(self):
        return self.pos

    def seek(self, offset, whence=0):
        self.pos = offset if whence == 0 else self.pos + offset if whence == 1 else self.size + offset
        if self.pos < 0:
            raise ValueError('Negative ZIP seek')
        return self.pos

    def fetch(self, start, length):
        end = min(start + length, self.size) - 1
        if end < start:
            return b''
        if end - start + 1 > 32 * 1024 * 1024:
            raise ValueError('Refusing an unexpectedly large ZIP range')
        response = requests.get(self.url, headers={
            'Range': f'bytes={start}-{end}', 'If-Match': self.etag,
        }, timeout=60, stream=True)
        with response:
            if response.status_code != 206:
                raise RuntimeError(f'Source did not honor Range: HTTP {response.status_code}')
            if response.headers.get('Content-Range') != f'bytes {start}-{end}/{self.size}':
                raise ValueError('Unexpected source Content-Range')
            data = response.content
        if len(data) != end - start + 1:
            raise ValueError('Truncated source range')
        return data

    def read(self, size=-1):
        size = self.size - self.pos if size < 0 else size
        data = self.fetch(self.pos, size)
        self.pos += len(data)
        return data

    def member(self, info):
        # ZIP local-header extra fields have a uint16 length. This one bounded
        # range includes the header, full extra field, and compressed payload.
        raw = self.fetch(info.header_offset, 30 + len(info.filename.encode()) + 65535 + info.compress_size)
        header = struct.unpack('<4s5H3I2H', raw[:30])
        if header[0] != b'PK\x03\x04' or header[2] & 1:
            raise ValueError('Invalid or encrypted ZIP member')
        name_len, extra_len = header[-2:]
        name = raw[30:30 + name_len].decode('utf-8' if header[2] & 0x800 else 'cp437')
        if name != info.filename:
            raise ValueError('ZIP local/central filename mismatch')
        start = 30 + name_len + extra_len
        compressed = raw[start:start + info.compress_size]
        if info.compress_type == zipfile.ZIP_DEFLATED:
            data = zlib.decompress(compressed, -15)
        elif info.compress_type == zipfile.ZIP_STORED:
            data = compressed
        else:
            raise ValueError('Unsupported ZIP compression')
        if len(data) != info.file_size or zlib.crc32(data) & 0xffffffff != info.CRC:
            raise ValueError('ZIP CRC/size mismatch')
        return data


def prepare(count=50):
    if not 1 <= count <= 500:
        raise ValueError('Use a bounded subset of 1..500 frames')
    target = ROOT / f'kitti-object-training-first-{count:03d}'
    ids = [f'{i:06d}' for i in range(count)]
    archives = {}
    tasks = []
    source_manifest = {}
    for kind, url in SOURCES.items():
        remote = RemoteZip(url)
        with zipfile.ZipFile(remote) as archive:
            infos = {info.filename: info for info in archive.infolist()}
        archives[kind] = remote
        source_manifest[kind] = {'url': url, 'size_bytes': remote.size, 'etag': remote.etag}
        suffix = 'png' if kind == 'image_2' else 'txt'
        for frame_id in ids:
            name = f'training/{kind}/{frame_id}.{suffix}'
            tasks.append((kind, infos[name]))
    print(json.dumps({'event': 'source_directories_loaded', 'frames': count, 'members': len(tasks)}), flush=True)

    def extract(task):
        kind, info = task
        output = target / info.filename
        if output.exists():
            data = output.read_bytes()
            if len(data) != info.file_size or zlib.crc32(data) & 0xffffffff != info.CRC:
                raise ValueError(f'Existing file conflicts with source: {info.filename}')
        else:
            data = archives[kind].member(info)
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_bytes(data)
        return {'path': info.filename, 'kind': kind, 'frame_id': Path(info.filename).stem,
                'size_bytes': len(data), 'sha256': sha256(data), 'source_crc32': f'{info.CRC:08x}'}

    members = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
        for index, entry in enumerate(pool.map(extract, tasks), 1):
            members.append(entry)
            if index % 25 == 0:
                print(json.dumps({'event': 'members_verified', 'done': index, 'total': len(tasks)}), flush=True)
    for frame_id in ids:
        with Image.open(target / f'training/image_2/{frame_id}.png') as im:
            im.verify()
    manifest = {
        'format_version': 1, 'dataset_key': target.name, 'dataset_type': 'KITTI_OBJECT',
        'source_split': 'training', 'selection': 'first N numeric IDs; ingestion smoke test, not a benchmark split',
        'frame_ids': ids, 'has_lidar': False, 'annotation_origin': 'GROUND_TRUTH',
        'coordinate_frame': 'KITTI_RECTIFIED_CAMERA', 'source_position_anchor': 'BOTTOM_CENTER',
        'source_homepage': 'https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d',
        'sources': source_manifest, 'members': sorted(members, key=lambda x: x['path']),
    }
    save_json(target / 'manifest.json', manifest)
    bundle = ROOT / f'{target.name}.zip'
    # Stable metadata makes repeated preparation byte-for-byte reproducible.
    with zipfile.ZipFile(bundle, 'w', compression=zipfile.ZIP_STORED) as archive:
        for name in ['manifest.json', *[x['path'] for x in manifest['members']]]:
            info = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o600 << 16
            archive.writestr(info, (target / name).read_bytes())
    receipt = {'dataset_key': target.name, 'directory': str(target), 'bundle': str(bundle),
               'bundle_sha256': sha256(bundle.read_bytes()), 'bundle_size': bundle.stat().st_size,
               'frames': count, 'assets': len(members)}
    save_json(ROOT / 'prepared.json', receipt)
    print(json.dumps(receipt), flush=True)


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--count', type=int, default=50)
    prepare(parser.parse_args().count)
