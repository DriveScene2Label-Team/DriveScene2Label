import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react';
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { CSS2DObject, CSS2DRenderer } from 'three/addons/renderers/CSS2DRenderer.js';
import { LineMaterial } from 'three/addons/lines/LineMaterial.js';
import { LineSegments2 } from 'three/addons/lines/LineSegments2.js';
import { LineSegmentsGeometry } from 'three/addons/lines/LineSegmentsGeometry.js';
import { CUBOID_EDGES, CUBOID_TRIANGLES, cuboidAnchors, groundLevel, type Vec3 } from './geometry';

/** A cuboid of the 3D view. `index` is the original prediction label index (review identity, FR-05). */
export interface WorldBox {
  key: string; kind: 'gt' | 'pred'; name: string; corners: Vec3[];
  index?: number; selected?: boolean; deleted?: boolean;
}
export type WorldView = 'chase' | 'top' | 'camera';

const COLORS = { gt: 0x53e2a5, pred: 0x49a2ff, selected: 0xffffff, deleted: 0x8b97a3, background: 0x16232c, grid: 0x2c3e4b };
const VIEWS: Record<WorldView, { position: Vec3; target: Vec3 }> = {
  chase: { position: [-7, 0, 6], target: [14, 0, 0] },
  top: { position: [19, 0, 58], target: [20, 0, 0] },
  camera: { position: [0, 0, 0.05], target: [20, 0, 0] },
};
const CLICK_SLOP = 5;

interface Props {
  /** Interleaved xyz in the camera-view frame, or null without LiDAR. */
  points: Float32Array | null;
  boxes: WorldBox[];
  names: boolean;
  /** Called with the picked prediction index; absent while the review cannot be edited. */
  onPick?: (index: number, additive: boolean) => void;
  onClear?: () => void;
  label: string;
  children?: ReactNode;
}

interface World {
  render(): void;
  setPoints(points: Float32Array | null, ground: number): void;
  setBoxes(boxes: WorldBox[], names: boolean, ground: number): void;
  setView(view: WorldView): void;
}

function disposeTree(object: THREE.Object3D) {
  object.traverse(o => {
    const mesh = o as THREE.Mesh;
    mesh.geometry?.dispose();
    const material = mesh.material as THREE.Material | THREE.Material[] | undefined;
    (Array.isArray(material) ? material : material ? [material] : []).forEach(m => m.dispose());
    if (o instanceof CSS2DObject) o.element.remove();
  });
  object.clear();
}

function heightColors(points: Float32Array, ground: number) {
  const colors = new Float32Array(points.length);
  const low = new THREE.Color(0x35607d), mid = new THREE.Color(0x8fe3ff), high = new THREE.Color(0xffd98a), c = new THREE.Color();
  for (let i = 0; i < points.length; i += 3) {
    const t = Math.min(1, Math.max(0, (points[i + 2]! - ground + 0.2) / 2.6));
    if (t < 0.5) c.copy(low).lerp(mid, t * 2); else c.copy(mid).lerp(high, (t - 0.5) * 2);
    colors[i] = c.r; colors[i + 1] = c.g; colors[i + 2] = c.b;
  }
  return colors;
}

function cameraMarker() {
  const g = new THREE.LineSegments(new THREE.BufferGeometry(), new THREE.LineBasicMaterial({ color: 0xffffff, transparent: true, opacity: 0.75 }));
  const far: Vec3[] = [[1.4, 0.9, 0.55], [1.4, -0.9, 0.55], [1.4, -0.9, -0.55], [1.4, 0.9, -0.55]];
  const segments = far.flatMap((p, i) => [[0, 0, 0], p, p, far[(i + 1) % 4]!]).flat();
  g.geometry.setAttribute('position', new THREE.Float32BufferAttribute(segments, 3));
  const tag = document.createElement('div');
  tag.className = 'w3-tag';
  tag.textContent = '카메라';
  const label = new CSS2DObject(tag);
  label.position.set(0, 0, 0.9);
  g.add(label);
  return g;
}

