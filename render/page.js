// Страница рендера: выполняет код модели, снимает ракурсы и отдаёт GLB.
import * as THREE from 'three';
import { GLTFExporter } from 'three/addons/exporters/GLTFExporter.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';
import * as BufferGeometryUtils from 'three/addons/utils/BufferGeometryUtils.js';
import { makeCtx } from '/static/ctx.js';

const W = 900, H = 700;
const renderer = new THREE.WebGLRenderer({ antialias: true, preserveDrawingBuffer: true });
renderer.setSize(W, H);
renderer.toneMapping = THREE.ACESFilmicToneMapping;
document.body.appendChild(renderer.domElement);

function stage(root) {
  const scene = new THREE.Scene();
  scene.background = new THREE.Color(0xf3f1ec);
  const pmrem = new THREE.PMREMGenerator(renderer);
  scene.environment = pmrem.fromScene(new RoomEnvironment(), 0.04).texture;
  const key = new THREE.DirectionalLight(0xffffff, 1.6);
  key.position.set(3, 5, 4);
  scene.add(key, new THREE.HemisphereLight(0xffffff, 0xd8d2c4, 0.6));
  scene.add(root);
  return scene;
}

function shot(scene, root, az, el, pts) {
  const box = new THREE.Box3().setFromObject(root);
  const c = box.getCenter(new THREE.Vector3());
  const r = box.getBoundingSphere(new THREE.Sphere()).radius || 1;
  const cam = new THREE.PerspectiveCamera(35, W / H, r / 100, r * 100);
  let d = r / Math.sin(THREE.MathUtils.degToRad(35 / 2)) * 1.05;
  const place = () => {
    cam.position.set(
      c.x + d * Math.cos(el) * Math.sin(az),
      c.y + d * Math.sin(el),
      c.z + d * Math.cos(el) * Math.cos(az));
    cam.lookAt(c); cam.updateMatrixWorld();
  };
  // Подвинуть камеру так, чтобы модель заняла кадр (рамка по углам коробки, с полем).
  for (let it = 0; it < 3; it++) {
    place();
    let m = 0;
    for (const p of pts) { const q = p.clone().project(cam); m = Math.max(m, Math.abs(q.x), Math.abs(q.y)); }
    if (!(m > 0)) break;
    d = Math.max(d * Math.min(Math.max(m / 0.86, 0.5), 1.5), r * 1.2);
  }
  place();
  renderer.render(scene, cam);
  return renderer.domElement.toDataURL('image/jpeg', 0.88);
}

// Точки модели (до ~20 тыс.) для кадрирования по настоящему силуэту, а не по коробке.
function samplePoints(root) {
  let total = 0;
  root.traverse(o => { if (o.isMesh) total += o.geometry.attributes.position.count; });
  const step = Math.max(1, Math.ceil(total / 20000)), pts = [];
  root.traverse(o => {
    if (!o.isMesh) return;
    const P = o.geometry.attributes.position;
    for (let i = 0; i < P.count; i += step) pts.push(new THREE.Vector3().fromBufferAttribute(P, i).applyMatrix4(o.matrixWorld));
  });
  return pts;
}

function stats(root) {
  let meshes = 0, tris = 0; const names = [];
  root.traverse(o => {
    if (!o.isMesh) return;
    meshes++;
    const g = o.geometry;
    tris += (g.index ? g.index.count : g.attributes.position.count) / 3;
    if (o.name) names.push(o.name);
  });
  const size = new THREE.Box3().setFromObject(root).getSize(new THREE.Vector3());
  return { meshes, tris: Math.round(tris), names: [...new Set(names)].slice(0, 80),
           size: [size.x, size.y, size.z].map(v => +v.toFixed(3)) };
}

window.runBuild = async (code, views) => {
  const ctx = makeCtx(THREE, BufferGeometryUtils);
  const fn = new Function('THREE', 'ctx', code);
  let root = await fn(THREE, ctx);
  if (!root || !root.isObject3D) throw new Error('код должен вернуть THREE.Object3D (return group)');
  root.updateMatrixWorld(true);
  const st = stats(root);
  if (!st.meshes) throw new Error('в модели нет ни одного Mesh');
  if (st.tris > 600000) throw new Error(`слишком много треугольников: ${st.tris} (предел 600000)`);
  const scene = stage(root);
  const pts = samplePoints(root);
  const images = views.map(([az, el]) => shot(scene, root, az, el, pts));
  const glb = await new GLTFExporter().parseAsync(root, { binary: true });
  const bytes = new Uint8Array(glb);
  let bin = '';
  for (let i = 0; i < bytes.length; i += 0x8000) bin += String.fromCharCode(...bytes.subarray(i, i + 0x8000));
  return { images, glb: btoa(bin), stats: st };
};
// Готовая модель (нейросеть по фото): только снимки.
window.runGlb = async (views) => {
  const root = (await new GLTFLoader().loadAsync('/input.glb')).scene;
  root.updateMatrixWorld(true);
  const st = stats(root);
  if (!st.meshes) throw new Error('в модели нет ни одного Mesh');
  const scene = stage(root), pts = samplePoints(root);
  return { images: views.map(([az, el]) => shot(scene, root, az, el, pts)), stats: st };
};
window.ready = true;
