"""Keep eroded scene masks in CUDA memory until the real VESPA 3D stage."""
import numpy as np
import torch
import torch.nn.functional as F


@torch.inference_mode()
def pack_masks(objects, kernel_size, iterations):
    """Binary min-pooling matches OpenCV erosion with a rectangular odd kernel and neutral border."""
    if kernel_size < 1 or kernel_size % 2 == 0:
        raise ValueError("Expected positive odd erosion kernel")
    masks = torch.from_numpy(np.stack([o.mask for o in objects])).to("cuda")
    background = (~masks).to(torch.float32).unsqueeze(1)
    for _ in range(iterations):
        # A pair of 1-D max filters has the same support as the rectangular kernel.
        background = F.max_pool2d(background, (1, kernel_size), stride=1, padding=(0, kernel_size // 2))
        background = F.max_pool2d(background, (kernel_size, 1), stride=1, padding=(kernel_size // 2, 0))
    eroded = (background[:, 0] == 0).byte()
    eroded = F.pad(eroded, (0, (-eroded.shape[-1]) % 8))
    packed = torch.zeros_like(eroded[..., ::8], memory_format=torch.contiguous_format)
    for bit in range(8):
        packed.bitwise_or_(eroded[..., bit::8] << bit)
    return packed


def point_memberships(packed, uv, visible, height, width):
    # Match upstream's floating-point projection and floor(x + 0.5) convention.
    xy = np.floor(uv[visible] + 0.5).astype(np.int32)
    x = torch.as_tensor(xy[:, 0].clip(0, width - 1), device="cuda", dtype=torch.long)
    y = torch.as_tensor(xy[:, 1].clip(0, height - 1), device="cuda", dtype=torch.long)
    return ((packed[:, y, x // 8] >> (x % 8).byte()) & 1).bool().cpu().numpy()


def check_against_opencv(kernel_size, iterations):
    import cv2
    from types import SimpleNamespace
    h, w = 37, 53
    yy, xx = np.indices((h, w))
    objects = [SimpleNamespace(mask=mask) for mask in
               (np.ones((h, w), bool), (xx < 30) & (yy > 6), (xx + yy) % 19 > 2)]
    packed = pack_masks(objects, kernel_size, iterations)
    xy = np.stack((xx, yy), axis=-1).reshape(-1, 2).astype(float)
    visible = np.ones(len(xy), dtype=bool)
    actual = point_memberships(packed, xy, visible, h, w).reshape(-1, h, w)
    kernel = np.ones((kernel_size, kernel_size), np.uint8)
    for obj, mask in zip(objects, actual, strict=True):
        expected = cv2.erode(obj.mask.astype(np.uint8), kernel, iterations=iterations)
        np.testing.assert_array_equal(mask, expected)


def reproject_scene(scene, cfg, out_dir, masks):
    """Populate the normal per-frame cache, retaining upstream calibration, filtering and fitting."""
    from src.image import segmentation_reprojection as impl

    vis_cfg = cfg.get("visibility_filter") or {}
    extents = {}
    frames = []
    for i, frame in enumerate(scene.frames):
        if frame.camera_bg_segmentations is not None or frame.lidar_bg_mask is not None:
            raise ValueError("This benchmark uses the object-only p_final configuration")
        path = out_dir / f"{scene.name}_{i}.npz"
        if path.exists():
            raise FileExistsError(path)
        seg_masks, confidences, labels, boxes, cams, indices = [], [], [], [], [], []
        scene_objects = []
        for cam in scene.ego_to_camera:
            objects = frame.camera_segmentations[cam]
            if not objects:
                continue
            h, w = objects[0].mask.shape
            calib = (frame.lidar, frame.world_to_ego, frame.world_to_ego_camframe[cam][None],
                     scene.camera_to_image[cam][None], scene.ego_to_camera[cam][None], scene.ego_to_lidar)
            _, uv, visible = impl._reproject_pointcloud_to_image(*calib, np.array([[h, w]]))
            packed = masks.pop((frame.sample_token, cam))
            memberships = point_memberships(packed, uv, visible, h, w)
            host_packed = packed.cpu().numpy()
            if vis_cfg.get("enabled"):
                depth = impl.camera_depth(*calib)
            for j, (obj, membership) in enumerate(zip(objects, memberships, strict=True)):
                selected = visible.copy()
                selected[visible] = membership
                if not np.any(selected):
                    continue
                if vis_cfg.get("enabled"):
                    label = str(obj.label)
                    if label not in extents:
                        extents[label] = impl.class_max_extent(impl.get_common_object_infos_sam([label]), label)
                    ids = np.flatnonzero(selected)
                    keep = impl.filter_object_points(depth[ids], uv[ids], extents[label],
                           cell_px=int(vis_cfg.get("cell_px", 8)),
                           occlusion_margin_m=float(vis_cfg.get("occlusion_margin_m", 1.5)),
                           near_percentile=float(vis_cfg.get("near_percentile", 5.0)))
                    selected[ids[~keep]] = False
                points = frame.lidar[selected]
                box, dims = impl.fit_bounding_box_to_lidar(points)
                box, dims = impl.get_touchground_bbox(box, dims, frame.cone_grounds)
                boxes.append((box, dims))
                seg_masks.append(selected)
                confidences.append(obj.score)
                labels.append(obj.label)
                cams.append(cam)
                indices.append(j)
                eroded = np.unpackbits(host_packed[j], axis=1, count=w, bitorder="little").view(np.bool_)
                scene_objects.append(impl.Object(lidar_cluster=points, bbox_to_lidar=box, bbox_dims=dims,
                                     sam_label=str(obj.label), sam_confidence=obj.score,
                                     cam_masks_source=[str(cam)], cam_masks=[eroded]))
        np.savez_compressed(path, seg_masks=seg_masks, seg_confidences=confidences, seg_labels=labels,
                            bboxes=np.array(boxes, dtype=object), cameras=cams, cam_seg_idxs=indices,
                            allow_pickle=True)
        frames.append(frame.with_objects(scene_objects))
    if masks:
        raise RuntimeError("Unconsumed camera masks in projection")
    return scene.with_new_frames(frames)
