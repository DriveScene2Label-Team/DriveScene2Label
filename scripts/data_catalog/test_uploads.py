"""Contract tests for untrusted archives, native matching and resumable uploads."""
import hashlib
import io
import json
from pathlib import Path
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import zipfile
from botocore.exceptions import ClientError

from PIL import Image
import upload_adapters as a
import upload_jobs as jobs


def png(mode='RGB', value=0):
    out=io.BytesIO()
    Image.new(mode,(4,3),value).save(out,format='PNG')
    return out.getvalue()


class ArchiveTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.root=Path(self.temp.name)
    def tearDown(self):
        self.temp.cleanup()
    def unpack(self, entries):
        target=self.root/'input.zip'
        with zipfile.ZipFile(target,'w') as archive:
            for name,data in entries: archive.writestr(name,data)
        directory=self.root/'expanded'
        return directory,a.extract(target,directory)
    def test_camvid_links_images_masks_and_preserves_bytes(self):
        image,mask=png(),png('L',3)
        root,paths=self.unpack([('CamVid/train/example.png',image),('CamVid/trainannot/example.png',mask)])
        self.assertEqual(a.detect(paths),'CAMVID')
        spec=a.inspect(root,paths,'CAMVID')
        self.assertEqual(spec['frames'][0]['annotations'][0]['payload']['class_ids'],[3])
        self.assertEqual(spec['files'][0]['sha256'],hashlib.sha256(image).hexdigest())
        self.assertEqual(spec['modalities'],['camera'])
    def test_camera_only_zip_routes_to_native_importer(self):
        archive=self.root/'sensors.zip'
        with zipfile.ZipFile(archive,'w') as z:
            z.writestr('./rig.json','{}')
            z.writestr('./images/CAM_FRONT/100.jpg','image')
        self.assertTrue(a.nuscenes_hint(archive))
        with zipfile.ZipFile(archive,'a') as z:
            z.writestr('lidar/100.bin',b'points')
        self.assertFalse(a.nuscenes_hint(archive))
    def test_camvid_orphan_mask_rejected(self):
        root,paths=self.unpack([('train/a.png',png()),('trainannot/b.png',png('L'))])
        with self.assertRaises(a.InvalidUpload): a.inspect(root,paths,'CAMVID')
    def test_kitti_empty_label_is_preserved(self):
        calibration='\n'.join(k+': '+' '.join(['1']*n) for k,n in {'P0':12,'P1':12,'P2':12,'P3':12,'R0_rect':9,'Tr_velo_to_cam':12,'Tr_imu_to_velo':12}.items())
        root,paths=self.unpack([('training/image_2/000001.png',png()),('training/calib/000001.txt',calibration),('training/label_2/000001.txt','')])
        spec=a.inspect(root,paths,'KITTI')
        self.assertEqual(len(spec['frames']),1)
        self.assertEqual(spec['frames'][0]['annotations'],[])
        self.assertEqual(len(spec['files']),3)
    def test_kitti_requires_matching_calibration(self):
        root,paths=self.unpack([('image_2/000001.png',png())])
        with self.assertRaises(a.InvalidUpload): a.inspect(root,paths,'KITTI')
    def test_a2d2_multiple_sequences_do_not_collide(self):
        entries=[]
        for sequence in ['20180807_145028','20180807_150000']:
            entries.append((sequence+'/camera/cam_front_center/20180807145028_camera_frontcenter_000000091.png',png()))
        root,paths=self.unpack(entries)
        spec=a.inspect(root,paths,'A2D2')
        self.assertEqual(len({f['source_id'] for f in spec['frames']}),2)
        self.assertEqual(spec['modalities'],['camera'])
    def test_ambiguous_family_rejected(self):
        with self.assertRaises(a.InvalidUpload): a.detect(['image_2/a.png','trainannot/a.png'])
    def test_invalid_archive_paths_rejected(self):
        for path in ['../escape','/absolute','C:/secret','a/../../b','a:stream','aux.txt','trailing.']:
            with self.subTest(path=path),self.assertRaises(a.InvalidUpload): a.member_path(path)
    def test_case_insensitive_duplicate_rejected(self):
        with self.assertRaises(a.InvalidUpload): self.unpack([('a.txt','a'),('A.txt','b')])
    def test_zip_symlink_rejected(self):
        info=zipfile.ZipInfo('link');info.external_attr=(0o120777<<16)
        with self.assertRaises(a.InvalidUpload): self.unpack([(info,'../outside')])
    def test_tgz_root_and_regular_file(self):
        archive=self.root/'source.tgz'
        with tarfile.open(archive,'w:gz') as tar:
            root=tarfile.TarInfo('./');root.type=tarfile.DIRTYPE;tar.addfile(root)
            item=tarfile.TarInfo('./readme.txt');item.size=3;tar.addfile(item,io.BytesIO(b'abc'))
        self.assertEqual(a.extract(archive,self.root/'expanded'),['readme.txt'])
    def test_nuscenes_hint_does_not_extract_archive(self):
        archive=self.root/'mini.tgz'
        with tarfile.open(archive,'w:gz') as tar:
            item=tarfile.TarInfo('./samples/CAM_FRONT/camera.jpg');item.size=3;tar.addfile(item,io.BytesIO(b'abc'))
        self.assertTrue(a.nuscenes_hint(archive))
        self.assertFalse((self.root/'expanded').exists())
    def test_expanded_limit(self):
        with patch.object(a,'MAX_EXPANDED',3),self.assertRaises(a.InvalidUpload): self.unpack([('big.txt','1234')])


class ResumeTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.override=patch.object(jobs,'JOBS',Path(self.temp.name)/'uploads');self.override.start();jobs.initialize()
    def tearDown(self):
        self.override.stop();self.temp.cleanup()
    def test_insufficient_space_reports_capacity_without_creating_job(self):
        with patch.object(jobs.shutil, 'disk_usage') as usage:
            usage.return_value.free = 7 * 1024**3
            with self.assertRaises(a.InvalidUpload) as raised:
                jobs.create('data.zip', 1024**3)
        self.assertIn('7.00GiB', str(raised.exception))
        self.assertIn('11.00GiB', str(raised.exception))
        with jobs.closing(jobs.db()) as connection:
            self.assertEqual(connection.execute('SELECT count(*) FROM jobs').fetchone()[0], 0)
    def test_parts_can_arrive_out_of_order_and_repeat_without_double_count(self):
        with patch.object(jobs,'CHUNK_BYTES',4):
            job=jobs.create('data.zip',8)
            for index,data in [(1,b'efgh'),(0,b'abcd'),(1,b'efgh')]:
                job=jobs.part(job['id'],index,data,hashlib.sha256(data).hexdigest())
            self.assertEqual(job['received_bytes'],8)
            self.assertEqual(len(job['parts']),2)
            with self.assertRaises(a.InvalidUpload): jobs.part(job['id'],0,b'xxxx',hashlib.sha256(b'xxxx').hexdigest())
    def test_hash_mismatch_never_saves_part(self):
        job=jobs.create('data.zip',4)
        with self.assertRaises(a.InvalidUpload): jobs.part(job['id'],0,b'abcd','0'*64)
        self.assertEqual(jobs.status(job['id'])['received_bytes'],0)
    def test_incomplete_upload_never_enters_worker(self):
        job=jobs.create('data.zip',4)
        with patch.object(jobs.POOL,'submit') as submit,self.assertRaises(a.InvalidUpload): jobs.submit(job['id'])
        submit.assert_not_called()
    def test_restart_keeps_data_and_makes_interrupted_job_retryable(self):
        job=jobs.create('data.zip',4)
        jobs.update(job['id'],status='PROCESSING')
        jobs.initialize()
        self.assertEqual(jobs.status(job['id'])['status'],'FAILED')


