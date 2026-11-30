import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { CatalogMaskPreview } from './CatalogMaskPreview';
import type { CatalogFrame, CatalogSegmentationPreview } from './datasets';

const frame: CatalogFrame = {id:1,source_id:'0001TP_006690',width:480,height:360,sequence:null,image_url:'/camera.png',annotation_count:1};
const preview: CatalogSegmentationPreview = {asset_id:2,url:'/api/data-catalog/assets/2/semantic.png',classes:[
  {id:3,name:'도로',source_name:'Road',color:'#804080',transparent:false},
  {id:11,name:'미분류',source_name:'Unlabelled',color:'#000000',transparent:true},
]};

it('aligns the mask with the image, changes opacity and toggles without hiding the source', () => {
  const {container} = render(<CatalogMaskPreview frame={frame} preview={preview} />);
  const mask = screen.getByLabelText('GT 분할 마스크 이미지');
  expect(container.querySelector('svg')).toHaveAttribute('viewBox','0 0 480 360');
  expect(mask).toHaveAttribute('width','480');
  expect(screen.getByRole('status')).toHaveTextContent('불러오는 중');
  fireEvent.load(mask);
  expect(mask).toHaveAttribute('opacity','0.5');
  expect(screen.getByRole('status')).toHaveTextContent('클래스 2종');
  expect(screen.getByRole('list',{name:'GT 클래스 범례'})).toHaveTextContent('도로');
  expect(screen.getByText('미분류 (투명)')).toBeInTheDocument();
  fireEvent.change(screen.getByRole('slider',{name:/불투명도/}),{target:{value:'75'}});
  expect(mask).toHaveAttribute('opacity','0.75');
  fireEvent.click(screen.getByRole('checkbox',{name:'GT 분할 마스크'}));
  expect(mask).toHaveAttribute('opacity','0');
  expect(screen.getByRole('slider')).toBeDisabled();
  expect(container.querySelector('image')).toHaveAttribute('href','/camera.png');
});

it('reports a failed mask and retries instead of presenting it as loaded', () => {
  render(<CatalogMaskPreview frame={frame} preview={preview} />);
  fireEvent.error(screen.getByLabelText('GT 분할 마스크 이미지'));
  expect(screen.getByRole('alert')).toHaveTextContent('불러오지 못했어요');
  fireEvent.click(screen.getByRole('button',{name:'다시 시도'}));
  const retried = screen.getByLabelText('GT 분할 마스크 이미지');
  expect(retried).toHaveAttribute('href',preview.url+'?attempt=1');
  fireEvent.load(retried);
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  expect(retried).toHaveAttribute('opacity','0.5');
});
