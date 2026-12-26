<script setup>
import { onBeforeUnmount, onMounted, ref, watch } from "vue";
import { SPHERE_TONES, getThemeMeta } from "../utils/themes";
import { formatSpeed, percentOf } from "../utils/format";

const props = defineProps({
  tasks: { type: Array, default: () => [] },
  selectedId: { type: String, default: null },
  sphereMode: { type: String, default: "globe" },
  sphereTone: { type: String, default: "platinum" },
  theme: { type: String, default: "obsidian" },
  dimmed: { type: Boolean, default: false },
});

const emit = defineEmits(["select", "hover"]);

const wrapRef = ref(null);
const canvasRef = ref(null);
const cursorStyle = ref("grab");

// 3D state kept outside Vue reactivity for zero-GC 60fps rendering
let rafId = 0;
let dpr = Math.min(window.devicePixelRatio || 1, 2);
let rotY = 0.52;
let rotX = 0.22;
let velY = 0.0024;
let velX = 0;
let dragging = false;
let lastDragX = 0;
let lastDragY = 0;
let dragMoved = false;
let shockwave = 0;
let hoveredId = null;
const ptr = { x: -999, y: -999 };

const ORBIT_Y_RATIO = 0.54;
const ORBIT_TILT = -0.068;

// Smoothly animated visual states per task ID so orbiting nodes glide organically
const satStates = new Map();
const dataStreams = [];
const impacts = [];

// Pre-build 1,650 Fibonacci surface + 450 inner volume dust = 2,100 3D particles
const SURFACE_N = 1650;
const INNER_N = 450;
const spherePts = [];
const goldenAngle = Math.PI * (3 - Math.sqrt(5));

for (let i = 0; i < SURFACE_N; i++) {
  const y = 1 - (i / (SURFACE_N - 1)) * 2;
  const radAtY = Math.sqrt(Math.max(0, 1 - y * y));
  const theta = goldenAngle * i;
  const x = Math.cos(theta) * radAtY;
  const z = Math.sin(theta) * radAtY;
  const cluster = 0.5 + 0.5 * Math.sin(x * 3.4 + y * 2.1) * Math.cos(z * 3.1 - y * 1.9);
  spherePts.push({
    bx: x,
    by: y,
    bz: z,
    phi: Math.acos(y),
    isInner: false,
    isLandmark: i % 33 === 0,
    weight: 0.42 + 0.58 * cluster,
    phase: Math.random() * Math.PI * 2,
    speed: 0.5 + Math.random() * 1.2,
  });
}
for (let i = 0; i < INNER_N; i++) {
  const u = Math.random();
  const v = Math.random();
  const theta = u * 2 * Math.PI;
  const phi = Math.acos(2 * v - 1);
  const rr = Math.cbrt(Math.random()) * 0.86;
  spherePts.push({
    bx: rr * Math.sin(phi) * Math.cos(theta),
    by: rr * Math.cos(phi),
    bz: rr * Math.sin(phi) * Math.sin(theta),
    phi,
    rr,
    isInner: true,
    isLandmark: false,
    weight: 0.72,
    phase: Math.random() * Math.PI * 2,
    speed: 0.7 + Math.random() * 1.5,
  });
}

// 3D Surface Great-Circle Arcs (GitHub Globe signature)
const surfaceArcs = Array.from({ length: 5 }, (_, i) => {
  const a1 = (i / 5) * Math.PI * 2;
  const a2 = a1 + 1.45 + (i % 2) * 0.55;
  const lat1 = i % 2 === 0 ? 0.42 : -0.38;
  const lat2 = i % 2 === 0 ? -0.32 : 0.48;
  return {
    p1: { x: Math.cos(lat1) * Math.cos(a1), y: Math.sin(lat1), z: Math.cos(lat1) * Math.sin(a1) },
    p2: { x: Math.cos(lat2) * Math.cos(a2), y: Math.sin(lat2), z: Math.cos(lat2) * Math.sin(a2) },
    phase: i * 0.21,
  };
});

// Background GravityStars
const bgStars = Array.from({ length: 120 }, () => ({
  x: Math.random(),
  y: Math.random(),
  vx: (Math.random() - 0.5) * 0.00009,
  vy: (Math.random() - 0.5) * 0.00009,
  r: Math.random() * 1.05 + 0.28,
  a: Math.random() * 0.38 + 0.12,
}));

// Offscreen optical soft-bokeh sprites
let sprites = {};
function activeToneMeta() {
  const isLight = getThemeMeta(props.theme).mode === "light";
  const base = SPHERE_TONES.find((t) => t.id === props.sphereTone) || SPHERE_TONES[0];
  if (!isLight) return { ...base, isLight: false };
  // Crisp architectural indigo/slate optical sprites for light themes (Arc / Sequoia / Paper)
  return {
    ...base,
    isLight: true,
    hi: [30, 58, 138],
    mid: [79, 98, 214],
    low: [148, 163, 184],
    rimRgb: "79, 98, 214",
    ambient: "rgba(91, 92, 230, 0.12)",
  };
}

