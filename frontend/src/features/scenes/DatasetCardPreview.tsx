import { useState, type ReactNode } from 'react';
import { Icon } from '@/components/Icon';
import type { CatalogCard } from './catalogCards';

function LidarPreview() {
  const rings: [number, string][] = [[28, "#5EEAD4"], [48, "#38BDF8"], [70, "#60A5FA"], [94, "#818CF8"], [120, "rgba(129,140,248,.6)"], [148, "rgba(129,140,248,.35)"]];
  const boxes = [[120, 110, 30, 18], [330, 120, 30, 18], [300, 90, 22, 14]];
  return (
    <>
      <rect width="520" height="170" fill="#0B1120" />
      {rings.map(([r, c], i) => (
        <ellipse key={i} cx="260" cy="150" rx={r * 1.9} ry={r * 0.62}
          style={{ fill: "none", stroke: c, strokeWidth: 2.2, strokeDasharray: `1.5 ${4 + i}`, strokeLinecap: "round" }} />
      ))}
      {boxes.map(([x, y, w, h], i) => (
        <g key={i} transform={`translate(${x} ${y})`}>
          <path d={`M0 0h${w}v${h}h-${w}z`} style={{ fill: "rgba(251,146,60,.12)", stroke: "#FB923C", strokeWidth: 1.6 }} />
          <path d={`M0 0l8 -6h${w}l-8 6M${w} 0l8 -6v${h}l-8 6`} style={{ fill: "none", stroke: "#FB923C", strokeWidth: 1.2, opacity: 0.8 }} />
        </g>
      ))}
      <rect x="250" y="140" width="20" height="22" rx="4" fill="#F8FAFC" />
    </>
  );
}
function RoadBase({ children }: { children: ReactNode }) {
  return (
    <>
      <rect width="520" height="170" fill="#0E1628" />
      <path d="M0 90H520V170H0z" fill="#131D33" />
      <path d="M232 90L40 170M288 90L480 170" style={{ fill: "none", stroke: "rgba(226,232,240,.35)", strokeWidth: 2 }} />
      <path d="M260 92V170" style={{ fill: "none", stroke: "rgba(250,204,21,.55)", strokeWidth: 2, strokeDasharray: "8 10" }} />
      {children}
    </>
  );
}
function BoxPreview() {
  return (
    <RoadBase>
      {[[120, 118, 1.3], [300, 108, 1], [208, 100, 0.7], [380, 128, 1.5]].map(([x, y, s], i) => (
        <g key={i} transform={`translate(${x} ${y}) scale(${s})`}>
          <path d="M0 0h40v26h-40z" style={{ fill: "rgba(74,222,128,.10)", stroke: "#4ADE80", strokeWidth: 1.6 }} />
          <path d="M0 0l10 -8h40l-10 8M40 0l10 -8v26l-10 8" style={{ fill: "none", stroke: "#4ADE80", strokeWidth: 1.3 }} />
        </g>
      ))}
    </RoadBase>
  );
}
function SegPreview() {
  return (
    <>
      <rect width="520" height="170" fill="#6E8FCB" />
      <path d="M0 30L70 20V100H0z" fill="#6B6B6B" />
      <path d="M70 40H170V100H70z" fill="#8A7356" />
      <path d="M360 26H450V100H360z" fill="#6B6B6B" />
      <path d="M450 46H520V100H450z" fill="#8A7356" />
      <path d="M170 60c20-30 50-30 70 0v40h-70z" fill="#6B8E23" />
      <path d="M300 56c18-26 46-26 60 0v44h-60z" fill="#6B8E23" />
      <path d="M0 100H520V170H0z" fill="#7F5A8A" />
      <path d="M0 100H90L0 140z M520 100H430L520 140z" fill="#C26FA0" />
      <path d="M190 110h70v28h-70z" fill="#3B5BDB" />
      <path d="M330 104h36v20h-36z" fill="#3B5BDB" />
      <path d="M120 96h8v24h-8z" fill="#DC2626" />
    </>
  );
}

export function DatasetCardPreview({ card }: { card: CatalogCard }) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const photo = card.frames > 0 && card.thumbnail && card.thumbnail !== failedUrl ? card.thumbnail : null;
  const mask = card.tags.includes('분할 마스크');
  const boxes = card.tags.includes('3D 박스');
  const available = card.frames > 0 && card.sensor !== 'unknown';
  let caption = card.frames ? '센서 미확인' : '등록된 프레임 없음';
  if (photo) caption = '카메라 프레임';
  else if (available) caption = card.sensor === 'lidar' ? 'LiDAR 점군 · 구성 예시' : mask ? '분할 마스크 · 구성 예시' : boxes ? '카메라 · 3D 박스 구성 예시' : '카메라 · 구성 예시';
  return <div className="catalog-preview">
    {photo ? <img src={photo} alt="" loading="lazy" onError={() => setFailedUrl(photo)} /> : available &&
      <svg viewBox="0 0 520 170" preserveAspectRatio="xMidYMid slice" aria-hidden="true">
        {card.sensor === 'lidar' ? <LidarPreview /> : mask ? <SegPreview /> : boxes ? <BoxPreview /> : <RoadBase>{null}</RoadBase>}
      </svg>}
    <div className="catalog-preview-top"><span className="catalog-family">{card.family}</span>
      <span className={card.frames ? 'catalog-status' : 'catalog-status is-empty'}>{card.frames > 0 && <Icon name="check" />}{card.frames ? '적재 완료' : '빈 데이터셋'}</span>
    </div>
    <span className="catalog-preview-caption">{caption}</span>
  </div>;
}
