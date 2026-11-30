import { useState } from 'react';
import type { CatalogFrame, CatalogSegmentationPreview } from './datasets';

export function CatalogMaskPreview({frame, preview}: {frame: CatalogFrame; preview: CatalogSegmentationPreview}) {
  const [visible, setVisible] = useState(true);
  const [opacity, setOpacity] = useState(50);
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [attempt, setAttempt] = useState(0);
  return <>
    <div className="dataset-gt-toolbar">
      <label><input type="checkbox" checked={visible} onChange={event => setVisible(event.target.checked)} />GT 분할 마스크</label>
      <label className="dataset-mask-opacity">불투명도
        <input type="range" min={0} max={100} step={5} value={opacity} disabled={!visible} onChange={event => setOpacity(Number(event.target.value))} />
        <span>{opacity}%</span>
      </label>
    </div>
    <svg className="dataset-gt-image" viewBox={`0 0 ${frame.width} ${frame.height}`} aria-label={`프레임 ${frame.source_id} GT 분할 미리보기`}>
      <image href={frame.image_url} width={frame.width} height={frame.height} />
      <image key={attempt} href={`${preview.url}?attempt=${attempt}`} width={frame.width} height={frame.height}
        aria-label="GT 분할 마스크 이미지" opacity={visible && loadState === 'ready' ? opacity / 100 : 0}
        style={{imageRendering:'pixelated'}} onLoad={() => setLoadState('ready')} onError={() => setLoadState('error')} />
    </svg>
    <div className="dataset-gt-note">
      {loadState === 'error' ? <div role="alert">GT 마스크를 불러오지 못했어요. <button className="btn" onClick={() => {setLoadState('loading');setAttempt(value => value + 1);}}>다시 시도</button></div>
        : <p role="status">{loadState === 'loading' ? 'GT 마스크 불러오는 중' : `원본 GT 마스크 · 이 프레임의 클래스 ${preview.classes.length}종`}</p>}
      <ul className="dataset-mask-legend" aria-label="GT 클래스 범례">{preview.classes.map(item => <li key={item.id} title={`${item.id}: ${item.source_name}`}>
        <span className={item.transparent ? 'is-transparent' : ''} style={{backgroundColor:item.transparent ? 'transparent' : item.color}} aria-hidden="true" />
        {item.name}{item.transparent ? ' (투명)' : ''}
      </li>)}</ul>
      <p>마스크 1장은 이미지 전체의 픽셀별 정답입니다. 미분류 영역은 원본 이미지가 보이도록 투명하게 표시해요.</p>
    </div>
  </>;
}
