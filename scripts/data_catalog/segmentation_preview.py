"""Read-only CamVid/SegNet class-ID visualization; original masks stay unchanged."""
import io

from PIL import Image

# SegNet-Tutorial bb68b64e / Scripts/test_segmentation_camvid.py label_colours order.
CLASSES = (
    ('하늘', 'Sky', (128, 128, 128)),
    ('건물', 'Building', (128, 0, 0)),
    ('기둥', 'Pole', (192, 192, 128)),
    ('도로', 'Road', (128, 64, 128)),
    ('보도', 'Pavement', (60, 40, 222)),
    ('나무', 'Tree', (128, 128, 0)),
    ('표지판', 'SignSymbol', (192, 128, 128)),
    ('울타리', 'Fence', (64, 64, 128)),
    ('차량', 'Car', (64, 0, 128)),
    ('보행자', 'Pedestrian', (64, 64, 0)),
    ('자전거 이용자', 'Bicyclist', (0, 128, 192)),
    ('미분류', 'Unlabelled', (0, 0, 0)),
)


def preview_descriptor(frame):
    if frame['family'] != 'CAMVID':
        return None
    for annotation in frame['annotations']:
        if (annotation['origin'], annotation['kind'], annotation['coordinate_frame']) != ('GROUND_TRUTH', 'SEMANTIC_MASK', 'IMAGE_PIXELS'):
            continue
        payload = annotation['payload']
        asset = next((a for a in frame['assets'] if a['kind'] == 'segmentation' and a['path'] == payload.get('asset_path')), None)
        ids = payload.get('class_ids')
        if asset is None or not isinstance(ids, list) or not ids or any(type(i) is not int or not 0 <= i < len(CLASSES) for i in ids):
            continue
        return {'asset_id': asset['id'], 'url': f'/api/data-catalog/assets/{asset["id"]}/semantic.png',
                'classes': [{'id': i, 'name': CLASSES[i][0], 'source_name': CLASSES[i][1],
                             'color': '#%02x%02x%02x' % CLASSES[i][2], 'transparent': i == 11} for i in sorted(set(ids))]}
    return None


def render_mask(data, width, height):
    with Image.open(io.BytesIO(data)) as mask:
        if mask.mode not in ('L', 'P') or mask.size != (width, height) or width * height > 80_000_000:
            raise ValueError('Invalid class-ID mask dimensions or encoding')
        # P-mode palette colours are not class IDs. Read its indices without an RGB conversion.
        ids = Image.frombytes('L', mask.size, mask.tobytes())
    histogram = ids.histogram()
    if any(histogram[len(CLASSES):]):
        raise ValueError('Unsupported CamVid class ID')
    colored = Image.frombytes('P', ids.size, ids.tobytes())
    colored.putpalette([channel for _, _, rgb in CLASSES for channel in rgb] + [0] * (256 * 3 - len(CLASSES) * 3))
    rgba = colored.convert('RGBA')
    rgba.putalpha(ids.point([0 if i == 11 else 255 for i in range(256)]))
    output = io.BytesIO()
    rgba.save(output, format='PNG')
    return output.getvalue()