class StorageTests(unittest.TestCase):
    def test_checksums_skip_get_and_legacy_readback_detects_corruption(self):
        class Body:
            def __init__(self,data):self.data=data;self.closed=False
            def __enter__(self):return io.BytesIO(self.data)  # StreamingBody context may expose its raw stream.
            def __exit__(self,*args):self.close()
            def iter_chunks(self,size):yield self.data
            def close(self):self.closed=True
        class Client:
            def __init__(self):self.objects={};self.bodies=[];self.corrupt=False;self.legacy=False;self.closed=False;self.bad_checksum=False
            def put_object(self,**kw):
                if kw['Key'] in self.objects:
                    raise ClientError({'Error':{'Code':'PreconditionFailed'},'ResponseMetadata':{'HTTPStatusCode':412}},'PutObject')
                data=kw['Body'].read()
                self.assert_checksum=kw['ChecksumSHA256']==jobs.encoded_sha256(hashlib.sha256(data).hexdigest())
                self.objects[kw['Key']]=data
            def head_object(self,**kw):
                self.checksum_mode=kw['ChecksumMode']
                value={'ContentLength':len(self.objects[kw['Key']]),'ETag':'"identity"'}
                if not self.legacy:
                    value.update(ChecksumSHA256='wrong' if self.bad_checksum else jobs.encoded_sha256(hashlib.sha256(self.objects[kw['Key']]).hexdigest()),ChecksumType='FULL_OBJECT')
                return value
            def get_object(self,**kw):
                assert kw['IfMatch']=='"identity"'
                body=Body(b'bad' if self.corrupt else self.objects[kw['Key']]);self.bodies.append(body);return {'Body':body}
            def close(self):self.closed=True
        with tempfile.TemporaryDirectory() as directory:
            root=Path(directory);path=root/'archives'/'test'/'part.zip';path.parent.mkdir(parents=True);path.write_bytes(b'archive bytes')
            spec={'dataset_key':'test','archives':[{'name':'part.zip','size_bytes':13,'sha256':hashlib.sha256(b'archive bytes').hexdigest(),'s3_key':'uploads/test/part.zip'}]}
            client=Client()
            with patch.object(jobs,'ROOT',root),patch.object(jobs,'s3_client',return_value=client):
                receipt=jobs.store(spec)
                self.assertTrue(receipt['archives'][0]['verified'])
                self.assertTrue(client.assert_checksum)
                self.assertEqual(client.checksum_mode,'ENABLED')
                self.assertEqual(receipt['archives'][0]['verified_download_bytes'],0)
                self.assertEqual(client.bodies,[])
                client.bad_checksum=True
                with self.assertRaises(a.InvalidUpload):jobs.store(spec)
                self.assertEqual(client.bodies,[])  # A mismatch must not be hidden by fallback.
                client.bad_checksum=False;client.legacy=True
                receipt=jobs.store(spec)
                self.assertEqual(receipt['archives'][0]['verification_method'],'legacy_sha256_readback')
                self.assertEqual(receipt['archives'][0]['verified_download_bytes'],13)
                self.assertTrue(all(body.closed for body in client.bodies))
                client.corrupt=True
                with self.assertRaises(a.InvalidUpload):jobs.store(spec)
                self.assertTrue(all(body.closed for body in client.bodies))
                self.assertTrue(client.closed)

    def test_missing_checksum_new_object_and_wrong_size_fail_closed(self):
        from s3_checksums import verify_checksum
        from unittest.mock import Mock
        client=Mock();item={'s3_key':'test','size_bytes':13,'sha256':'0'*64}
        client.head_object.return_value={'ContentLength':13}
        with self.assertRaises(a.InvalidUpload):verify_checksum(client,'bucket',item,'expected','FULL_OBJECT')
        client.head_object.return_value={'ContentLength':12,'ChecksumSHA256':'expected'}
        with self.assertRaises(a.InvalidUpload):verify_checksum(client,'bucket',item,'expected','FULL_OBJECT')
        client.get_object.assert_not_called()

    def test_multipart_checksum_and_source_mutation(self):
        import base64
        from s3_checksums import multipart_sha256,verify_checksum
        from unittest.mock import Mock
        with tempfile.TemporaryDirectory() as directory:
            path=Path(directory)/'source';path.write_bytes(b'abcdefghij')
            full=hashlib.sha256(path.read_bytes()).hexdigest()
            expected=base64.b64encode(hashlib.sha256(b''.join(hashlib.sha256(p).digest() for p in (b'abcd',b'efgh',b'ij'))).digest()).decode()+'-3'
            self.assertEqual(multipart_sha256(path,full,4),expected)
            client=Mock();client.head_object.return_value={'ContentLength':10,'ChecksumSHA256':expected,'ChecksumType':'COMPOSITE'}
            receipt=verify_checksum(client,'bucket',{'s3_key':'test','size_bytes':10},expected,'COMPOSITE')
            self.assertEqual(receipt['verified_download_bytes'],0)
            client.get_object.assert_not_called()
            with self.assertRaises(a.InvalidUpload):verify_checksum(client,'bucket',{'s3_key':'test','size_bytes':10},expected,'FULL_OBJECT')
            path.write_bytes(b'changed')
            with self.assertRaises(a.InvalidUpload):multipart_sha256(path,full,4)


if __name__=='__main__':unittest.main()