function createWorld(host: HTMLDivElement, handlers: { current: Pick<Props, 'onPick' | 'onClear'> }): { world: World; dispose(): void } {
  const renderer = new THREE.WebGLRenderer({ antialias: true });
  renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
  renderer.setClearColor(COLORS.background);
  renderer.domElement.setAttribute('aria-hidden', 'true');
  host.appendChild(renderer.domElement);
  const labels = new CSS2DRenderer();
  labels.domElement.className = 'w3-labels';
  host.appendChild(labels.domElement);

  const scene = new THREE.Scene();
  const camera = new THREE.PerspectiveCamera(50, 1, 0.05, 400);
  camera.up.set(0, 0, 1);
  const controls = new OrbitControls(camera, renderer.domElement);
  controls.maxDistance = 200;
  controls.minDistance = 0.5;
  controls.zoomToCursor = true;

  const grid = new THREE.GridHelper(120, 24, COLORS.grid, COLORS.grid);
  grid.rotation.x = Math.PI / 2;
  const pointsGroup = new THREE.Group(), boxGroup = new THREE.Group();
  scene.add(grid, cameraMarker(), pointsGroup, boxGroup);
  let pickables: THREE.Mesh[] = [];
  let lastPick: { x: number; y: number; index: number } | null = null;

  let frame = 0;
  const render = () => {
    if (frame) return;
    frame = requestAnimationFrame(() => {
      frame = 0;
      renderer.render(scene, camera);
      labels.render(scene, camera);
    });
  };
  controls.addEventListener('change', render);

  const resize = () => {
    const { width, height } = host.getBoundingClientRect();
    if (width < 2 || height < 2) return;
    renderer.setSize(width, height, false);
    labels.setSize(width, height);
    camera.aspect = width / height;
    camera.updateProjectionMatrix();
    render();
  };
  const observer = new ResizeObserver(resize);
  observer.observe(host);

  const hits = (event: PointerEvent) => {
    const rect = renderer.domElement.getBoundingClientRect();
    const ndc = new THREE.Vector2(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
    const ray = new THREE.Raycaster();
    ray.setFromCamera(ndc, camera);
    const order: number[] = [];
    for (const hit of ray.intersectObjects(pickables, false)) {
      const index = hit.object.userData.index as number;
      if (!order.includes(index)) order.push(index);
    }
    return order;
  };
  let down: { x: number; y: number } | null = null;
  const onDown = (e: PointerEvent) => { down = e.button === 0 ? { x: e.clientX, y: e.clientY } : null; };
  const onUp = (e: PointerEvent) => {
    if (!down || e.button !== 0 || Math.hypot(e.clientX - down.x, e.clientY - down.y) > CLICK_SLOP) { down = null; return; }
    down = null;
    const { onPick, onClear } = handlers.current;
    if (!onPick) return;
    const order = hits(e);
    if (!order.length) { lastPick = null; onClear?.(); return; }
    // Same spot again: cycle to the next box behind the previous pick (as on the camera image, FR-02).
    const again = lastPick && Math.hypot(e.clientX - lastPick.x, e.clientY - lastPick.y) <= CLICK_SLOP ? order.indexOf(lastPick.index) : -1;
    const index = order[again >= 0 ? (again + 1) % order.length : 0]!;
    lastPick = { x: e.clientX, y: e.clientY, index };
    onPick(index, e.shiftKey || e.ctrlKey || e.metaKey);
  };
  const onMove = (e: PointerEvent) => {
    if (e.buttons) return;
    renderer.domElement.style.cursor = handlers.current.onPick && hits(e).length ? 'pointer' : '';
  };
  const onContext = (e: Event) => e.preventDefault();
  renderer.domElement.addEventListener('pointerdown', onDown);
  renderer.domElement.addEventListener('pointerup', onUp);
  renderer.domElement.addEventListener('pointermove', onMove);
  renderer.domElement.addEventListener('contextmenu', onContext);

  const world: World = {
    render,
    setPoints(points, ground) {
      disposeTree(pointsGroup);
      if (points?.length) {
        const geometry = new THREE.BufferGeometry();
        geometry.setAttribute('position', new THREE.BufferAttribute(points, 3));
        geometry.setAttribute('color', new THREE.BufferAttribute(heightColors(points, ground), 3));
        pointsGroup.add(new THREE.Points(geometry, new THREE.PointsMaterial({ size: 2, sizeAttenuation: false, vertexColors: true })));
      }
      render();
    },
    setBoxes(boxes, names, ground) {
      disposeTree(boxGroup);
      grid.position.set(40, 0, ground);
      pickables = [];
      for (const box of boxes) {
        const color = box.kind === 'gt' ? COLORS.gt : box.selected ? COLORS.selected : box.deleted ? COLORS.deleted : COLORS.pred;
        const positions = CUBOID_EDGES.flatMap(([a, b]) => [...box.corners[a]!, ...box.corners[b]!]);
        const lines = new LineSegments2(new LineSegmentsGeometry().setPositions(positions), new LineMaterial({
          color, linewidth: box.selected ? 3 : box.kind === 'gt' ? 1.5 : 2,
          transparent: true, opacity: box.deleted && !box.selected ? 0.55 : 1, depthTest: !box.selected,
        }));
        boxGroup.add(lines);
        const { center, top } = cuboidAnchors(box.corners);
        if (box.kind === 'pred' && box.index !== undefined) {
          const geometry = new THREE.BufferGeometry();
          geometry.setAttribute('position', new THREE.Float32BufferAttribute(box.corners.flat(), 3));
          geometry.setIndex([...CUBOID_TRIANGLES]);
          const fill = new THREE.Mesh(geometry, new THREE.MeshBasicMaterial({
            color, transparent: true, opacity: box.selected ? 0.2 : box.deleted ? 0.04 : 0.08, depthWrite: false, side: THREE.DoubleSide,
          }));
          fill.userData.index = box.index;
          pickables.push(fill);
          boxGroup.add(fill);
          // Invisible click anchor at the box centre (lets tests and tools locate a box on screen).
          const anchor = document.createElement('span');
          anchor.className = 'w3-anchor';
          anchor.dataset.reviewIndex = String(box.index);
          anchor.dataset.state = box.selected ? 'selected' : box.deleted ? 'deleted' : 'active';
          const anchorObject = new CSS2DObject(anchor);
          anchorObject.position.set(...center);
          boxGroup.add(anchorObject);
        }
        if (names) {
          const tag = document.createElement('div');
          tag.className = 'w3-tag w3-tag--' + (box.kind === 'gt' ? 'gt' : box.selected ? 'selected' : box.deleted ? 'deleted' : 'pred');
          tag.textContent = box.name + (box.deleted ? ' · 삭제됨' : '');
          const label = new CSS2DObject(tag);
          label.position.set(top[0], top[1], top[2] + 0.25);
          boxGroup.add(label);
        }
      }
      render();
    },
    setView(view) {
      const { position, target } = VIEWS[view];
      camera.position.set(...position);
      controls.target.set(...target);
      controls.update();
      render();
    },
  };
  world.setView('chase');
  resize();
  return {
    world,
    dispose() {
      cancelAnimationFrame(frame);
      observer.disconnect();
      controls.dispose();
      renderer.domElement.removeEventListener('pointerdown', onDown);
      renderer.domElement.removeEventListener('pointerup', onUp);
      renderer.domElement.removeEventListener('pointermove', onMove);
      renderer.domElement.removeEventListener('contextmenu', onContext);
      disposeTree(scene);
      renderer.dispose();
      renderer.forceContextLoss();
      renderer.domElement.remove();
      labels.domElement.remove();
    },
  };
}

/** Interactive 3D view of one native frame: LiDAR points, GT and predicted cuboids in the camera-view frame. */
export default function FrameWorld3D({ points, boxes, names, onPick, onClear, label, children }: Props) {
  const host = useRef<HTMLDivElement>(null);
  const world = useRef<World | null>(null);
  const handlers = useRef<Pick<Props, 'onPick' | 'onClear'>>({ onPick, onClear });
  handlers.current = { onPick, onClear };
  const [view, setView] = useState<WorldView>('chase');
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    if (!host.current) return;
    try {
      const created = createWorld(host.current, handlers);
      world.current = created.world;
      return () => { world.current = null; created.dispose(); };
    } catch {
      setFailed(true);
      return undefined;
    }
  }, []);
  // Ground from the scan is computed once per scan (it sorts up to 300k heights), not on every selection change.
  const scanGround = useMemo(() => (points?.length ? groundLevel(points, []) : null), [points]);
  const ground = scanGround ?? groundLevel(null, boxes.map(b => b.corners));
  useEffect(() => { world.current?.setPoints(points, scanGround ?? -1.6); }, [points, scanGround]);
  useEffect(() => { world.current?.setBoxes(boxes, names, ground); }, [boxes, names, ground]);

  const choose = (next: WorldView) => { setView(next); world.current?.setView(next); };
  const predicted = boxes.filter(b => b.kind === 'pred');
  return <div className="native-bev world3d" role="group" aria-label={label}
    data-points={points ? points.length / 3 : 0} data-gt={boxes.length - predicted.length} data-pred={predicted.length}>
    <div ref={host} className="w3-host" />
    {failed && <div className="w3-status" role="status">이 브라우저에서 3D 화면을 만들지 못했어요.</div>}
    <div className="w3-top">
      {children}
      <div className="w3-views" role="group" aria-label="3D 시점">
        {([['chase', '기본'], ['top', '위에서'], ['camera', '카메라 시점']] as Array<[WorldView, string]>).map(([key, text]) =>
          <button key={key} type="button" aria-pressed={view === key} onClick={() => choose(key)}>{text}</button>)}
      </div>
    </div>
    <div className="w3-legend" aria-hidden="true">
      <span className="w3-key w3-key--gt">GT</span><span className="w3-key w3-key--pred">예측</span><span className="w3-key w3-key--selected">선택</span>
      <span className="w3-hint">드래그 회전 · 오른쪽 드래그 이동 · 휠 확대</span>
    </div>
  </div>;
}
