// 3D-вьюер: вращение, точки-комментарии, перелёт камеры, «лепка» пока модель строится.
import * as THREE from 'three';
import { OrbitControls } from 'three/addons/controls/OrbitControls.js';
import { GLTFLoader } from 'three/addons/loaders/GLTFLoader.js';
import { RoomEnvironment } from 'three/addons/environments/RoomEnvironment.js';

const ease = t => t < .5 ? 4 * t * t * t : 1 - Math.pow(-2 * t + 2, 3) / 2;
const reduced = matchMedia('(prefers-reduced-motion: reduce)').matches;

export class Viewer {
  constructor(el, pinsEl) {
    this.el = el; this.pinsEl = pinsEl;
    this.renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true });
    this.renderer.setPixelRatio(Math.min(devicePixelRatio, 2));
    this.renderer.toneMapping = THREE.ACESFilmicToneMapping;
    el.appendChild(this.renderer.domElement);
    this.scene = new THREE.Scene();
    this.scene.environment = new THREE.PMREMGenerator(this.renderer).fromScene(new RoomEnvironment(), 0.04).texture;
    const key = new THREE.DirectionalLight(0xffffff, 1.5); key.position.set(3, 5, 4);
    this.scene.add(key, new THREE.HemisphereLight(0xffffff, 0xd8d2c4, 0.5));
    this.camera = new THREE.PerspectiveCamera(35, 1, 0.01, 1000);
    this.camera.position.set(3, 2, 4);
    this.controls = new OrbitControls(this.camera, this.renderer.domElement);
    this.controls.enableDamping = true; this.controls.dampingFactor = 0.08;
    this.controls.autoRotateSpeed = 1.2;
    this.shadow = this.makeShadow(); this.scene.add(this.shadow);
    this.model = null; this.blob = null; this.pins = []; this.anims = [];
    this.ray = new THREE.Raycaster();
    this.onPick = null; this.onPin = null;
    this.bindPointer();
    this.ro = new ResizeObserver(() => this.resize()); this.ro.observe(el);
    this.resize();
    this.loop = this.loop.bind(this); this.raf = requestAnimationFrame(this.loop);
  }

  makeShadow() {
    const c = document.createElement('canvas'); c.width = c.height = 128;
    const g = c.getContext('2d'), gr = g.createRadialGradient(64, 64, 0, 64, 64, 64);
    gr.addColorStop(0, 'rgba(40,35,25,.28)'); gr.addColorStop(1, 'rgba(40,35,25,0)');
    g.fillStyle = gr; g.fillRect(0, 0, 128, 128);
    const m = new THREE.Mesh(new THREE.PlaneGeometry(1, 1), new THREE.MeshBasicMaterial({ map: new THREE.CanvasTexture(c), transparent: true, depthWrite: false }));
    m.rotation.x = -Math.PI / 2; m.visible = false; return m;
  }

  resize() {
    const w = this.el.clientWidth, h = this.el.clientHeight;
    if (!w || !h) return;
    this.renderer.setSize(w, h, false);
    this.camera.aspect = w / h; this.camera.updateProjectionMatrix();
  }

  // Пока модель строится — мягко дышащая «глина».
  showBlob(on) {
    if (on && !this.blob) {
      const geo = new THREE.IcosahedronGeometry(0.7, 24);
      this.blobBase = geo.attributes.position.array.slice();
      this.blob = new THREE.Mesh(geo, new THREE.MeshPhysicalMaterial({ color: 0xd9cdb8, roughness: .65, clearcoat: .3 }));
      this.scene.add(this.blob);
      if (!this.model) this.frame(new THREE.Box3(new THREE.Vector3(-1, -1, -1), new THREE.Vector3(1, 1, 1)), false);
    }
    if (this.blob) this.blob.visible = on && !this.model;
  }

  async load(url) {
    const seq = this.loadSeq = (this.loadSeq || 0) + 1;
    const gltf = await new GLTFLoader().loadAsync(url);
    if (seq !== this.loadSeq) return;  // пока грузилось, попросили другую версию
    const root = gltf.scene;
    const first = !this.model;
    // старая модель может быть ещё в группе появления, а не прямо в сцене
    if (this.model) this.model.removeFromParent();
    if (this.pivot) { this.pivot.removeFromParent(); this.pivot = null; }
    this.model = root; this.scene.add(root);
    if (this.blob) this.blob.visible = false;
    const box = new THREE.Box3().setFromObject(root);
    const size = box.getSize(new THREE.Vector3()), c = box.getCenter(new THREE.Vector3());
    // другой масштаб (модель ↔ распил в миллиметрах) — вписать камеру заново
    const rOld = this.box ? this.box.getBoundingSphere(new THREE.Sphere()).radius : 0;
    const rNew = box.getBoundingSphere(new THREE.Sphere()).radius || 1;
    const reframe = !first && (!rOld || Math.abs(Math.log(rNew / rOld)) > 0.4);
    this.prepParts(root, box);
    const r = Math.max(size.x, size.z) * 0.6 || 1;
    this.shadow.scale.set(r * 2, r * 2, 1); this.shadow.position.set(c.x, box.min.y - size.y * 0.01, c.z); this.shadow.visible = true;
    this.box = box;
    this.camera.near = box.getBoundingSphere(new THREE.Sphere()).radius / 100;
    this.camera.far = this.camera.near * 10000; this.camera.updateProjectionMatrix();
    if (first) { this.frame(box, false); this.reveal(root); } else { if (reframe) this.frame(box, true); this.reveal(root, true); }
  }

  // Распил: части («Часть N») разъезжаются от центра, штифты остаются на стыках.
  prepParts(root, box) {
    const c = box.getCenter(new THREE.Vector3()), r = box.getBoundingSphere(new THREE.Sphere()).radius;
    this.parts = root.children.filter(o => /^Часть/.test(o.name)).map(o => {
      const dir = new THREE.Box3().setFromObject(o).getCenter(new THREE.Vector3()).sub(c);
      if (dir.lengthSq() < 1e-9) dir.set(0, 1, 0);
      return { o, base: o.position.clone(), off: dir.normalize().multiplyScalar(r * 0.32) };
    });
    this.apart = 0;
  }

  explode(k) {
    const from = this.apart || 0;
    this.apart = k;
    if (!this.parts || this.parts.length < 2 || from === k) return;
    const set = t => this.parts.forEach(p => p.o.position.copy(p.base).addScaledVector(p.off, t));
    if (reduced) return set(k);
    this.animate(650, t => set(from + (k - from) * ease(t)));
  }

  // Появление модели: вырастает и доворачивается на месте.
  reveal(root, soft) {
    if (reduced) return;
    const box = new THREE.Box3().setFromObject(root), c = box.getCenter(new THREE.Vector3());
    const pivot = this.pivot = new THREE.Group(); pivot.position.copy(c); this.scene.add(pivot);
    root.position.sub(c); pivot.add(root);
    const from = soft ? 0.94 : 0.6, spin = soft ? 0.15 : 0.9;
    const back = t => 1 + 2.2 * Math.pow(t - 1, 3) + 1.2 * Math.pow(t - 1, 2);  // easeOutBack
    this.animate(soft ? 500 : 1100, t => {
      pivot.scale.setScalar(from + (1 - from) * back(t)); pivot.rotation.y = (1 - ease(t)) * -spin;
    }, () => {
      if (this.model !== root) return;  // уже показали другую версию
      pivot.scale.setScalar(1); pivot.rotation.y = 0; root.position.add(c); this.scene.add(root); this.scene.remove(pivot); this.pivot = null;
    });
    this.model = root;
  }

  frame(box, animated = true, dir) {
    const c = box.getCenter(new THREE.Vector3());
    const r = box.getBoundingSphere(new THREE.Sphere()).radius || 1;
    const v2 = THREE.MathUtils.degToRad(this.camera.fov / 2), h2 = Math.atan(Math.tan(v2) * this.camera.aspect);
    const d = r / Math.sin(Math.min(v2, h2)) * 0.92;
    const v = dir || new THREE.Vector3(0.55, 0.38, 0.75).normalize();
    this.flyTo(c, c.clone().addScaledVector(v, d), animated);
  }

  reset() { if (this.box) this.frame(this.box, true); }
  // Вписать модель заново после смены размера, не меняя ракурс.
  refit() { this.resize(); if (this.box) this.frame(this.box, true, this.camera.position.clone().sub(this.controls.target).normalize()); }

  flyTo(target, pos, animated = true) {
    const t0 = this.controls.target.clone(), p0 = this.camera.position.clone();
    if (!animated || reduced) { this.controls.target.copy(target); this.camera.position.copy(pos); this.controls.update(); return; }
    this.animate(800, t => {
      const k = ease(t);
      this.controls.target.lerpVectors(t0, target, k);
      // по дуге: позицию ведём через сферические координаты вокруг цели
      const a = p0.clone().sub(t0), b = pos.clone().sub(target);
      const la = a.length(), lb = b.length();
      const dirv = a.normalize().lerp(b.normalize(), k).normalize();
      this.camera.position.copy(this.controls.target).addScaledVector(dirv, la + (lb - la) * k);
    });
  }

  // Подлететь к точке комментария, глядя вдоль её нормали.
  focus(point, normal) {
    const p = new THREE.Vector3(...point), n = new THREE.Vector3(...(normal || [0, 1, 0])).normalize();
    const r = this.box ? this.box.getBoundingSphere(new THREE.Sphere()).radius : 1;
    const toward = this.camera.position.clone().sub(p).normalize();
    const dir = n.clone().lerp(toward, 0.35).normalize();
    this.flyTo(p, p.clone().addScaledVector(dir, r * 2.1));
  }

  setAutoRotate(on) { this.controls.autoRotate = on; }

  animate(ms, step, done) { this.anims.push({ t0: performance.now(), ms, step, done }); }

  // точки
  setPins(list) {
    this.pinsEl.innerHTML = '';
    this.pins = list.map(p => {
      const el = document.createElement('div');
      el.className = 'pin' + (p.done ? ' done' : '') + (p.draft ? ' draft' : '') + (p.cls ? ` ${p.cls}` : '');
      el.innerHTML = `<span><i>${p.draft ? '+' : p.num}</i></span>`;
      el.onclick = (e) => { e.stopPropagation(); this.onPin && this.onPin(p.id); };
      this.pinsEl.appendChild(el);
      return { ...p, v: new THREE.Vector3(...p.point), el };
    });
  }
  activePin(id) { this.pins.forEach(p => p.el.classList.toggle('active', p.id === id)); }

  project(v) {
    const p = v.clone().project(this.camera);
    return { x: (p.x + 1) / 2 * this.el.clientWidth, y: (1 - p.y) / 2 * this.el.clientHeight, behind: p.z > 1 };
  }

  bindPointer() {
    const cv = this.renderer.domElement; let down = null;
    cv.addEventListener('pointerdown', e => { down = { x: e.clientX, y: e.clientY, t: performance.now() }; this.controls.autoRotate && (this.wasSpin = true); });
    cv.addEventListener('pointerup', e => {
      if (!down || !this.onPick || !this.model) return;
      const moved = Math.hypot(e.clientX - down.x, e.clientY - down.y);
      down = null;
      if (moved > 6) return;
      const r = cv.getBoundingClientRect();
      this.ray.setFromCamera(new THREE.Vector2((e.clientX - r.left) / r.width * 2 - 1, -(e.clientY - r.top) / r.height * 2 + 1), this.camera);
      const hit = this.ray.intersectObject(this.model, true)[0];
      if (!hit) return;
      const n = hit.face ? hit.face.normal.clone().transformDirection(hit.object.matrixWorld) : new THREE.Vector3(0, 1, 0);
      let part = '', o = hit.object;
      while (o && !part) { part = o.name; o = o.parent; }
      this.onPick({ point: hit.point.toArray().map(x => +x.toFixed(4)), normal: n.toArray().map(x => +x.toFixed(3)),
                    part: part.replace(/_/g, ' ').replace(/\s\d+$/, ''), screen: { x: e.clientX - r.left, y: e.clientY - r.top } });
    });
  }

  loop(now) {
    this.raf = requestAnimationFrame(this.loop);
    this.anims = this.anims.filter(a => {
      const t = Math.min(1, (now - a.t0) / a.ms);
      a.step(t);
      if (t >= 1) { a.done && a.done(); return false; }
      return true;
    });
    if (this.blob && this.blob.visible) {
      const P = this.blob.geometry.attributes.position, b = this.blobBase, s = now / 1000;
      for (let i = 0; i < P.count; i++) {
        const x = b[i * 3], y = b[i * 3 + 1], z = b[i * 3 + 2];
        const k = 1 + 0.09 * Math.sin(x * 3.1 + s * 1.3) * Math.cos(y * 2.7 + s) + 0.06 * Math.sin(z * 4 + s * 1.7 + y * 2);
        P.setXYZ(i, x * k, y * k, z * k);
      }
      P.needsUpdate = true; this.blob.geometry.computeVertexNormals();
      this.blob.rotation.y = s * 0.3;
    }
    this.controls.update();
    this.renderer.render(this.scene, this.camera);
    if (this.pins.length && this.model) {
      const cam = this.camera.position;
      for (const p of this.pins) {
        const s = this.project(p.v);
        p.el.style.transform = `translate(${s.x}px, ${s.y}px)`;
        p.el.style.display = s.behind ? 'none' : '';
        // заслонена ли точка самой моделью — проверка раз в 200 мс, raycast дорогой
        if (now - (p.checked || 0) < 200) continue;
        p.checked = now;
        const dir = p.v.clone().sub(cam), dist = dir.length();
        this.ray.set(cam, dir.normalize());
        const hit = this.ray.intersectObject(this.model, true)[0];
        p.el.classList.toggle('hidden-behind', !!hit && hit.distance < dist - dist * 0.01);
      }
    }
  }

  dispose() {
    cancelAnimationFrame(this.raf); this.ro.disconnect();
    this.renderer.dispose(); this.renderer.domElement.remove(); this.pinsEl.innerHTML = '';
  }
}
