import hashlib
import io
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch

from PIL import Image

from segmentation_preview import CLASSES, preview_descriptor, render_mask


def png(image):
    output = io.BytesIO()
    image.save(output, format='PNG')
    return output.getvalue()


class SegmentationPreviewTests(unittest.TestCase):
    def test_l_and_p_indices_map_to_source_colors_without_changing_mask(self):
        for mode in ('L', 'P'):
            with self.subTest(mode=mode):
                mask = Image.frombytes(mode, (12, 1), bytes(range(12)))
                if mode == 'P':
                    mask.putpalette([255] * 768)  # Deliberately unrelated palette: indices remain authoritative.
                data = png(mask)
                before = hashlib.sha256(data).hexdigest()
                with Image.open(io.BytesIO(render_mask(data, 12, 1))) as result:
                    self.assertEqual(result.size, (12, 1))
                    self.assertEqual(result.mode, 'RGBA')
                    for class_id, (_, _, rgb) in enumerate(CLASSES):
                        self.assertEqual(result.getpixel((class_id, 0)), (*rgb, 0 if class_id == 11 else 255))
                self.assertEqual(hashlib.sha256(data).hexdigest(), before)

    def test_wrong_size_mode_and_class_are_rejected(self):
        for data, width, height in ((png(Image.new('L', (2, 2))), 3, 2),
                                    (png(Image.new('RGB', (2, 2))), 2, 2),
                                    (png(Image.new('L', (2, 2), 12)), 2, 2)):
            with self.assertRaises(ValueError):
                render_mask(data, width, height)

    def test_preview_requires_same_frame_gt_asset_and_known_class_ids(self):
        frame = {'family':'CAMVID', 'assets':[{'id':2,'kind':'segmentation','path':'trainannot/a.png'}],
                 'annotations':[{'origin':'GROUND_TRUTH','kind':'SEMANTIC_MASK','coordinate_frame':'IMAGE_PIXELS',
                                 'payload':{'asset_path':'trainannot/a.png','class_ids':[3,8,11]}}]}
        preview = preview_descriptor(frame)
        self.assertEqual(preview['url'], '/api/data-catalog/assets/2/semantic.png')
        self.assertEqual([item['source_name'] for item in preview['classes']], ['Road','Car','Unlabelled'])
        self.assertTrue(preview['classes'][-1]['transparent'])
        frame['annotations'][0]['origin'] = 'PREDICTION'
        self.assertIsNone(preview_descriptor(frame))
        frame['annotations'][0]['origin'] = 'GROUND_TRUTH'
        frame['annotations'][0]['payload']['asset_path'] = 'another-frame.png'
        self.assertIsNone(preview_descriptor(frame))
        frame['annotations'][0]['payload'].update(asset_path='trainannot/a.png',class_ids=[12])
        self.assertIsNone(preview_descriptor(frame))

    def test_asset_route_keeps_original_bytes_and_checks_hash_before_rendering(self):
        import catalog_api
        data = png(Image.new('L', (2, 2), 3))
        asset = {'path':'mask.png','kind':'segmentation','content_type':'image/png','sha256':hashlib.sha256(data).hexdigest(),
                 'size_bytes':len(data),'dataset_key':'sample','family':'CAMVID','width':2,'height':2,'is_gt_mask':True}
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            source = root/'restored/sample/mask.png'
            source.parent.mkdir(parents=True)
            source.write_bytes(data)
            with patch.object(catalog_api,'ROOT',root), patch.object(catalog_api.CACHE,'load',return_value=asset):
                self.assertEqual(catalog_api.asset_bytes(2), (data,'image/png'))
                colored, content_type = catalog_api.asset_bytes(2, semantic=True)
                self.assertEqual(content_type,'image/png')
                with Image.open(io.BytesIO(colored)) as result:
                    self.assertEqual(result.getpixel((0,0)), (*CLASSES[3][2],255))
                asset['is_gt_mask'] = False
                self.assertIsNone(catalog_api.asset_bytes(2, semantic=True))
                asset['is_gt_mask'] = True
                source.write_bytes(data[:-1]+b'x')
                with self.assertRaisesRegex(ValueError,'hash mismatch'):
                    catalog_api.asset_bytes(2, semantic=True)


if __name__ == '__main__':
    unittest.main()
