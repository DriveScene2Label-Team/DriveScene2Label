import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import { DatasetUpload } from './DatasetUpload';
import { uploadCatalog, type CompletedUpload, type UploadJob } from './catalogUpload';
import { uploadChunks, type UploadedDataset } from './chunkedUpload';
vi.mock('./catalogUpload', () => ({uploadCatalog:vi.fn()}));
vi.mock('./chunkedUpload', () => ({uploadChunks:vi.fn()}));
afterEach(() => vi.resetAllMocks());

function chooseFile(size=1_000_000,name='mixed.zip',spring=false) {
  const client=new QueryClient();
  const invalidate=vi.spyOn(client,'invalidateQueries');
  render(<MemoryRouter><QueryClientProvider client={client}><DatasetUpload disabled={false} spring={spring}/></QueryClientProvider></MemoryRouter>);
  const file=new File(['fixture'],name,{type:'application/zip'});
  Object.defineProperty(file,'size',{value:size});
  fireEvent.change(screen.getByLabelText('원본 데이터 압축 파일'),{target:{files:[file]}});
  fireEvent.click(screen.getByRole('button',{name:'데이터 업로드'}));
  return invalidate;
}
const completed: CompletedUpload={result:{catalog_id:'catalog-3',family:'CAMVID',frame_count:24,created:true},
  metrics:{database_seconds:.4,s3_upload_seconds:1.5},measurement:{total_seconds:3,transfer_seconds:.5,processing_wait_seconds:2.5,sent_bytes:1_000_000,reused_bytes:0}};

it('uploads a camera ZIP to Spring and opens the registered scenes', async () => {
  let finish!: (value: UploadedDataset) => void;
  vi.mocked(uploadChunks).mockImplementation((_file,_progress,transferred) => {
    transferred();
    return new Promise(resolve => { finish=resolve; });
  });
  const invalidate=chooseFile(3_000,'camera.zip',true);
  expect(screen.getByRole('status')).toHaveTextContent('서버에서 데이터셋을 준비');
  expect(uploadCatalog).not.toHaveBeenCalled();
  await act(async () => finish({ datasetId:17, sceneCount:1 }));
  expect(screen.getByRole('link',{name:'등록된 씬 열기'})).toHaveAttribute('href','/scenes?dataset=17');
  expect(invalidate).toHaveBeenCalledWith({queryKey:['datasets'],refetchType:'all'});
});

it('routes automatically detected datasets to their catalog and invalidates both lists',async () => {
  vi.mocked(uploadCatalog).mockResolvedValue(completed);
  const invalidate=chooseFile();
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('CAMVID'));
  expect(screen.getByRole('link',{name:'등록된 데이터셋 열기'})).toHaveAttribute('href','/datasets/catalog-3');
  expect(invalidate).toHaveBeenCalledWith({queryKey:['data-catalog']});
  expect(invalidate).toHaveBeenCalledWith({queryKey:['datasets']});
  expect(screen.getByRole('status')).toHaveTextContent('전체 3.00초');
});
it('shows transfer and server matching as separate phases',async () => {
  let finish!: (value:CompletedUpload)=>void;
  vi.mocked(uploadCatalog).mockImplementation((_file,progress,processing) => {
    progress({loaded:500_000,total:1_000_000,bytesPerSecond:500_000});
    return new Promise(resolve => {finish=value => {processing({family:'A2D2',phase:'RDS 등록'} as UploadJob);resolve(value);};});
  });
  chooseFile();
  expect(screen.getByRole('progressbar')).toHaveAttribute('value','50');
  expect(screen.queryByRole('link',{name:'등록된 데이터셋 열기'})).not.toBeInTheDocument();
  await act(async () => finish(completed));
  expect(screen.getByRole('status')).toHaveTextContent('등록했습니다');
});
it('reports duplicate matching without claiming a new dataset',async () => {
  vi.mocked(uploadCatalog).mockResolvedValue({...completed,result:{...completed.result,created:false}});
  chooseFile();
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('기존 데이터셋에 연결'));
});
it('shows validation failure without registration success',async () => {
  vi.mocked(uploadCatalog).mockRejectedValue(new Error('대응 카메라 프레임이 없습니다'));
  chooseFile();
  await waitFor(() => expect(screen.getByRole('alert')).toHaveTextContent('대응 카메라'));
  expect(screen.queryByRole('link',{name:'등록된 데이터셋 열기'})).not.toBeInTheDocument();
});
it.each([[5_000_000_001,'large.zip'],[100,'data.7z'],[0,'empty.zip']])('rejects invalid input before sending', (size,name) => {
  chooseFile(size as number,name as string);
  expect(screen.getByRole('alert')).toBeInTheDocument();
  expect(uploadCatalog).not.toHaveBeenCalled();
});
it.each(['mini.tgz','mini.tar.gz'])('keeps %s supported',async name => {
  vi.mocked(uploadCatalog).mockResolvedValue({...completed,result:{catalog_id:'nuscenes-22',family:'NUSCENES',scene_count:10,created:true}});
  chooseFile(100,name);
  await waitFor(() => expect(screen.getByRole('status')).toHaveTextContent('10개 씬'));
});
