import unittest
from catalog import calibration, labels


class GeometryTests(unittest.TestCase):
    def test_calibration_accepts_blank_separator_lines(self):
        sizes = {'P0':12,'P1':12,'P2':12,'P3':12,'R0_rect':9,'Tr_velo_to_cam':12,'Tr_imu_to_velo':12}
        text = '\n\n'.join(k + ': ' + ' '.join(['1'] * n) for k,n in sizes.items()) + '\n\n'
        self.assertEqual(set(calibration(text)), set(sizes))

    def test_bottom_center_conversion_preserves_camera_y_axis(self):
        box = labels('Car 0.1 1 -0.2 10 20 100 80 2 1.8 4 3 1.5 20 0.7')[0]
        self.assertEqual(box['bottom_center_xyz'], [3, 1.5, 20])
        self.assertEqual(box['geometric_center_xyz'], [3, 0.5, 20])
        self.assertEqual(box['dimensions_hwl'], [2, 1.8, 4])
        self.assertEqual(box['rotation_y'], 0.7)

    def test_dontcare_is_only_an_ignore_region(self):
        box = labels('DontCare -1 -1 -10 10 20 100 80 -1 -1 -1 -1000 -1000 -1000 -10')[0]
        self.assertEqual(box['annotation_kind'], 'IGNORE_2D')
        self.assertIsNone(box['dimensions_hwl'])
        self.assertIsNone(box['geometric_center_xyz'])
        self.assertIsNone(box['rotation_y'])
        self.assertEqual(box['bbox_xyxy'], [10, 20, 100, 80])

    def test_invalid_geometry_and_nonfinite_values_fail(self):
        for raw in ['Car 0 0 0 10 20 100 80 -1 2 4 0 1 10 0',
                    'Car 0 0 0 10 20 100 80 1 2 4 0 1 -10 0',
                    'Car 0 0 nan 10 20 100 80 1 2 4 0 1 10 0',
                    'Car 0 0 0 100 20 10 80 1 2 4 0 1 10 0']:
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                labels(raw)

    def test_missing_and_malformed_calibration_fail(self):
        for text in ['P2: 1 2 3', 'P2: ' + ' '.join(['1'] * 12)]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                calibration(text)


if __name__ == '__main__':
    unittest.main()
