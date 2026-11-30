import { fireEvent, render, screen } from '@testing-library/react';
import { expect, it } from 'vitest';
import { CatalogGtPreview, imageBoxes } from './CatalogGtPreview';
import type { CatalogFrame, CatalogFrameDetail } from './datasets';

const frame: CatalogFrame = {id:25, source_id:'000000091', width:1920, height:1208, sequence:null, image_url:'/image.png', annotation_count:1};
const annotation: CatalogFrameDetail['annotations'][number] = {source_id:'box_0', kind:'BOX_3D', category:'Car', coordinate_frame:'A2D2_NATIVE', origin:'GROUND_TRUTH', payload:{'2d_bbox':[637.6479,688.5201,793.319,752.036]}};

it('uses source image coordinates and lets users select and hide GT', () => {
  const {container} = render(<CatalogGtPreview frame={frame} annotations={[annotation]} />);
  expect(container.querySelector('svg')).toHaveAttribute('viewBox','0 0 1920 1208');
  expect(container.querySelector('rect')).toHaveAttribute('x','637.6479');
  const box = screen.getByRole('button',{name:'정답 1: Car box_0'});
  fireEvent.keyDown(box,{key:'Enter'});
  expect(box).toHaveAttribute('aria-pressed','true');
  expect(screen.getByRole('status')).toHaveTextContent('선택: Car · box_0');
  fireEvent.click(screen.getByRole('checkbox',{name:'GT 2D 박스'}));
  expect(screen.queryByRole('button')).not.toBeInTheDocument();
  expect(container.querySelector('image')).toHaveAttribute('href','/image.png');
});

it('clips partial boxes and rejects malformed, offscreen or non-GT coordinates', () => {
  const make = (bounds: unknown) => ({...annotation,payload:{'2d_bbox':bounds}});
  expect(imageBoxes([make([-10,-20,50,40])],100,100)[0]).toMatchObject({x:0,y:0,w:50,h:40});
  for (const bounds of [[50,50,10,10],[110,10,200,20],[0,0,NaN,20],['0',0,10,20],[0,0,10]]) {
    expect(imageBoxes([make(bounds)],100,100)).toEqual([]);
  }
  expect(imageBoxes([{...annotation,origin:'PREDICTION'}],1920,1208)).toEqual([]);
  expect(imageBoxes([{...annotation,coordinate_frame:'OTHER'}],1920,1208)).toEqual([]);
});