function makeSprite(rgb, haloRgb) {
  const c = document.createElement("canvas");
  c.width = 32;
  c.height = 32;
  const g = c.getContext("2d");
  const grad = g.createRadialGradient(16, 16, 0.5, 16, 16, 15.5);
  grad.addColorStop(0, `rgba(${rgb[0]},${rgb[1]},${rgb[2]},1)`);
  grad.addColorStop(0.28, `rgba(${rgb[0]},${rgb[1]},${rgb[2]},0.82)`);
  grad.addColorStop(0.58, `rgba(${haloRgb[0]},${haloRgb[1]},${haloRgb[2]},0.22)`);
  grad.addColorStop(1, "rgba(0,0,0,0)");
  g.fillStyle = grad;
  g.fillRect(0, 0, 32, 32);
  return c;
}

function rebuildSprites() {
  const t = activeToneMeta();
  sprites = {
    hi: makeSprite(t.hi, t.mid),
    mid: makeSprite(t.mid, t.low),
    low: makeSprite(t.low, t.low),
  };
}

function triggerPulse(power = 1.2) {
  shockwave = Math.max(shockwave, power);
  velY += 0.032;
}

defineExpose({ triggerPulse });

watch(
  () => [props.sphereTone, props.theme],
  () => rebuildSprites(),
);
watch(
  () => props.sphereMode,
  () => triggerPulse(1.0),
);

function getTaskColor(task, index, isLight) {
  if (task.status === "done") return isLight ? "#059669" : "#6ee7b7";
  if (task.status === "error") return isLight ? "#dc2626" : "#fca5a5";
  if (task.status === "paused" || task.status === "cancelled") return isLight ? "#d97706" : "#fde68a";
  const activePalette = isLight
    ? ["#4f46e5", "#0284c7", "#7c3aed"]
    : ["#bae6fd", "#fde68a", "#c7d2fe"];
  return activePalette[index % activePalette.length];
}

function shortLabel(name) {
  const raw = String(name || "未命名任务").replace(/\.[^.]{1,5}$/, "");
  return raw.length > 14 ? `${raw.slice(0, 13)}…` : raw;
}

function getStageGeom(w, h) {
  const cx = w * 0.5;
  // Slightly above geometric center so bottom telemetry strip + composer + dock have generous open space!
  const cy = Math.max(150, Math.min(h * 0.42, h - 255));
  const minDim = Math.min(w, h * 1.15);
  const baseR = Math.max(66, Math.min(108, minDim * 0.145));
  const orbits = [baseR * 1.62, baseR * 2.08, baseR * 2.48];
  return { cx, cy, baseR, orbits };
}

function orbitPoint(cx, cy, rad, ang) {
  const ex = Math.cos(ang) * rad;
  const ey = Math.sin(ang) * rad * ORBIT_Y_RATIO;
  const ct = Math.cos(ORBIT_TILT);
  const st = Math.sin(ORBIT_TILT);
  return {
    x: cx + ex * ct - ey * st,
    y: cy + ex * st + ey * ct,
    depth: Math.sin(ang),
  };
}

function rotate3D(x, y, z, sinY, cosY, sinX, cosX) {
  const x1 = x * cosY - z * sinY;
  const z1 = x * sinY + z * cosY;
  const y2 = y * cosX - z1 * sinX;
  const z2 = y * sinX + z1 * cosX;
  return { x: x1, y: y2, z: z2 };
}

function drawGimbalRing(ctx, cx, cy, radius, tiltX, tiltZ, rotOffset, fov, backHalf, strokeStyle, dash) {
  const steps = 80;
  ctx.save();
  ctx.strokeStyle = strokeStyle;
  ctx.lineWidth = backHalf ? 0.7 : 0.95;
  if (dash) ctx.setLineDash(dash);

  let drawing = false;
  ctx.beginPath();
  for (let i = 0; i <= steps; i++) {
    const a = (i / steps) * Math.PI * 2 + rotOffset;
    const x = Math.cos(a) * radius;
    const z = Math.sin(a) * radius;
    const y1 = -z * Math.sin(tiltX);
    const z1 = z * Math.cos(tiltX);
    const x2 = x * Math.cos(tiltZ) - y1 * Math.sin(tiltZ);
    const y2 = x * Math.sin(tiltZ) + y1 * Math.cos(tiltZ);

    const isBack = z1 < 0;
    if (isBack === backHalf) {
      const p = fov / (fov - z1);
      const sx = cx + x2 * p;
      const sy = cy + y2 * p;
      if (!drawing) {
        ctx.moveTo(sx, sy);
        drawing = true;
      } else {
        ctx.lineTo(sx, sy);
      }
    } else {
      drawing = false;
    }
  }
  ctx.stroke();
  ctx.restore();
}

