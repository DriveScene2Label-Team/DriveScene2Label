import { QueryClientProvider, useQuery, useQueryClient } from '@tanstack/react-query';
import { registeredLibraryQuery, type RegisteredDataset } from '@/features/scenes/registeredLibrary';
import { useRemovingDatasets } from '@/features/scenes/StorageManagement';
import { lazy, Suspense, useEffect, useState } from 'react';
import { createBrowserRouter, Navigate, Outlet, RouterProvider, useLocation, useSearchParams } from 'react-router';
import { IconSprite } from '@/components/Icon';
import { ThemeSync } from '@/components/ThemeSync';
import { ToastHost } from '@/components/ToastHost';
import { InstanceWatcher } from '@/features/system/InstanceWatcher';
import { bindQueryClient } from '@/lib/jobs/submissions';
import { springUploads } from './deployment';
import { createQueryClient } from './queryClient';
import { SceneSearchPage } from '@/pages/SceneSearchPage';
import { RouteErrorPage } from './RouteErrorPage';

// Workspace pages carry the camera grid and the Rerun viewer; load them only when needed.
const SceneWorkspacePage = lazy(() => import('@/pages/SceneWorkspacePage'));
const SceneComparePage = lazy(() => import('@/pages/SceneComparePage'));
const LabelEditorPage = lazy(() => import('@/pages/LabelEditorPage'));
const DatasetUploadPage = lazy(() => import('@/pages/DatasetUploadPage'));
const CameraDatasetPage = lazy(() => import('@/pages/CameraDatasetPage'));
const CameraWorkspacePage = lazy(() => import('@/pages/CameraWorkspacePage'));
const DatasetCatalogPage = lazy(() => import('@/pages/DatasetCatalogPage'));
const DatasetDetailPage = lazy(() => import('@/pages/DatasetDetailPage'));
const CameraFramesPage = lazy(() => import('@/pages/CameraFramesPage'));
const NativeFrameLibrary = lazy(() => import('@/pages/NativeFrameLibrary'));
const UploadSchemaPage = lazy(() => import('@/pages/UploadSchemaPage'));

function RouteServices() {
  const { pathname } = useLocation();
  const [params] = useSearchParams();
  const client = useQueryClient();
  const removing = useRemovingDatasets();
  const ids = [params.get('dataset'),params.get('datasetA'),params.get('datasetB'),
    pathname.match(/^\/datasets\/(\d+)\/frames$/)?.[1]].filter(Boolean).map(Number);
  const library = useQuery({...registeredLibraryQuery(), enabled:springUploads && ids.length>0,refetchOnWindowFocus:true});
  useEffect(()=>{
    function removed(event: StorageEvent) {
      if(event.key !== 'ds2l.datasetRemoved' || !event.newValue) return;
      client.setQueryData<RegisteredDataset[]>(registeredLibraryQuery().queryKey,rows=>rows?.filter(d=>d.id!==Number(event.newValue)));
      void client.invalidateQueries({queryKey:['datasets']});
    }
    window.addEventListener('storage',removed);
    return ()=>window.removeEventListener('storage',removed);
  },[client]);
  if(springUploads && ids.length && ids.some(id=>removing.includes(id) || (library.data && !library.isFetching && !library.data.some(row=>row.id===id)))) return <Navigate replace to="/datasets" />;
  if(springUploads && ids.length && library.isPending) return loading;
  // The camera catalog has its own API/cache namespace, independent of nuScenes jobs.
  return <>{!pathname.startsWith('/camera-datasets') && !pathname.startsWith('/datasets') && <InstanceWatcher />}<Outlet /></>;
}

function LegacyLabelRoute() {
  const [params] = useSearchParams();
  return params.has('id') || params.has('job') ? <LabelEditorPage /> : <Navigate to="/uploads" replace />;
}

function SceneEntry() {
  const [params] = useSearchParams();
  const library = useQuery({...registeredLibraryQuery(), enabled: springUploads && params.has('dataset')});
  const entry = library.data?.find(row => row.id === Number(params.get('dataset')));
  if (springUploads && !params.has('dataset') && !params.has('q')) return <Navigate replace to="/datasets" />;
  if (springUploads && params.has('dataset') && library.isPending) return loading;
  if (springUploads && entry && ['camvid-segnet', 'kitti-object-camera', 'a2d2-front', 'inferred-files'].includes(entry.version))
    return <Suspense fallback={loading}><NativeFrameLibrary key={entry.id} entry={entry}/></Suspense>;
  return <SceneSearchPage />;
}

const loading = <div className="page-state" role="status"><span className="spinner" aria-hidden="true" /></div>;

const router = createBrowserRouter([{ element: <RouteServices />, errorElement: <RouteErrorPage />, children: [
  { path: '/', element: <Navigate to={springUploads ? '/datasets' : '/scenes'} replace /> },
  { path: '/scenes', element: <SceneEntry /> },
  { path: '/scenes/:sceneId', element: <Suspense fallback={loading}><SceneWorkspacePage /></Suspense> },
  { path: '/compare', element: <Suspense fallback={loading}><SceneComparePage /></Suspense> },
  { path: '/uploads', element: <Suspense fallback={loading}><DatasetUploadPage /></Suspense> },
  { path: '/labels', element: <Suspense fallback={loading}><LegacyLabelRoute /></Suspense> },
  { path: '/label-files', element: <Suspense fallback={loading}><LabelEditorPage /></Suspense> },
  { path: '/datasets', element: <Suspense fallback={loading}><DatasetCatalogPage /></Suspense> },
  { path: '/datasets/:id/frames', element: <Suspense fallback={loading}><CameraFramesPage /></Suspense> },
  { path: '/datasets/:id/schema', element: <Suspense fallback={loading}><UploadSchemaPage /></Suspense> },
  { path: '/datasets/:catalogId', element: springUploads ? <Navigate to="/scenes" replace /> : <Suspense fallback={loading}><DatasetDetailPage /></Suspense> },
  { path: '/camera-datasets', element: <Navigate to="/datasets" replace /> },
  { path: '/camera-datasets/kitti/frames', element: <Suspense fallback={loading}><CameraDatasetPage /></Suspense> },
  { path: '/camera-datasets/kitti', element: <Suspense fallback={loading}><CameraWorkspacePage /></Suspense> },
  { path: '*', element: <Navigate to="/scenes" replace /> },
]}]);

export function App() {
  const [client] = useState(createQueryClient);
  // Bind after commit: in development StrictMode runs state initializers twice and keeps only one result, so binding
  // inside the initializer could point submissions (job/recording POST follow-ups) at a discarded QueryClient.
  useEffect(() => bindQueryClient(client), [client]);
  return (
    <QueryClientProvider client={client}>
      <IconSprite />
      <ThemeSync />
      <RouterProvider router={router} />
      <ToastHost />
    </QueryClientProvider>
  );
}
