"""Archive inspection and source adapters. Uploaded manifests are never trusted as code or paths."""
import hashlib
import json
import math
import mimetypes
from pathlib import Path, PurePosixPath
import re
import shutil
import stat
import tarfile
import zipfile

from PIL import Image
from common import digest, json_bytes, safe_path
from catalog import calibration, labels

MAX_EXPANDED = 8 * 1024**3
MAX_MEMBER = 512 * 1024**2
MAX_MEMBERS = 100_000


class InvalidUpload(ValueError):
    pass


def member_path(name):
    name = name.replace('\\', '/')
    path = PurePosixPath(name)
    parts = path.parts
    if (not parts or path.is_absolute() or '..' in parts or ':' in name or '\x00' in name
            or any(p.endswith(('.', ' ')) or re.fullmatch(r'(?i)(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\..*)?', p) for p in parts)):
        raise InvalidUpload('압축 파일에 안전하지 않은 경로가 있습니다.')
    return path.as_posix()


def extract(archive, root):
    """Stream into a newly allocated staging directory; reject links, bombs and collisions."""
    root.mkdir(parents=True, exist_ok=False)
    seen = set()
    total = 0
    def copy(name, size, source):
        nonlocal total
        name = member_path(name)
        if name.casefold() in seen:
            raise InvalidUpload('압축 파일 안에 중복 경로가 있습니다.')
        seen.add(name.casefold())
        total += size
        if len(seen) > MAX_MEMBERS or size > MAX_MEMBER or total > MAX_EXPANDED:
            raise InvalidUpload('압축 해제 한도(8GiB, 파일당 512MiB, 10만 파일)를 초과했습니다.')
        target = safe_path(root, name)
        target.parent.mkdir(parents=True, exist_ok=True)
        actual = 0
        with target.open('xb') as output:
            while chunk := source.read(1024 * 1024):
                actual += len(chunk)
                if actual > size:
                    raise InvalidUpload('압축 파일의 선언 크기와 실제 크기가 다릅니다.')
                output.write(chunk)
        if actual != size:
            raise InvalidUpload('압축 파일이 잘렸습니다.')
    try:
        if zipfile.is_zipfile(archive):
            with zipfile.ZipFile(archive) as z:
                if len(z.infolist()) > MAX_MEMBERS:
                    raise InvalidUpload('압축 파일 항목이 너무 많습니다.')
                for item in z.infolist():
                    if item.is_dir() and item.filename in ('.', './'):
                        continue
                    member_path(item.filename)
                    if stat.S_ISLNK(item.external_attr >> 16) or item.flag_bits & 1:
                        raise InvalidUpload('심볼릭 링크와 암호화 ZIP은 지원하지 않습니다.')
                    if item.is_dir():
                        continue
                    with z.open(item) as source:
                        copy(item.filename, item.file_size, source)
        else:
            with tarfile.open(archive, 'r|gz') as tar:
                for index, item in enumerate(tar):
                    if index >= MAX_MEMBERS:
                        raise InvalidUpload('압축 파일 항목이 너무 많습니다.')
                    if item.isdir() and item.name in ('.', './'):
                        continue
                    member_path(item.name)
                    if item.isdir():
                        continue
                    if not item.isfile():
                        raise InvalidUpload('TAR의 링크·장치 파일은 지원하지 않습니다.')
                    with tar.extractfile(item) as source:
                        copy(item.name, item.size, source)
    except (zipfile.BadZipFile, tarfile.TarError, EOFError) as error:
        raise InvalidUpload('올바른 ZIP, TGZ 또는 TAR.GZ 파일이 아닙니다.') from error
    if not seen:
        raise InvalidUpload('압축 파일이 비어 있습니다.')
    return sorted(p.relative_to(root).as_posix() for p in root.rglob('*') if p.is_file())


def detect(paths):
    families = set()
    if any(re.search(r'(?:^|/)v1\.0-(?:mini|trainval)/sample\.json$', p) for p in paths):
        families.add('NUSCENES')
    if any(re.search(r'(?:^|/)image_2/[^/]+\.(?:png|jpg)$', p, re.I) for p in paths):
        families.add('KITTI')
    if any(re.search(r'/camera/cam_[^/]+/\d+_camera_[^/]+_\d+\.png$', '/' + p) for p in paths):
        families.add('A2D2')
    if any(re.search(r'(?:^|/)(?:train|val|test)annot/[^/]+\.png$', p, re.I) for p in paths):
        families.add('CAMVID')
    if len(families) != 1:
        raise InvalidUpload('데이터 형식을 하나로 판별할 수 없습니다. nuScenes, KITTI Object, A2D2, CamVid(SegNet) 중 한 종류를 원래 폴더 구조로 압축해 주세요.')
    return families.pop()