function drawSatellite(ctx, sat, pt, t, w, isLight, placedTags) {
  const { task, color, idx } = sat;
  const px = pt.x;
  const py = pt.y;
  const isSel = task.id === props.selectedId;
  const isHov = task.id === hoveredId;
  const active = ["downloading", "merging", "probing"].includes(task.status);
  const done = task.status === "done";
  const pct = done ? 100 : percentOf(task);

  const depthScale = 0.88 + (pt.depth + 1) * 0.095;
  const depthAlpha = 0.66 + (pt.depth + 1) * 0.17;
  const ringR = (isHov ? 16 : 13.5) * depthScale;

  ctx.save();
  ctx.globalAlpha = depthAlpha;

  // 1. Soft atmospheric halo
  const halo = ctx.createRadialGradient(px, py, 1, px, py, ringR * 2.2);
  halo.addColorStop(0, `${color}${isSel ? "4d" : "2b"}`);
  halo.addColorStop(1, "rgba(0,0,0,0)");
  ctx.fillStyle = halo;
  ctx.beginPath();
  ctx.arc(px, py, ringR * 2.2, 0, Math.PI * 2);
  ctx.fill();

  // 2. Miniature orbiting particle swarm around the task nucleus
  const swarmCount = active ? 9 : 6;
  for (let m = 0; m < swarmCount; m++) {
    const ma = t * (active ? 1.85 : 0.45) + (m / swarmCount) * Math.PI * 2 + idx;
    const mr = (5.0 + Math.sin(t * 2.3 + m * 1.7) * 1.9) * depthScale;
    const mx = px + Math.cos(ma) * mr;
    const my = py + Math.sin(ma) * mr * 0.68;
    ctx.fillStyle = m % 2 === 0 ? (isLight ? "#1e293b" : "#ffffff") : color;
    ctx.globalAlpha = depthAlpha * (0.45 + 0.5 * Math.sin(ma + t));
    ctx.beginPath();
    ctx.arc(mx, my, 0.9 * depthScale, 0, Math.PI * 2);
    ctx.fill();
  }
  ctx.globalAlpha = depthAlpha;

  // 3. Crisp star pinpoint core
  ctx.fillStyle = isLight ? color : "#ffffff";
  ctx.beginPath();
  ctx.arc(px, py, (isSel ? 2.8 : 2.1) * depthScale, 0, Math.PI * 2);
  ctx.fill();

  // 4. Razor-thin outer progress arc
  ctx.beginPath();
  ctx.arc(px, py, ringR, 0, Math.PI * 2);
  ctx.strokeStyle = isLight ? "rgba(15, 23, 42, 0.1)" : "rgba(255, 255, 255, 0.08)";
  ctx.lineWidth = 0.9;
  ctx.stroke();

  const endA = -Math.PI / 2 + Math.PI * 2 * (pct / 100);
  ctx.beginPath();
  ctx.arc(px, py, ringR, -Math.PI / 2, endA);
  ctx.strokeStyle = color;
  ctx.globalAlpha = depthAlpha * (isSel ? 0.98 : 0.74);
  ctx.lineWidth = isSel ? 1.7 : 1.2;
  ctx.lineCap = "round";
  ctx.stroke();

  // 5. Smart anti-collision, anti-clipping satellite telemetry tag
  ctx.globalAlpha = isSel ? 1 : Math.min(0.96, depthAlpha + 0.12);
  const label = shortLabel(task.filename);
  const sub = done
    ? "已归档 ✓"
    : task.status === "error"
      ? "失败 · 点击重试"
      : active
        ? `${Math.round(pct)}% · ${formatSpeed(task.speed || 0)}`
        : `${Math.round(pct)}% · ${task.status === "queued" ? "排队中" : "已暂停"}`;

  ctx.font = '600 10.5px -apple-system, "Segoe UI", "Microsoft YaHei", sans-serif';
  const tw = Math.max(ctx.measureText(label).width, 72) + 18;
  const placeLeft = px + ringR + 12 + tw > w - 14;
  const tagX = Math.max(10, Math.min(w - tw - 10, placeLeft ? px - ringR - 12 - tw : px + ringR + 12));
  let tagY = py - 15;

  for (let k = 0; k < placedTags.length; k++) {
    const o = placedTags[k];
    if (Math.abs(tagX - o.x) < tw && Math.abs(tagY - o.y) < 34) {
      tagY = tagY < o.y ? o.y - 34 : o.y + 34;
    }
  }
  placedTags.push({ x: tagX, y: tagY });

  ctx.beginPath();
  ctx.moveTo(placeLeft ? px - ringR - 2 : px + ringR + 2, py);
  ctx.lineTo(placeLeft ? tagX + tw : tagX, tagY + 15);
  ctx.strokeStyle = isSel
    ? (isLight ? "rgba(79,70,229,0.5)" : "rgba(226,232,240,0.48)")
    : (isLight ? "rgba(15,23,42,0.14)" : "rgba(255,255,255,0.13)");
  ctx.lineWidth = 0.85;
  ctx.stroke();

  ctx.fillStyle = isLight
    ? (isSel ? "rgba(255, 255, 255, 0.96)" : "rgba(255, 255, 255, 0.84)")
    : (isSel ? "rgba(13, 18, 32, 0.92)" : "rgba(8, 11, 20, 0.78)");
  ctx.strokeStyle = isSel
    ? color
    : (isLight ? "rgba(15, 23, 42, 0.12)" : "rgba(255, 255, 255, 0.095)");
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.roundRect(tagX, tagY, tw, 30, 9);
  ctx.fill();
  ctx.stroke();

  ctx.textAlign = "left";
  ctx.fillStyle = isLight ? "#0f172a" : (isSel ? "#ffffff" : "#e2e8f0");
  ctx.fillText(label, tagX + 9, tagY + 13);
  ctx.font = '500 9.5px ui-monospace, Consolas, monospace';
  ctx.fillStyle = done ? (isLight ? "#059669" : "#6ee7b7") : (isLight ? "#64748b" : "#94a3b8");
  ctx.fillText(sub, tagX + 9, tagY + 24);
  ctx.restore();
}

