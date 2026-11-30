import { useState } from 'react';
import type { CatalogFrame, CatalogFrameDetail } from './datasets';

type Annotation = CatalogFrameDetail['annotations'][number];

export function imageBoxes(annotations: Annotation[], width: number, height: number) {
  return annotations.flatMap(annotation => {
    if (annotation.origin !== 'GROUND_TRUTH' || annotation.coordinate_frame !== 'A2D2_NATIVE') return [];
    const bounds = annotation.payload['2d_bbox'];
    if (!Array.isArray(bounds) || bounds.length !== 4 || !bounds.every(v => typeof v === 'number' && Number.isFinite(v))) return [];
    const [left, top, right, bottom] = bounds as [number, number, number, number];
    if (left >= right || top >= bottom) return [];
    const x = Math.max(0, left), y = Math.max(0, top);
    const w = Math.min(width, right) - x, h = Math.min(height, bottom) - y;
    return w > 0 && h > 0 ? [{...annotation, x, y, w, h}] : [];
  });
}

export function CatalogGtPreview({frame, annotations}: {frame: CatalogFrame; annotations: Annotation[]}) {
  const [visible, setVisible] = useState(true);
  const [selected, setSelected] = useState<string | null>(null);
  const boxes = imageBoxes(annotations, frame.width, frame.height);
  const selectedBox = boxes.find(box => box.source_id === selected);
  return <>
    <div className="dataset-gt-toolbar">
      <label><input type="checkbox" checked={visible} disabled={!boxes.length} onChange={event => setVisible(event.target.checked)} />GT 2D 박스</label>
      <span>{boxes.length}개 표시 가능 · 원본 정답</span>
    </div>
    <svg className="dataset-gt-image" viewBox={`0 0 ${frame.width} ${frame.height}`} aria-label={`프레임 ${frame.source_id} 정답 박스 미리보기`}>
      <image href={frame.image_url} width={frame.width} height={frame.height} />
      {visible && boxes.map((box, index) => <g key={box.source_id} role="button" tabIndex={0}
        className={`dataset-gt-box${selected === box.source_id ? ' is-selected' : ''}`}
        aria-label={`정답 ${index + 1}: ${box.category ?? '객체'} ${box.source_id}`} aria-pressed={selected === box.source_id}
        onClick={() => setSelected(box.source_id)} onKeyDown={event => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); setSelected(box.source_id); } }}>
        <title>{box.category ?? '객체'} · {box.source_id} · Ground truth</title>
        <rect x={box.x} y={box.y} width={box.w} height={box.h} vectorEffect="non-scaling-stroke" />
        <text x={box.x + 3} y={Math.max(25, box.y - 8)}>{index + 1} {box.category ?? '객체'}</text>
      </g>)}
    </svg>
    <div className="dataset-gt-note" role="status">
      {boxes.length ? (selectedBox ? `선택: ${selectedBox.category ?? '객체'} · ${selectedBox.source_id}` : '박스를 선택하면 객체 이름을 확인할 수 있어요.') : '이 프레임에는 표시 가능한 A2D2 이미지 박스가 없어요.'}
      <p>A2D2 원본의 2D 정답 박스를 표시합니다. 원본 3D 좌표와 객체 속성은 아래에서 확인할 수 있어요.</p>
    </div>
  </>;
}