def nuscenes_hint(archive):
    """Route native nuScenes to its authoritative importer without extracting the large archive twice.

    A hint is not validation: Spring still checks the entire archive, metadata and sensor relationships.
    """
    def native(name):
        return bool(re.match(r'^(?:\./)?(?:v1\.0-(?:mini|trainval)/(?:sample|scene)\.json|(?:samples|sweeps)/(?:CAM_[A-Z_]+|LIDAR_TOP|RADAR_[A-Z_]+)/)',name))
    if zipfile.is_zipfile(archive):
        with zipfile.ZipFile(archive) as z:
            paths=[i.filename for i in z.infolist() if not i.is_dir()]
            try:
                return detect(paths)=='NUSCENES'
            except InvalidUpload:
                root_paths=[p.removeprefix('./') for p in paths]
                return ('rig.json' in root_paths and any(p.startswith('images/') for p in root_paths)
                        and not any(i.filename.removeprefix('./').startswith('lidar/') for i in z.infolist()))
    try:
        with tarfile.open(archive,'r|gz') as tar:
            inspected=0
            for index,item in enumerate(tar):
                if native(item.name):return True
                inspected+=item.size
                if index>=64 or inspected>8*1024**2:return False
    except (tarfile.TarError,EOFError):
        return False
    return False


SOURCES = {
    'KITTI': ('KITTI', 'https://www.cvlibs.net/datasets/kitti/eval_object.php?obj_benchmark=3d', 'KITTI source terms'),
    'A2D2': ('A2D2', 'https://a2d2-dataset.github.io/', 'CC BY-ND 4.0'),
    'CAMVID': ('CamVid', 'https://github.com/alexgkendall/SegNet-Tutorial', 'CamVid / SegNet source terms'),
}