function getVisibleTasks() {
  // Prioritize active, then paused/error/queued, then recent completed (cap at 12 for crystal clarity)
  const list = props.tasks || [];
  const weight = (s) => (["downloading", "merging", "probing"].includes(s) ? 0 : s === "queued" ? 1 : s === "paused" || s === "error" ? 2 : 3);
  return [...list].sort((a, b) => weight(a.status) - weight(b.status)).slice(0, 12);
}

let resizeObserver = null;

function resizeCanvas() {
  const el = wrapRef.value;
  const c = canvasRef.value;
  if (!el || !c) return;
  const r = el.getBoundingClientRect();
  dpr = Math.min(window.devicePixelRatio || 1, 2);
  c.width = Math.max(1, Math.round(r.width * dpr));
  c.height = Math.max(1, Math.round(r.height * dpr));
}

function onMouseDown(e) {
  const c = canvasRef.value;
  if (!c) return;
  const r = c.getBoundingClientRect();
  lastDragX = e.clientX - r.left;
  lastDragY = e.clientY - r.top;
  dragging = true;
  dragMoved = false;
  cursorStyle.value = "grabbing";
}

function onWindowMouseUp() {
  if (dragging) {
    dragging = false;
    cursorStyle.value = hoveredId ? "pointer" : "grab";
  }
}

function onMouseMove(e) {
  const c = canvasRef.value;
  if (!c) return;
  const r = c.getBoundingClientRect();
  const mx = e.clientX - r.left;
  const my = e.clientY - r.top;
  ptr.x = mx;
  ptr.y = my;

  if (dragging) {
    const dx = mx - lastDragX;
    const dy = my - lastDragY;
    if (Math.hypot(dx, dy) > 3) dragMoved = true;
    velY = dx * 0.0075;
    velX = dy * 0.0055;
    rotY += velY;
    rotX = Math.max(-1.1, Math.min(1.1, rotX + velX));
    lastDragX = mx;
    lastDragY = my;
    return;
  }

  const w = c.width / dpr;
  const h = c.height / dpr;
  const { cx, cy } = getStageGeom(w, h);
  let nextHover = null;
  for (const [id, st] of satStates.entries()) {
    const pt = orbitPoint(cx, cy, st.orbit, st.angle);
    if (Math.hypot(mx - pt.x, my - pt.y) < 28) {
      nextHover = id;
      break;
    }
  }
  if (nextHover !== hoveredId) {
    hoveredId = nextHover;
    emit("hover", nextHover);
  }
  cursorStyle.value = hoveredId ? "pointer" : "grab";
}

function onMouseLeave() {
  ptr.x = -999;
  ptr.y = -999;
  if (hoveredId) {
    hoveredId = null;
    emit("hover", null);
  }
}

function onClick() {
  if (dragMoved) return;
  if (hoveredId) {
    emit("select", hoveredId);
    triggerPulse(0.55);
  }
}

