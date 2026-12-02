import { useState } from 'react';
import { Link } from 'react-router';
import { searchUrl } from '@/app/urls';
import { DeleteDataButton } from './StorageManagement';
import { sensorLabel, type RegisteredDataset, type SensorKind } from './registeredLibrary';
import './sensorPicker.css';

export function SensorPicker({entries, selected, onDeleteSelected}: {
  entries: RegisteredDataset[]; selected: number | null; onDeleteSelected: () => void;
}) {
  const [filter, setFilter] = useState<SensorKind | 'all'>('all');
  const filtered = entries.filter(d => filter === 'all' || d.sensorKind === filter);
  return <section className="sensor-picker" aria-label="데이터셋 선택">
    <div className="sensor-picker-head"><h2>데이터셋 선택</h2><Link to="/datasets">전체 목록 보기 →</Link></div>
    <div className="sensor-tabs" role="group" aria-label="입력 센서">
      {(['all','lidar','camera',...(entries.some(d => d.sensorKind === 'unknown') ? ['unknown'] as const : [])] as const).map(k =>
        <button key={k} type="button" aria-pressed={filter === k} onClick={() => setFilter(k)}>
          {k === 'all' ? '전체' : sensorLabel[k]} <span>{k === 'all' ? entries.length : entries.filter(d => d.sensorKind === k).length}</span>
        </button>)}
    </div>
    <div className="sensor-strip">{filtered.map(d => <article key={d.id} className="sensor-tile" data-selected={d.id === selected}>
      <Link to={searchUrl(d.id)} aria-current={d.id === selected ? 'true' : undefined}>
        <span className="sensor-kind">{sensorLabel[d.sensorKind]}{d.id === selected && ' · 선택됨'}</span>
        <strong>{d.name}</strong><small>#{d.id} · 씬 {d.sceneCount}개 · {d.hasLabels ? '원본 라벨 있음' : '원본 라벨 없음'}</small>
      </Link>
      {d.canDelete && <DeleteDataButton datasetId={d.id} name={`${d.name} (#${d.id})`} onDeleted={d.id === selected ? onDeleteSelected : undefined}/>}
    </article>)}
    {filtered.length === 0 && <p>이 조건에 맞는 데이터셋이 없어요.</p>}
    </div>
  </section>;
}