def inspect(root, paths, family):
    """Derive relationships from native names and content, never from the uploaded filename."""
    if family == 'NUSCENES':
        # The existing importer validates all nuScenes tokens and relationships.
        versions = [p for p in paths if re.fullmatch(r'v1\.0-(?:mini|trainval)/sample\.json', p)]
        if len(versions) != 1 or not any(p.startswith('samples/') for p in paths):
            raise InvalidUpload('nuScenes는 최상위의 v1.0-mini 또는 v1.0-trainval 메타데이터와 samples 센서 파일이 필요합니다.')
        return None
    known = set(paths)
    files = {p: {'path': p, 'kind': 'metadata', 'frame_source_id': None, 'sensor': None,
                 'url': None, 'size_bytes': (root / p).stat().st_size, 'sha256': digest(root / p),
                 'content_type': mimetypes.guess_type(p)[0] or 'application/octet-stream'} for p in paths}
    frames = []
    def assign(path, kind, fid, sensor):
        if path not in files:
            raise InvalidUpload(f'대응 파일이 없습니다: {path}')
        item = files[path]
        if item['frame_source_id'] is not None and item['frame_source_id'] != fid:
            raise InvalidUpload('여러 프레임이 같은 센서 파일을 가리킵니다.')
        item.update(kind=kind, frame_source_id=fid, sensor=sensor)
    def image_frame(path, fid, sequence, sensor):
        with Image.open(root / path) as image:
            width, height = image.size
            if width * height > 80_000_000:
                raise InvalidUpload('이미지 크기가 지원 한도를 초과했습니다.')
            image.verify()
        frame = dict(source_id=fid, sequence=sequence, timestamp_us=None, width=width, height=height, metadata={}, annotations=[])
        assign(path, 'camera', fid, sensor)
        frames.append(frame)
        return frame
    if family == 'KITTI':
        for path in paths:
            match = re.fullmatch(r'(.*?)(?:^|/)image_2/([^/]+)\.(png|jpg)', path, re.I)
            if not match:
                continue
            base = match[1].rstrip('/')
            stem = match[2]
            prefix = base + '/' if base else ''
            fid = prefix + stem
            frame = image_frame(path, fid, None, 'image_2')
            calib = prefix + f'calib/{stem}.txt'
            assign(calib, 'calibration', fid, 'image_2')
            frame['metadata']['calibration'] = calibration((root / calib).read_text())
            label = prefix + f'label_2/{stem}.txt'
            if label in known:
                # An empty label file means no annotated objects, not an error.
                assign(label, 'boxes_3d', fid, 'image_2')
                for box in labels((root / label).read_text()):
                    frame['annotations'].append(dict(source_id=str(box['source_line']), kind=box['annotation_kind'], category=box['category'],
                        coordinate_frame='KITTI_RECTIFIED_CAMERA', origin='GROUND_TRUTH', payload=box))
            lidar = prefix + f'velodyne/{stem}.bin'
            if lidar in files:
                if files[lidar]['size_bytes'] % 16:
                    raise InvalidUpload('KITTI LiDAR 파일 크기가 XYZI float32 구조와 맞지 않습니다.')
                assign(lidar, 'lidar', fid, 'velodyne')
    elif family == 'A2D2':
        for path in paths:
            match = re.fullmatch(r'(.*?)(\d{8}_\d{6})/camera/(cam_[^/]+)/(\d+)_camera_([^/]+)_(\d+)\.png', path)
            if not match:
                continue
            parent, sequence, sensor, stamp, channel, index = match.groups()
            base = parent + sequence + '/'
            fid = f'{sequence}/{sensor}/{index}'
            frame = image_frame(path, fid, sequence, sensor)
            for paired, kind in [(path[:-4]+'.json', 'camera_metadata'),
                                 (base+f'lidar/{sensor}/{stamp}_lidar_{channel}_{index}.npz', 'lidar')]:
                if paired in files:
                    assign(paired, kind, fid, sensor)
            label = base+f'label3D/{sensor}/{stamp}_label3D_{channel}_{index}.json'
            if label in files:
                assign(label, 'boxes_3d', fid, sensor)
                payload = json.loads((root / label).read_text())
                if not isinstance(payload, dict):
                    raise InvalidUpload('A2D2 3D 라벨은 객체별 JSON이어야 합니다.')
                for key, box in payload.items():
                    if not isinstance(box, dict) or not isinstance(box.get('class'), str):
                        raise InvalidUpload('A2D2 라벨의 class가 올바르지 않습니다.')
                    for field in ('center', 'size'):
                        value = box.get(field)
                        if not isinstance(value, list) or len(value) != 3 or not all(isinstance(x, (float, int)) and math.isfinite(x) for x in value):
                            raise InvalidUpload('A2D2 3D 좌표가 올바르지 않습니다.')
                    frame['annotations'].append(dict(source_id=key, kind='BOX_3D', category=box['class'], coordinate_frame='A2D2_NATIVE', origin='GROUND_TRUTH', payload=box))
    else:
        for path in paths:
            match = re.fullmatch(r'(.*?)(?:^|/)(train|val|test)/([^/]+)\.png', path, re.I)
            if not match:
                continue
            base, split, stem = match.groups()
            prefix = base.rstrip('/') + '/' if base else ''
            mask = prefix + split + 'annot/' + stem + '.png'
            if mask not in files:
                raise InvalidUpload(f'CamVid 이미지의 분할 마스크가 없습니다: {mask}')
            fid = f'{split}/{stem}'
            frame = image_frame(path, fid, None, 'front')
            assign(mask, 'segmentation', fid, 'front')
            with Image.open(root / mask) as image:
                if image.size != (frame['width'], frame['height']) or image.mode not in ('L', 'P'):
                    raise InvalidUpload('CamVid 마스크는 이미지와 같은 크기의 클래스 ID PNG여야 합니다.')
                values = sorted(set(image.getdata()))
                if any(not 0 <= x <= 11 for x in values):
                    raise InvalidUpload('지원하는 CamVid(SegNet) 클래스 ID는 0~11입니다.')
            frame['annotations'].append(dict(source_id='semantic-mask', kind='SEMANTIC_MASK', category=None, coordinate_frame='IMAGE_PIXELS',
                origin='GROUND_TRUTH', payload={'asset_path': mask, 'class_ids': values}))
    if not frames or len({f['source_id'] for f in frames}) != len(frames):
        raise InvalidUpload('유효한 카메라 프레임이 없거나 프레임 ID가 중복됩니다.')
    # Orphan labels/LiDAR must not silently acquire a fabricated frame relationship.
    for path, item in files.items():
        if item['frame_source_id'] is None and re.search(r'/(label_2|label3D|velodyne|lidar|(?:train|val|test)annot)/', '/' + path):
            raise InvalidUpload(f'대응 카메라 프레임이 없는 라벨·센서 파일: {path}')
    modalities = ['camera'] + (['lidar'] if any(a['kind'] == 'lidar' for a in files.values()) else [])
    label_types = sorted({a['kind'] for f in frames for a in f['annotations']})
    label, url, license_name = SOURCES[family]
    fingerprint = hashlib.sha256(json_bytes([(p, a['sha256']) for p, a in sorted(files.items())])).hexdigest()
    return dict(dataset_key=f'{family.lower()}-upload-{fingerprint}', family=family,
        name=f'{label} · 업로드 {fingerprint[:8]}', source_version='user upload / native structure', source_split='uploaded',
        description=f'업로드 파일 구조로 판별한 {label} 형식 · {len(frames)}프레임. 원본 배포 버전과 이용 권한은 업로더가 확인해야 합니다.',
        source_url=url, license=license_name, license_url=url, modalities=modalities, label_types=label_types,
        files=list(files.values()), frames=frames)