onMounted(() => {
  rebuildSprites();
  resizeCanvas();
  if (typeof ResizeObserver !== "undefined" && wrapRef.value) {
    resizeObserver = new ResizeObserver(resizeCanvas);
    resizeObserver.observe(wrapRef.value);
  }
  window.addEventListener("mouseup", onWindowMouseUp);

  const t0 = performance.now();
  const render = (now) => {
    rafId = requestAnimationFrame(render);
    const c = canvasRef.value;
    if (!c) return;
    const ctx = c.getContext("2d");
    const w = c.width / dpr;
    const h = c.height / dpr;
    if (w < 10 || h < 10) return;

    const t = (now - t0) / 1000;
    const tone = activeToneMeta();
    const { cx, cy, baseR, orbits } = getStageGeom(w, h);
    const fov = 420;

    if (!dragging) {
      velY += (0.0022 - velY) * 0.035;
      velX *= 0.92;
      rotY += velY;
      rotX = Math.max(-1.05, Math.min(1.05, rotX + velX));
    }
    shockwave *= 0.945;

    ctx.save();
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, w, h);

    // LAYER 1: Ambient Gravity Stars
    const starRgb = tone.isLight ? "71, 85, 105" : "226, 232, 240";
    for (let i = 0; i < bgStars.length; i++) {
      const s = bgStars[i];
      let sx = s.x * w;
      let sy = s.y * h;
      const dx = ptr.x - sx;
      const dy = ptr.y - sy;
      const dist = Math.hypot(dx, dy);
      if (dist > 8 && dist < 155) {
        const f = (1 - dist / 155) * 0.00012;
        s.vx += (dx / dist) * f;
        s.vy += (dy / dist) * f;
      }
      s.vx *= 0.96;
      s.vy *= 0.96;
      s.x = (s.x + s.vx + 1) % 1;
      s.y = (s.y + s.vy + 1) % 1;
      sx = s.x * w;
      sy = s.y * h;

      const tw = 0.58 + 0.42 * Math.sin(t * 1.6 + sx * 0.05);
      ctx.fillStyle = `rgba(${starRgb}, ${(s.a * tw * (tone.isLight ? 0.55 : 1)).toFixed(2)})`;
      ctx.beginPath();
      ctx.arc(sx, sy, s.r, 0, Math.PI * 2);
      ctx.fill();
    }

    // LAYER 2: Astronomical Orbit Tracks
    orbits.forEach((rad, i) => {
      const hoveredSat = hoveredId ? satStates.get(hoveredId) : null;
      const hi = hoveredSat && Math.abs(hoveredSat.orbit - rad) < 16;
      ctx.save();
      ctx.translate(cx, cy);
      ctx.rotate(ORBIT_TILT);
      ctx.beginPath();
      ctx.ellipse(0, 0, rad, rad * ORBIT_Y_RATIO, 0, 0, Math.PI * 2);
      ctx.strokeStyle = hi
        ? (tone.isLight ? "rgba(79,70,229,0.4)" : "rgba(226,232,240,0.34)")
        : i === 2
          ? (tone.isLight ? "rgba(5,150,105,0.18)" : "rgba(110,231,183,0.11)")
          : (tone.isLight ? "rgba(15,23,42,0.085)" : "rgba(255,255,255,0.058)");
      ctx.lineWidth = hi ? 1.15 : 0.75;
      ctx.setLineDash(i === 2 ? [2, 6] : []);
      ctx.stroke();
      ctx.restore();
    });

    // Reconcile real Ferry tasks into smooth satellite states
    const visible = getVisibleTasks();
    const activeIds = new Set(visible.map((tk) => tk.id));
    for (const id of satStates.keys()) {
      if (!activeIds.has(id)) satStates.delete(id);
    }

    const satRenderList = [];
    visible.forEach((task, idx) => {
      const isLive = ["downloading", "merging", "probing"].includes(task.status);
      const targetOrbit = isLive ? orbits[0] : task.status === "done" ? orbits[2] : orbits[1];
      let st = satStates.get(task.id);
      if (!st) {
        st = {
          orbit: Math.min(orbits[2] + 24, targetOrbit + 36),
          angle: ((idx * 2.39996) % (Math.PI * 2)) - 0.6,
        };
        satStates.set(task.id, st);
      }
      st.orbit += (targetOrbit - st.orbit) * 0.055;
      const speedMbps = (task.speed || 0) / (1024 * 1024);
      st.angle += isLive ? 0.0022 + Math.min(0.012, speedMbps / 8000) : 0.00055;

      const color = getTaskColor(task, idx, tone.isLight);
      const pt = orbitPoint(cx, cy, st.orbit, st.angle);
      satRenderList.push({ task, idx, color, pt });

      if (isLive && !props.dimmed && Math.random() < Math.min(0.7, 0.22 + speedMbps * 0.012)) {
        const hitA = Math.atan2(pt.y - cy, pt.x - cx) + (Math.random() - 0.5) * 0.65;
        const tx = cx + Math.cos(hitA) * (baseR * 0.88);
        const ty = cy + Math.sin(hitA) * (baseR * 0.88);
        dataStreams.push({
          x: pt.x,
          y: pt.y,
          tx,
          ty,
          t: 0,
          cpx: (pt.x + tx) / 2 + (Math.random() - 0.5) * 52,
          cpy: (pt.y + ty) / 2 - 20 + (Math.random() - 0.5) * 36,
          color,
          trail: [],
        });
      }
    });

    const placedTags = [];
    if (!props.dimmed) {
      satRenderList.filter((s) => s.pt.depth < 0).forEach((s) => drawSatellite(ctx, s, s.pt, t, w, tone.isLight, placedTags));
    }

    // Back half of 3D Gimbal Rings
    if (props.sphereMode === "globe") {
      drawGimbalRing(ctx, cx, cy, baseR * 1.24, 1.18, -0.26, t * 0.16, fov, true, `rgba(${tone.rimRgb}, 0.12)`, [2, 5]);
      drawGimbalRing(ctx, cx, cy, baseR * 1.12, 0.55, 0.42, -t * 0.12, fov, true, `rgba(${tone.rimRgb}, 0.08)`, null);
    }

    // LAYER 3: 3D OPTICAL PARTICLE SPHERE
    const sinY = Math.sin(rotY);
    const cosY = Math.cos(rotY);
    const sinX = Math.sin(rotX);
    const cosX = Math.cos(rotX);
    const cursorNear = Math.hypot((ptr.x - cx) / baseR, (ptr.y - cy) / baseR) < 2.3;

    // Atmospheric eclipse aura
    const aura = ctx.createRadialGradient(cx - baseR * 0.28, cy - baseR * 0.28, baseR * 0.2, cx, cy, baseR * 1.65);
    aura.addColorStop(0, tone.ambient);
    aura.addColorStop(0.55, tone.isLight ? "rgba(148,163,184,0.06)" : "rgba(15, 23, 42, 0.14)");
    aura.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = aura;
    ctx.beginPath();
    ctx.arc(cx, cy, baseR * 1.65, 0, Math.PI * 2);
    ctx.fill();

    // Sculptural core umbra (dark themes only)
    if (!tone.isLight) {
      const umbra = ctx.createRadialGradient(cx - baseR * 0.32, cy - baseR * 0.32, baseR * 0.06, cx, cy, baseR * 1.03);
      umbra.addColorStop(0, "rgba(20, 28, 46, 0.38)");
      umbra.addColorStop(0.68, "rgba(5, 8, 16, 0.78)");
      umbra.addColorStop(1, "rgba(2, 4, 8, 0.0)");
      ctx.fillStyle = umbra;
      ctx.beginPath();
      ctx.arc(cx, cy, baseR * 1.03, 0, Math.PI * 2);
      ctx.fill();
    }

    for (let i = impacts.length - 1; i >= 0; i--) {
      impacts[i].life -= 0.024;
      if (impacts[i].life <= 0) impacts.splice(i, 1);
    }

    const projected = [];
    const landmarks = [];
    const mode = props.sphereMode;

    for (let i = 0; i < spherePts.length; i++) {
      const p = spherePts[i];
      if (mode === "globe" && p.isInner) continue;
      if (mode === "ferro" && p.isInner && i % 2 === 0) continue;

      let x = p.bx;
      let y = p.by;
      let z = p.bz;
      let extra = 0;

      if (mode === "globe") {
        const breathe = 1 + 0.014 * Math.sin(t * 1.5 + p.phi * 3.0) + shockwave * 0.075 * Math.sin(p.phi * 6.5 - t * 9.5);
        x *= breathe;
        y *= breathe;
        z *= breathe;
      } else if (mode === "crystal") {
        if (p.isInner) {
          const swirlA = t * (0.42 + p.speed * 0.28) + p.rr * 4.5;
          const cs = Math.cos(swirlA);
          const sn = Math.sin(swirlA);
          const nx = x * cs - z * sn;
          const nz = x * sn + z * cs;
          x = nx;
          z = nz;
          y += Math.sin(t * 1.3 + p.phase) * 0.055;
          extra = 0.22;
        } else {
          const sh = 1.015 + 0.009 * Math.sin(t * 2.2 + p.phase) + shockwave * 0.055;
          x *= sh;
          y *= sh;
          z *= sh;
        }
      } else if (mode === "ferro") {
        const w1 = Math.sin(x * 4.6 + t * 2.0) * Math.cos(y * 4.6 - t * 1.6) * Math.sin(z * 4.6 + t * 1.3);
        const w2 = Math.sin((x + y - z) * 6.2 - t * 2.6) * 0.42;
        const disp = 1.0 + (w1 * 0.15 + w2 * 0.065) * (1 + shockwave * 1.05);
        x *= disp;
        y *= disp;
        z *= disp;
        extra = Math.max(0, (disp - 1.015) * 4.0);
      }

      const r3 = rotate3D(x, y, z, sinY, cosY, sinX, cosX);
      const persp = fov / (fov - r3.z * baseR);
      let sx = cx + r3.x * baseR * persp;
      let sy = cy + r3.y * baseR * persp;
      const lightDot = Math.max(0, -r3.x * 0.55 - r3.y * 0.6 + r3.z * 0.58);

      if (cursorNear && r3.z > -0.1) {
        const pdx = sx - ptr.x;
        const pdy = sy - ptr.y;
        const pdist = Math.hypot(pdx, pdy);
        if (pdist < 64 && pdist > 0.5) {
          const push = (1 - pdist / 64) * (mode === "ferro" ? 14 : 9);
          const dirSign = mode === "ferro" ? -0.68 : 1.0;
          sx += (pdx / pdist) * push * dirSign;
          sy += (pdy / pdist) * push * dirSign;
          extra += (1 - pdist / 64) * 0.7;
        }
      }

      for (let k = 0; k < impacts.length; k++) {
        const imp = impacts[k];
        const idist = Math.hypot(sx - imp.x, sy - imp.y);
        if (idist < 36) extra += (1 - idist / 36) * imp.life * 0.95;
      }

      projected.push({
        sx,
        sy,
        z: r3.z,
        persp,
        lightDot,
        isInner: p.isInner,
        isLandmark: p.isLandmark,
        weight: p.weight,
        extra,
        phase: p.phase,
      });

      if (mode === "globe" && p.isLandmark && r3.z > 0.2) {
        landmarks.push({ sx, sy, z: r3.z });
      }
    }

    projected.sort((a, b) => a.z - b.z);

    // Foreground Constellation Micro-Mesh
    if (mode === "globe" && landmarks.length > 1) {
      ctx.lineWidth = 0.6;
      for (let i = 0; i < landmarks.length; i++) {
        for (let j = i + 1; j < landmarks.length; j++) {
          const d = Math.hypot(landmarks[i].sx - landmarks[j].sx, landmarks[i].sy - landmarks[j].sy);
          if (d < 54) {
            const a = (1 - d / 54) * 0.22 * Math.min(landmarks[i].z, landmarks[j].z);
            ctx.strokeStyle = `rgba(${tone.rimRgb}, ${a.toFixed(3)})`;
            ctx.beginPath();
            ctx.moveTo(landmarks[i].sx, landmarks[i].sy);
            ctx.lineTo(landmarks[j].sx, landmarks[j].sy);
            ctx.stroke();
          }
        }
      }
    }

    // Draw particles with soft-bokeh sprites
    const dimFactor = props.dimmed ? 0.35 : 1;
    for (let i = 0; i < projected.length; i++) {
      const pt = projected[i];
      const depthNorm = Math.max(0, Math.min(1, (pt.z + 1.1) / 2.2));
      const rimFactor = Math.max(0, 1 - Math.abs(pt.z));
      const twinkle = 0.82 + 0.18 * Math.sin(t * 2.1 + pt.phase);

      let alpha = (0.08 + depthNorm * 0.56 + pt.lightDot * 0.34 + rimFactor * 0.18) * pt.weight * twinkle;
      let rad = (1.55 + depthNorm * 2.0 + pt.lightDot * 0.65) * pt.persp;

      if (mode === "crystal") {
        if (pt.isInner) {
          alpha = (0.14 + depthNorm * 0.54) * twinkle;
          rad = (1.55 + depthNorm * 1.85) * pt.persp;
        } else {
          alpha = (0.04 + Math.pow(rimFactor, 2.3) * 0.85 + pt.lightDot * 0.2) * twinkle;
          rad = (1.45 + rimFactor * 1.85) * pt.persp;
        }
      } else if (mode === "ferro") {
        rad = (1.75 + depthNorm * 2.15 + pt.extra * 1.15) * pt.persp;
        alpha = (0.1 + depthNorm * 0.62 + pt.lightDot * 0.28 + pt.extra * 0.32) * twinkle;
      }

      alpha = Math.min(0.98, (alpha + pt.extra * 0.55) * dimFactor);
      if (alpha < 0.025) continue;

      const sp =
        pt.lightDot > 0.52 || pt.extra > 0.35 || pt.isLandmark
          ? sprites.hi
          : depthNorm > 0.42
            ? sprites.mid
            : sprites.low;

      ctx.globalAlpha = alpha;
      ctx.drawImage(sp, pt.sx - rad, pt.sy - rad, rad * 2, rad * 2);
    }
    ctx.globalAlpha = 1;

    // 3D Surface Great-Circle Transmission Arcs
    if (mode === "globe" && !props.dimmed) {
      surfaceArcs.forEach((arc) => {
        const prog = (t * 0.28 + arc.phase) % 1;
        const tail = Math.max(0, prog - 0.34);
        ctx.beginPath();
        let started = false;
        for (let s = 0; s <= 20; s++) {
          const u = tail + (prog - tail) * (s / 20);
          const ix = arc.p1.x * (1 - u) + arc.p2.x * u;
          const iy = arc.p1.y * (1 - u) + arc.p2.y * u;
          const iz = arc.p1.z * (1 - u) + arc.p2.z * u;
          const len = Math.hypot(ix, iy, iz) || 1;
          const alt = 1.02 + Math.sin(u * Math.PI) * 0.23;
          const r3 = rotate3D((ix / len) * alt, (iy / len) * alt, (iz / len) * alt, sinY, cosY, sinX, cosX);
          if (r3.z < -0.15) {
            started = false;
            continue;
          }
          const p = fov / (fov - r3.z * baseR);
          const sx = cx + r3.x * baseR * p;
          const sy = cy + r3.y * baseR * p;
          if (!started) {
            ctx.moveTo(sx, sy);
            started = true;
          } else {
            ctx.lineTo(sx, sy);
          }
        }
        ctx.strokeStyle = `rgba(${tone.rimRgb}, 0.4)`;
        ctx.lineWidth = 1.05;
        ctx.lineCap = "round";
        ctx.stroke();
      });
    }

    // Crystalized Ball Rim & Micro-Electric Filaments
    if (mode === "crystal" && !props.dimmed) {
      const rimGrad = ctx.createLinearGradient(cx - baseR, cy - baseR, cx + baseR, cy + baseR);
      rimGrad.addColorStop(0, `rgba(${tone.rimRgb}, 0.52)`);
      rimGrad.addColorStop(0.45, `rgba(${tone.rimRgb}, 0.12)`);
      rimGrad.addColorStop(1, `rgba(${tone.rimRgb}, 0.22)`);
      ctx.beginPath();
      ctx.arc(cx, cy, baseR * 1.025, 0, Math.PI * 2);
      ctx.strokeStyle = rimGrad;
      ctx.lineWidth = 1.05;
      ctx.stroke();

      for (let f = 0; f < 2; f++) {
        const baseA = t * (f === 0 ? 0.85 : -0.6) + f * 3.1;
        ctx.beginPath();
        for (let step = 0; step <= 16; step++) {
          const ang = baseA + (step / 16) * 0.82;
          const jitter = Math.sin(step * 5.1 + t * 19 + f) * 2.2 * Math.sin((step / 16) * Math.PI);
          const rr = baseR * 1.025 + jitter;
          const fx = cx + Math.cos(ang) * rr;
          const fy = cy + Math.sin(ang) * rr;
          if (step === 0) ctx.moveTo(fx, fy);
          else ctx.lineTo(fx, fy);
        }
        ctx.strokeStyle = `rgba(${tone.rimRgb}, 0.42)`;
        ctx.lineWidth = 0.85;
        ctx.stroke();
      }
    }

    // Front half of 3D Gimbal Rings
    if (mode === "globe") {
      drawGimbalRing(ctx, cx, cy, baseR * 1.24, 1.18, -0.26, t * 0.16, fov, false, `rgba(${tone.rimRgb}, ${0.24 * dimFactor})`, [2, 5]);
      drawGimbalRing(ctx, cx, cy, baseR * 1.12, 0.55, 0.42, -t * 0.12, fov, false, `rgba(${tone.rimRgb}, ${0.14 * dimFactor})`, null);
    }

    // LAYER 4: Curved Data Particle Streams + Front Satellites
    for (let i = dataStreams.length - 1; i >= 0; i--) {
      const s = dataStreams[i];
      s.t += 0.022 + s.t * 0.023;
      if (s.t >= 1) {
        impacts.push({ x: s.tx, y: s.ty, life: 1.0 });
        dataStreams.splice(i, 1);
        continue;
      }
      const u = 1 - s.t;
      const x = u * u * s.x + 2 * u * s.t * s.cpx + s.t * s.t * s.tx;
      const y = u * u * s.y + 2 * u * s.t * s.cpy + s.t * s.t * s.ty;
      s.trail.push({ x, y });
      if (s.trail.length > 7) s.trail.shift();

      if (!props.dimmed) {
        for (let k = 1; k < s.trail.length; k++) {
          ctx.beginPath();
          ctx.moveTo(s.trail[k - 1].x, s.trail[k - 1].y);
          ctx.lineTo(s.trail[k].x, s.trail[k].y);
          ctx.strokeStyle = s.color;
          ctx.globalAlpha = (k / s.trail.length) * 0.62;
          ctx.lineWidth = (k / s.trail.length) * 1.45;
          ctx.lineCap = "round";
          ctx.stroke();
        }
        ctx.globalAlpha = 0.92;
        ctx.drawImage(sprites.hi, x - 3.5, y - 3.5, 7, 7);
        ctx.globalAlpha = 1;
      }
    }

    if (!props.dimmed) {
      satRenderList.filter((s) => s.pt.depth >= 0).forEach((s) => drawSatellite(ctx, s, s.pt, t, w, tone.isLight, placedTags));
    }

    ctx.restore();
  };
  rafId = requestAnimationFrame(render);
});

