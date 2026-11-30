"""Shared registry paths and the existing verified TLS database connection."""
import hashlib
import json
from pathlib import Path
import sys

REPO = Path(__file__).resolve().parents[2]
ROOT = REPO / '.local/data-catalog'
sys.path.insert(0, str(REPO / 'scripts/kitti'))
from catalog import connect, EXPECTED_BUCKET  # noqa: E402


def digest(path):
    h = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            h.update(chunk)
    return h.hexdigest()


def json_bytes(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


def save(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + '.tmp')
    temporary.write_bytes(json_bytes(value))
    temporary.replace(path)


def read(path):
    return json.loads(Path(path).read_text(encoding='utf-8-sig'))


def safe_path(root, member):
    root = Path(root).resolve()
    candidate = (root / member).resolve()
    if not candidate.is_relative_to(root) or candidate == root:
        raise ValueError('Archive member escapes the dataset directory')
    return candidate
