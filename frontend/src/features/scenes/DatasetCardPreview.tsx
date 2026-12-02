import { useState } from 'react';
import { Icon } from '@/components/Icon';
import type { CatalogCard } from './catalogCards';

export function DatasetCardPreview({card}: {card: CatalogCard}) {
  const [failedUrl, setFailedUrl] = useState<string | null>(null);
  const photo = card.frames > 0 && card.thumbnail !== failedUrl ? card.thumbnail : null;
  return <div className="catalog-preview">
    {photo && <img src={photo} alt={card.title+' 첫 씬의 카메라 사진'} loading="lazy" decoding="async"
      onError={() => setFailedUrl(photo)}/>}
    <div className="catalog-preview-top">
      <span className="catalog-family">{card.family}</span>
      <span className={card.frames ? 'catalog-status' : 'catalog-status is-empty'}>
        {card.frames > 0 && <Icon name="check"/>}{card.frames ? '적재 완료' : '빈 데이터셋'}
      </span>
    </div>
    {!photo && <span className="catalog-preview-caption">{!card.frames ? '등록된 프레임 없음' :
      card.thumbnail && card.thumbnail===failedUrl ? '사진을 불러오지 못했어요' : '카메라 사진 없음'}</span>}
  </div>;
}
