import { useEffect, useRef } from "react";
import * as THREE from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { cssVar } from "../lib/theme";
import { CAMERAS, type Scene, type SceneLink, type SceneNode, type Vec3 } from "../lib/scene3d";

export interface Topology3DProps {
  scene: Scene;
  camera: keyof typeof CAMERAS;
  selected: string | null;
  onSelect: (name: string | null) => void;
  still: boolean;
  reduced: boolean;
  themeVersion: number;
  labels: Record<string, string>;
  onError: () => void;
}

const LINE_VAR: Record<string, string> = {
  "field-net": "--l-field", "wan-a": "--l-wan-a", "wan-b": "--l-wan-b", "mgmt-net": "--l-mgmt", wireguard: "--l-wg", wifi: "--l-field",
};

function color(name: string, fallback = "#888888"): THREE.Color {
  const value = cssVar(name);
  return new THREE.Color(value || fallback);
}

function healthRing(node: SceneNode): string {
  if (node.health === "down" || node.down.length > 0) return "--critical";
  if (node.health === "unreachable") return "--warning";
  if (node.health === "not_provisioned" || node.health === "unknown") return "--muted";
  return "--station-ring";
}

function segment(from: Vec3, to: Vec3, radius: number, material: THREE.Material): THREE.Mesh {
  const a = new THREE.Vector3(...from);
  const b = new THREE.Vector3(...to);
  const length = a.distanceTo(b);
  const mesh = new THREE.Mesh(new THREE.CylinderGeometry(radius, radius, length, 10, 1, true), material);
  mesh.position.copy(a).add(b).multiplyScalar(0.5);
  mesh.quaternion.setFromUnitVectors(new THREE.Vector3(0, 1, 0), b.clone().sub(a).normalize());
  return mesh;
}

interface Flow { link: SceneLink; mesh: THREE.InstancedMesh; offsets: number[] }

function build(scene: Scene, group: THREE.Group, selected: string | null) {
  const flows: Flow[] = [];
  const pickables: THREE.Object3D[] = [];
  const halos: THREE.Mesh[] = [];
  const ink = color("--ink");
  for (const plane of scene.planes) {
    const width = plane.max[0] - plane.min[0];
    const depth = plane.max[1] - plane.min[1];
    const mesh = new THREE.Mesh(
      new THREE.PlaneGeometry(width, depth),
      new THREE.MeshBasicMaterial({ color: color("--surface-3"), transparent: true, opacity: 0.32, side: THREE.DoubleSide, depthWrite: false }),
    );
    mesh.rotation.x = -Math.PI / 2;
    mesh.position.set((plane.min[0] + plane.max[0]) / 2, plane.y - 0.02, (plane.min[1] + plane.max[1]) / 2);
    group.add(mesh);
    const edges = new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry), new THREE.LineBasicMaterial({ color: ink, transparent: true, opacity: 0.22 }));
    edges.rotation.copy(mesh.rotation);
    edges.position.copy(mesh.position);
    group.add(edges);
  }
  for (const link of scene.links) {
    const faint = link.kind === "mgmt-net" || link.kind === "wifi" || link.kind === "wireguard";
    const radius = link.inService ? 0.085 : faint ? 0.02 : 0.045;
    const opacity = link.kind === "mgmt-net" ? 0.35 : link.inService ? 1 : faint ? 0.8 : 0.55;
    const material = new THREE.MeshBasicMaterial({ color: color(LINE_VAR[link.kind]), transparent: opacity < 1, opacity });
    group.add(segment(link.from, link.to, radius, material));
    if (link.broken) {
      const mid = new THREE.Vector3(...link.from).add(new THREE.Vector3(...link.to)).multiplyScalar(0.5);
      const mark = new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.34, 0.34), new THREE.MeshBasicMaterial({ color: color("--critical") }));
      mark.position.copy(mid);
      group.add(mark);
    }
    if (link.particles > 0) {
      const count = Math.max(2, Math.round(link.particles * 2));
      const mesh = new THREE.InstancedMesh(new THREE.SphereGeometry(0.07, 8, 8), new THREE.MeshBasicMaterial({ color: color(LINE_VAR[link.kind]) }), count);
      flows.push({ link, mesh, offsets: Array.from({ length: count }, (_, i) => i / count) });
      group.add(mesh);
    }
  }
  for (const node of scene.nodes) {
    const holder = new THREE.Group();
    holder.position.set(...node.position);
    holder.userData.name = node.name;
    if (node.kind === "esp32") {
      const box = new THREE.Mesh(new THREE.BoxGeometry(0.34, 0.34, 0.34), new THREE.MeshStandardMaterial({ color: ink }));
      box.userData.name = node.name;
      holder.add(box);
      pickables.push(box);
    } else {
      const quiet = node.health === "not_provisioned" || node.health === "unknown";
      const disc = new THREE.Mesh(
        new THREE.CylinderGeometry(0.36, 0.36, 0.22, 32),
        new THREE.MeshStandardMaterial({ color: color(node.health === "down" ? "--critical" : "--station"), transparent: quiet, opacity: quiet ? 0.45 : 1 }),
      );
      disc.userData.name = node.name;
      holder.add(disc);
      pickables.push(disc);
      const ring = new THREE.Mesh(new THREE.TorusGeometry(0.4, 0.07, 10, 40), new THREE.MeshBasicMaterial({ color: color(healthRing(node)) }));
      ring.rotation.x = Math.PI / 2;
      ring.position.y = 0.11;
      holder.add(ring);
      if (node.active || node.name === selected) {
        const halo = new THREE.Mesh(
          new THREE.TorusGeometry(0.62, 0.035, 8, 48),
          new THREE.MeshBasicMaterial({ color: node.name === selected ? color("--focus") : ink, transparent: true, opacity: 0.85 }),
        );
        halo.rotation.x = Math.PI / 2;
        holder.add(halo);
        halos.push(halo);
      }
    }
    group.add(holder);
  }
  return { flows, pickables, halos };
}

