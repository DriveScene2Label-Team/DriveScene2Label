import { useEffect, useId, useRef, useState } from 'react';
import { Icon } from '@/components/Icon';
import { cameraImageUrl, type CameraAnnotation, type CameraFrame } from './api';

export interface ViewOptions {
  frame: CameraFrame;
  selected: number | null;
  hidden: Set<number>;
  showGt: boolean;
  showNames: boolean;
  show2d: boolean;
  showIgnore: boolean;
  onSelect: (id: number) => void;
}

export function CameraView({ frame, selected, hidden, showGt, showNames, show2d, showIgnore, onSelect }: ViewOptions) {
  const url = cameraImageUrl(frame.source_frame_id);
  const clipId = useId();
  const imageRef = useRef<HTMLImageElement>(null);
  const [loaded, setLoaded] = useState<string | null>(null);
  const [failed, setFailed] = useState<string | null>(null);
  const ready = loaded === url && failed !== url;
  useEffect(() => {
    // A cached image can finish before React attaches its load listener on remount.
    if (imageRef.current?.complete && imageRef.current.naturalWidth > 0) setLoaded(url);
  }, [url]);
  return <div className="kitti-camera">
    <div className="kitti-image-container">
    <img ref={imageRef} className="kitti-camera-image" src={url} alt={`KITTI 프레임 ${frame.source_frame_id} 왼쪽 카메라`} draggable={false}
      onLoad={() => { setLoaded(url); setFailed(null); }} onError={() => setFailed(url)} />
    <svg className="kitti-camera-svg" viewBox={`0 0 ${frame.image_width} ${frame.image_height}`} role="group" aria-label={`프레임 ${frame.source_frame_id} 카메라와 정답 박스`}>
      <defs><clipPath id={clipId}><rect width={frame.image_width} height={frame.image_height} /></clipPath></defs>
      <g clipPath={`url(#${clipId})`}>
      {ready && frame.annotations.map((box) => {
        const [x, y, x2, y2] = box.bbox_xyxy;
        if (box.annotation_kind === 'IGNORE_2D') return showIgnore ? <rect key={box.id} x={x} y={y} width={x2 - x} height={y2 - y} className="kitti-ignore" /> : null;
        if (!showGt || hidden.has(box.id)) return null;
        const active = box.id === selected;
        return <g key={box.id} className={`kitti-box${active ? ' is-selected' : ''}`} role="button" tabIndex={0}
          aria-label={`${box.category} 객체 ${box.source_line} 선택`} aria-pressed={active} onClick={() => onSelect(box.id)}
          onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(box.id); } }}>
          <rect x={x} y={y} width={x2 - x} height={y2 - y} className={show2d ? 'kitti-box-2d' : 'kitti-hitbox'} />
          {frame.edges.map(([a, b]) => {
            const from = box.corners?.[a]?.uv, to = box.corners?.[b]?.uv;
            return from && to ? <line key={`${a}-${b}`} x1={from[0]} y1={from[1]} x2={to[0]} y2={to[1]} vectorEffect="non-scaling-stroke" /> : null;
          })}
          {showNames && <text x={Math.max(4, x + 4)} y={Math.max(16, y - 8)}>{box.category}</text>}
        </g>;
      })}
      </g>
    </svg>
    </div>
    {!ready && <div className="kitti-image-state" role="status">{failed === url ? <><Icon name="warn" />이미지를 불러오지 못했어요</> : <><span className="spinner" />이미지 불러오는 중</>}</div>}
    <div className="cam-label"><Icon name="cube" /><span>왼쪽 컬러 카메라</span><span className="ch">CAM 2</span></div>
    <span className="kitti-camera-meta">{frame.image_width} × {frame.image_height}</span>
  </div>;
}

export function BevView({ frame, selected, hidden, showGt, onSelect }: ViewOptions) {
  const boxes = frame.annotations.filter((box) => box.annotation_kind === 'BOX_3D' && !hidden.has(box.id));
  const depth = Math.max(60, Math.ceil(Math.max(0, ...boxes.map((box) => box.bottom_center_xyz?.[2] ?? 0)) / 20) * 20);
  const plot = (box: CameraAnnotation) => box.corners?.slice(0, 4).map(({ xyz }) => `${xyz[0]},${depth - xyz[2]}`).join(' ') ?? '';
  return <div className="kitti-bev">
    <div className="kitti-bev-title"><Icon name="cube" /><b>위에서 본 3D 박스</b><span>카메라 기준 · m</span></div>
    <svg viewBox={`-40 -8 80 ${depth + 18}`} aria-label="3D 정답 박스의 위에서 본 위치">
      {Array.from({ length: depth / 20 + 1 }, (_, i) => i * 20).map((z) => <g key={z}><line x1={-32} y1={depth - z} x2={32} y2={depth - z} className="kitti-grid" /><text x={-37} y={depth - z + 1} className="kitti-grid-label">{z}</text></g>)}
      {[-30, -20, -10, 0, 10, 20, 30].map((x) => <line key={x} x1={x} y1={0} x2={x} y2={depth} className="kitti-grid" />)}
      {showGt && boxes.map((box) => <polygon key={box.id} points={plot(box)} className={`kitti-bev-box${selected === box.id ? ' is-selected' : ''}`}
        vectorEffect="non-scaling-stroke" role="button" tabIndex={0} aria-label={`${box.category} 객체 ${box.source_line} 위치`} aria-pressed={selected === box.id}
        onClick={() => onSelect(box.id)} onKeyDown={(event) => { if (event.key === 'Enter' || event.key === ' ') { event.preventDefault(); onSelect(box.id); } }} />)}
      <path d={`M 0 ${depth - 2} l -1.8 4 h 3.6 Z`} fill="var(--media-accent)" />
    </svg>
    <span className="kitti-bev-note">LiDAR 없이 저장된 3D 박스의 위치를 표시해요.</span>
  </div>;
}