onBeforeUnmount(() => {
  cancelAnimationFrame(rafId);
  resizeObserver?.disconnect();
  window.removeEventListener("mouseup", onWindowMouseUp);
});
</script>

<template>
  <div ref="wrapRef" class="orbit-stage">
    <div class="dotted-backdrop" aria-hidden="true" />
    <canvas
      ref="canvasRef"
      class="orbit-canvas"
      :style="{ cursor: cursorStyle }"
      @mousedown="onMouseDown"
      @mousemove="onMouseMove"
      @mouseleave="onMouseLeave"
      @click="onClick"
    />
  </div>
</template>

<style scoped>
.orbit-stage {
  position: absolute;
  inset: 0;
  overflow: hidden;
  user-select: none;
}
.dotted-backdrop {
  position: absolute;
  inset: 0;
  pointer-events: none;
  background-image: radial-gradient(var(--orbit-dot, rgba(226, 232, 240, 0.085)) 1px, transparent 1px);
  background-size: 22px 22px;
  mask-image: radial-gradient(ellipse 62% 58% at 50% 42%, rgba(0, 0, 0, 0.7), transparent 76%);
  -webkit-mask-image: radial-gradient(ellipse 62% 58% at 50% 42%, rgba(0, 0, 0, 0.7), transparent 76%);
}
.orbit-canvas {
  position: relative;
  display: block;
  width: 100%;
  height: 100%;
  z-index: 1;
}
</style>
