"""Verify S3's computed checksums, retaining full SHA-256 readback for legacy objects."""
import base64
from contextlib import closing
import hashlib

from upload_adapters import InvalidUpload


def encoded_sha256(hex_digest):
    return base64.b64encode(bytes.fromhex(hex_digest)).decode('ascii')


def multipart_sha256(source, expected_sha256, part_bytes):
    whole = hashlib.sha256()
    parts = hashlib.sha256()
    count = 0
    with source.open('rb') as stream:
        while chunk := stream.read(part_bytes):
            whole.update(chunk)
            parts.update(hashlib.sha256(chunk).digest())
            count += 1
    if whole.hexdigest() != expected_sha256:
        raise InvalidUpload('S3 전송 전 로컬 원본 SHA-256이 변경되었습니다.')
    return base64.b64encode(parts.digest()).decode('ascii') + f'-{count}'


def verify_readback(client, bucket, item, etag=None):
    kwargs = {'Bucket': bucket, 'Key': item['s3_key']}
    if etag:
        kwargs['IfMatch'] = etag
    checksum = hashlib.sha256()
    count = 0
    with closing(client.get_object(**kwargs)['Body']) as body:
        for chunk in body.iter_chunks(1024 * 1024):
            count += len(chunk)
            if count > item['size_bytes']:
                raise InvalidUpload('S3 검증 크기가 원본과 다릅니다.')
            checksum.update(chunk)
    if count != item['size_bytes'] or checksum.hexdigest() != item['sha256']:
        raise InvalidUpload('S3 원본 SHA-256 검증에 실패했습니다.')
    return count


def verify_checksum(client, bucket, item, expected_checksum, checksum_type, allow_legacy=False):
    head = client.head_object(Bucket=bucket, Key=item['s3_key'], ChecksumMode='ENABLED')
    if head.get('ContentLength') != item['size_bytes']:
        raise InvalidUpload('S3 검증 크기가 원본과 다릅니다.')
    actual = head.get('ChecksumSHA256')
    if actual:
        if actual != expected_checksum or head.get('ChecksumType', checksum_type) != checksum_type:
            raise InvalidUpload('S3 SHA-256 체크섬 검증에 실패했습니다.')
        return {'verification_method': 's3_sha256_' + checksum_type.lower(),
                'verified_download_bytes': 0}
    if not allow_legacy:
        raise InvalidUpload('새 S3 객체의 SHA-256 체크섬을 확인할 수 없습니다.')
    downloaded = verify_readback(client, bucket, item, head.get('ETag'))
    return {'verification_method': 'legacy_sha256_readback', 'verified_download_bytes': downloaded}
