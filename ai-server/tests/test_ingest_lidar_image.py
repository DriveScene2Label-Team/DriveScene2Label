"""LiDAR file conversion and K-consistent image preparation (ingest/lidar_io.py, ingest/image_ops.py)."""
import sys
from pathlib import Path

import cv2
import numpy as np
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from ingest.image_ops import prepare_image  # noqa: E402
from ingest.lidar_io import read_points, write_bin  # noqa: E402
from ingest.model import CameraCalib, IngestError  # noqa: E402

XYZ = np.array([[1.0, 2.0, 3.0], [-4.5, 0.25, 1.5], [10.0, -3.0, 0.5]], dtype=np.float32)


def write_pcd(path, binary, fields=("x", "y", "z")):
    header = (f"# .PCD v0.7\nVERSION 0.7\nFIELDS {' '.join(fields)}\nSIZE {' '.join('4' * len(fields))}\n"
              f"TYPE {' '.join('F' * len(fields))}\nCOUNT {' '.join('1' * len(fields))}\nWIDTH {len(XYZ)}\nHEIGHT 1\n"
              f"VIEWPOINT 0 0 0 1 0 0 0\nPOINTS {len(XYZ)}\nDATA {'binary' if binary else 'ascii'}\n")
    data = XYZ if len(fields) == 3 else np.hstack([XYZ, np.full((len(XYZ), 1), 7, np.float32)])
    with open(path, "wb") as f:
        f.write(header.encode())
        if binary:
            f.write(data.astype("<f4").tobytes())
        else:
            f.write("\n".join(" ".join(str(v) for v in row) for row in data).encode() + b"\n")


def test_kitti_bin_gets_ring_zero(tmp_path):
    kitti = np.hstack([XYZ, np.full((3, 1), 0.5, np.float32)])
    kitti.tofile(tmp_path / "k.bin")
    pts = read_points(tmp_path / "k.bin")
    assert pts.shape == (3, 5) and pts.dtype == np.float32
    assert np.allclose(pts[:, :3], XYZ) and np.allclose(pts[:, 3], 0.5) and np.all(pts[:, 4] == 0)


def test_nuscenes_bin_round_trip(tmp_path):
    nus = np.hstack([XYZ, np.full((3, 1), 9, np.float32), np.array([[1], [5], [31]], np.float32)])
    write_bin(nus, tmp_path / "n.bin")
    assert np.array_equal(read_points(tmp_path / "n.bin"), nus)


@pytest.mark.parametrize("binary", [False, True])
def test_ascii_and_binary_pcd_without_intensity(tmp_path, binary):
    write_pcd(tmp_path / "p.pcd", binary)
    pts = read_points(tmp_path / "p.pcd")
    assert pts.shape == (3, 5)
    assert np.allclose(pts[:, :3], XYZ, atol=1e-6) and np.all(pts[:, 3:] == 0)


def test_pcd_intensity_kept(tmp_path):
    write_pcd(tmp_path / "p.pcd", True, ("x", "y", "z", "intensity"))
    assert np.allclose(read_points(tmp_path / "p.pcd")[:, 3], 7)


def test_ambiguous_bin_length_rejected(tmp_path):
    np.zeros(7, np.float32).tofile(tmp_path / "bad.bin")  # 28 bytes: neither N x 4 nor N x 5 floats
    with pytest.raises(IngestError) as e:
        read_points(tmp_path / "bad.bin")
    assert e.value.code == "INGEST_LIDAR_FORMAT"


def test_npy_xyz(tmp_path):
    np.save(tmp_path / "p.npy", XYZ.astype(np.float64))
    pts = read_points(tmp_path / "p.npy")
    assert pts.shape == (3, 5) and np.allclose(pts[:, :3], XYZ)


def cam(width, height, fx, cx, cy, dist=None):
    K = np.array([[fx, 0, cx], [0, fx, cy], [0, 0, 1]], dtype=float)
    return CameraCalib("CAM_FRONT", K, dist, width, height, [0, 0, 0], [1, 0, 0, 0])


def project(K, p):
    uvw = K @ p
    return uvw[:2] / uvw[2]


def test_resize_scales_K(tmp_path):
    cv2.imwrite(str(tmp_path / "big.jpg"), np.zeros((2160, 3840, 3), np.uint8))
    c = cam(3840, 2160, 2000.0, 1920.0, 1080.0)
    K, scale = prepare_image(tmp_path / "big.jpg", tmp_path / "out.jpg", c)
    assert scale == pytest.approx(0.5)
    assert cv2.imread(str(tmp_path / "out.jpg")).shape[:2] == (1080, 1920)
    # Pixel-centre convention of cv2.resize: u' + 0.5 = (u + 0.5) * s
    assert K[0, 0] == pytest.approx(1000) and K[0, 2] == pytest.approx(959.75)
    p = np.array([3.0, -1.0, 20.0])
    assert np.allclose(project(K, p), (project(c.K, p) + 0.5) * 0.5 - 0.5, atol=1e-6)


def test_unicode_sensor_paths(tmp_path):
    folder = tmp_path / "주행 데이터"
    folder.mkdir()
    ok, encoded = cv2.imencode(".png", np.zeros((48,64,3),np.uint8))
    assert ok
    (folder / "전방.png").write_bytes(encoded.tobytes())
    prepare_image(folder / "전방.png", folder / "결과.jpg", cam(64,48,50,32,24))
    assert cv2.imdecode(np.fromfile(folder / "결과.jpg",dtype=np.uint8),cv2.IMREAD_COLOR).shape == (48,64,3)


def test_small_image_untouched(tmp_path):
    cv2.imwrite(str(tmp_path / "s.jpg"), np.zeros((900, 1600, 3), np.uint8))
    c = cam(1600, 900, 1266.0, 816.0, 492.0)
    K, scale = prepare_image(tmp_path / "s.jpg", tmp_path / "o.jpg", c)
    assert scale == 1.0 and np.array_equal(K, c.K)
    assert cv2.imread(str(tmp_path / "o.jpg")).shape[:2] == (900, 1600)


def test_undistort_changes_K_and_keeps_size(tmp_path):
    img = np.zeros((900, 1600, 3), np.uint8)
    img[::50] = 255
    cv2.imwrite(str(tmp_path / "d.jpg"), img)
    c = cam(1600, 900, 1000.0, 800.0, 450.0, dist=np.array([-0.3, 0.1, 0, 0, 0]))
    K, scale = prepare_image(tmp_path / "d.jpg", tmp_path / "u.jpg", c)
    assert scale == 1.0 and not np.allclose(K, c.K)
    assert cv2.imread(str(tmp_path / "u.jpg")).shape[:2] == (900, 1600)


def test_image_size_must_match_rig(tmp_path):
    cv2.imwrite(str(tmp_path / "s.jpg"), np.zeros((100, 100, 3), np.uint8))
    with pytest.raises(IngestError) as e:
        prepare_image(tmp_path / "s.jpg", tmp_path / "o.jpg", cam(1600, 900, 1266.0, 816.0, 492.0))
    assert e.value.code == "INGEST_IMAGE_SIZE"
