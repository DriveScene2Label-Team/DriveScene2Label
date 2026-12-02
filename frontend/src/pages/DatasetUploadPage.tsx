import { Link } from 'react-router';
import { AppMark } from '@/components/AppMark';
import { MoreMenu } from '@/components/MoreMenu';
import { DatasetUpload } from '@/features/labeling/DatasetUpload';
import { springUploads } from '@/app/deployment';

import { StorageUsage } from '@/features/scenes/StorageManagement';

export default function DatasetUploadPage() {
  const listPath = springUploads ? '/scenes' : '/datasets';
  return <div className="app app--lib">
    <header className="toolbar">
      <div className="tb-left"><AppMark to={listPath} label="DriveScene2Label 데이터 목록" /></div>
      <div />
      <div className="tb-right"><Link className="btn plain" to={listPath}>데이터 목록</Link><MoreMenu workspace={false} /></div>
    </header>
    <main className="library" id="main">
      <div className="upload-page">
        <h1>데이터 업로드</h1>
        <p className="muted">파일 구조를 확인해 데이터 종류와 프레임·센서·라벨을 연결합니다.</p>
        {springUploads && <StorageUsage />}
        <DatasetUpload disabled={false} spring={springUploads} />
        <p className="muted small">이미 올린 데이터는 <Link className="link" to={listPath}>데이터 목록</Link>에서 다시 열 수 있어요.</p>
      </div>
    </main>
  </div>;
}