function disposeGroup(group: THREE.Group) {
  group.traverse((object) => {
    const mesh = object as THREE.Mesh;
    mesh.geometry?.dispose();
    const material = mesh.material as THREE.Material | THREE.Material[] | undefined;
    if (Array.isArray(material)) material.forEach((m) => m.dispose());
    else material?.dispose();
  });
  group.clear();
}

export default function Topology3D(props: Topology3DProps) {
  const host = useRef<HTMLDivElement>(null);
  const labelHost = useRef<HTMLDivElement>(null);
  const api = useRef<{
    setScene: (p: Topology3DProps) => void;
    setCamera: (name: keyof typeof CAMERAS, jump: boolean) => void;
  } | null>(null);
  const latest = useRef(props);
  latest.current = props;

  useEffect(() => {
    const el = host.current!;
    let renderer: THREE.WebGLRenderer;
    try {
      renderer = new THREE.WebGLRenderer({ antialias: true, alpha: true, preserveDrawingBuffer: latest.current.still });
    } catch {
      latest.current.onError();
      return;
    }
    renderer.setPixelRatio(Math.min(window.devicePixelRatio, 2));
    el.appendChild(renderer.domElement);
    renderer.domElement.style.display = "block";
    const three = new THREE.Scene();
    const camera = new THREE.PerspectiveCamera(38, 1, 0.1, 200);
    three.add(new THREE.HemisphereLight(0xffffff, 0x444444, 1.6));
    const sun = new THREE.DirectionalLight(0xffffff, 1.2);
    sun.position.set(6, 14, 8);
    three.add(sun);
    const controls = new OrbitControls(camera, renderer.domElement);
    controls.enableDamping = !latest.current.reduced;
    controls.maxDistance = 45;
    controls.minDistance = 6;
    const group = new THREE.Group();
    three.add(group);
    let built = build(latest.current.scene, group, latest.current.selected);
    const raycaster = new THREE.Raycaster();
    const pointer = new THREE.Vector2();
    const goal = { position: new THREE.Vector3(...CAMERAS[latest.current.camera].position), target: new THREE.Vector3(...CAMERAS[latest.current.camera].target) };
    const velocity = { position: new THREE.Vector3(), target: new THREE.Vector3() };
    let springing = false;
    camera.position.copy(goal.position);
    controls.target.copy(goal.target);
    controls.update();
    let raf = 0;
    let last = performance.now();
    let elapsed = 0;

    const labels = new Map<string, HTMLDivElement>();
    function syncLabels() {
      const holder = labelHost.current;
      if (!holder) return;
      const names = new Set(latest.current.scene.nodes.map((n) => n.name));
      for (const [name, div] of labels) if (!names.has(name)) { div.remove(); labels.delete(name); }
      for (const node of latest.current.scene.nodes) {
        let div = labels.get(node.name);
        if (!div) {
          div = document.createElement("div");
          div.className = "pointer-events-none absolute left-0 top-0 whitespace-nowrap text-xs font-semibold text-ink";
          holder.appendChild(div);
          labels.set(node.name, div);
        }
        div.textContent = latest.current.labels[node.name] ?? node.name;
      }
    }
    syncLabels();
    const projected = new THREE.Vector3();
    function placeLabels() {
      const width = el.clientWidth;
      const height = el.clientHeight;
      for (const node of latest.current.scene.nodes) {
        const div = labels.get(node.name);
        if (!div) continue;
        projected.set(node.position[0], node.position[1] + 0.55, node.position[2]).project(camera);
        const visible = projected.z < 1;
        div.style.transform = `translate(-50%, -100%) translate(${((projected.x + 1) / 2) * width}px, ${((1 - projected.y) / 2) * height}px)`;
        div.style.opacity = visible ? "1" : "0";
      }
    }

    function resize() {
      const width = el.clientWidth;
      const height = el.clientHeight;
      renderer.setSize(width, height, false);
      renderer.domElement.style.width = `${width}px`;
      renderer.domElement.style.height = `${height}px`;
      camera.aspect = width / Math.max(1, height);
      camera.updateProjectionMatrix();
      draw(0);
    }

    function step(value: THREE.Vector3, target: THREE.Vector3, speed: THREE.Vector3, dt: number) {
      const omega = (2 * Math.PI) / 0.45;
      const displacement = value.clone().sub(target);
      const acceleration = displacement.multiplyScalar(-omega * omega).sub(speed.clone().multiplyScalar(2 * omega));
      speed.add(acceleration.multiplyScalar(dt));
      value.add(speed.clone().multiplyScalar(dt));
    }

    function draw(dt: number) {
      if (springing) {
        const slices = Math.max(1, Math.ceil(dt / 0.008));
        for (let i = 0; i < slices; i += 1) {
          step(camera.position, goal.position, velocity.position, dt / slices);
          step(controls.target, goal.target, velocity.target, dt / slices);
        }
        if (camera.position.distanceTo(goal.position) < 0.01 && velocity.position.length() < 0.01) {
          camera.position.copy(goal.position);
          controls.target.copy(goal.target);
          springing = false;
        }
      }
      controls.update();
      if (!latest.current.reduced && !latest.current.still) {
        elapsed += dt;
        const matrix = new THREE.Matrix4();
        for (const flow of built.flows) {
          const from = new THREE.Vector3(...flow.link.from);
          const to = new THREE.Vector3(...flow.link.to);
          flow.offsets.forEach((offset, i) => {
            const t = (offset + elapsed * 0.12 * flow.link.particles) % 1;
            matrix.setPosition(from.clone().lerp(to, t));
            flow.mesh.setMatrixAt(i, matrix);
          });
          flow.mesh.instanceMatrix.needsUpdate = true;
        }
        for (const halo of built.halos) halo.scale.setScalar(1 + 0.08 * Math.sin(elapsed * 2.4));
      } else {
        const matrix = new THREE.Matrix4();
        for (const flow of built.flows) {
          const from = new THREE.Vector3(...flow.link.from);
          const to = new THREE.Vector3(...flow.link.to);
          flow.offsets.forEach((offset, i) => {
            matrix.setPosition(from.clone().lerp(to, offset));
            flow.mesh.setMatrixAt(i, matrix);
          });
          flow.mesh.instanceMatrix.needsUpdate = true;
        }
      }
      renderer.render(three, camera);
      placeLabels();
    }

    function loop(now: number) {
      raf = 0;
      if (document.visibilityState !== "visible") return;
      const dt = Math.min(0.05, (now - last) / 1000);
      last = now;
      draw(dt);
      if (!latest.current.still) raf = requestAnimationFrame(loop);
    }
    function start() {
      if (raf || latest.current.still) return;
      last = performance.now();
      raf = requestAnimationFrame(loop);
    }
    function onVisibility() {
      if (document.visibilityState === "visible") start();
    }

    function onClick(event: MouseEvent) {
      const rect = renderer.domElement.getBoundingClientRect();
      pointer.set(((event.clientX - rect.left) / rect.width) * 2 - 1, -((event.clientY - rect.top) / rect.height) * 2 + 1);
      raycaster.setFromCamera(pointer, camera);
      const hit = raycaster.intersectObjects(built.pickables, false)[0];
      latest.current.onSelect(hit ? (hit.object.userData.name as string) : null);
    }
    controls.addEventListener("start", () => { springing = false; velocity.position.set(0, 0, 0); velocity.target.set(0, 0, 0); });
    controls.addEventListener("change", () => { if (latest.current.still) draw(0); });
    renderer.domElement.addEventListener("click", onClick);
    document.addEventListener("visibilitychange", onVisibility);
    const observer = new ResizeObserver(resize);
    observer.observe(el);
    renderer.domElement.addEventListener("webglcontextlost", () => latest.current.onError());

    api.current = {
      setScene(p) {
        disposeGroup(group);
        built = build(p.scene, group, p.selected);
        syncLabels();
        if (p.still) draw(0);
      },
      setCamera(name, jump) {
        goal.position.set(...CAMERAS[name].position);
        goal.target.set(...CAMERAS[name].target);
        if (jump) {
          camera.position.copy(goal.position);
          controls.target.copy(goal.target);
          springing = false;
          draw(0);
        } else {
          springing = true;
          start();
        }
      },
    };
    resize();
    start();
    return () => {
      cancelAnimationFrame(raf);
      observer.disconnect();
      document.removeEventListener("visibilitychange", onVisibility);
      renderer.domElement.removeEventListener("click", onClick);
      controls.dispose();
      disposeGroup(group);
      renderer.dispose();
      renderer.domElement.remove();
      for (const div of labels.values()) div.remove();
      api.current = null;
    };
  }, []);

  const { scene, selected, themeVersion, labels, camera, still, reduced } = props;
  useEffect(() => {
    api.current?.setScene(latest.current);
  }, [scene, selected, themeVersion, labels]);

  useEffect(() => {
    api.current?.setCamera(camera, still || reduced);
  }, [camera, still, reduced]);

  return (
    <div className="relative h-[560px] w-full overflow-hidden rounded-lg bg-surface-2/40">
      <div ref={host} className="absolute inset-0" />
      <div ref={labelHost} aria-hidden="true" className="pointer-events-none absolute inset-0" />
    </div>
  );
}
