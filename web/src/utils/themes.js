export const THEMES = [
  {
    id: "obsidian",
    name: "粒子星核",
    en: "Particle Obsidian",
    tag: "PARTICLE CORE · v3.0",
    mode: "dark",
    desc: "曜石深空与高定铂金微光，3D 粒子星核专属",
    swatch: "linear-gradient(135deg, #04060b 0%, #142038 56%, #bae6fd 100%)",
  },
  {
    id: "arc",
    name: "极光画框",
    en: "Arc Aurora",
    tag: "ARC AURORA · BENTO",
    mode: "light",
    desc: "极光渐变画框与通透白卡，轻盈灵动",
    swatch: "linear-gradient(135deg, #d7e3ff 0%, #f1defa 52%, #5b5ce6 100%)",
  },
  {
    id: "linear",
    name: "曜石线框",
    en: "Linear Obsidian",
    tag: "LINEAR OBSIDIAN · BENTO",
    mode: "dark",
    desc: "深邃曜石底色与电光靛紫，极客精密",
    swatch: "linear-gradient(135deg, #0b0d12 0%, #1c2238 55%, #6e7bf2 100%)",
  },
  {
    id: "sequoia",
    name: "霜璃浅昼",
    en: "macOS Sequoia",
    tag: "MACOS SEQUOIA · GLASS",
    mode: "light",
    desc: "冰川浅昼毛玻璃与宝石蓝，柔和护眼",
    swatch: "linear-gradient(135deg, #eef5ff 0%, #e7eefb 55%, #0071e3 100%)",
  },
  {
    id: "raycast",
    name: "雾碳流光",
    en: "Raycast Frost",
    tag: "RAYCAST FROST · DARK",
    mode: "dark",
    desc: "烟熏雾碳半透面板与珊瑚红，高反差酷感",
    swatch: "linear-gradient(135deg, #13151d 0%, #262938 55%, #ff6363 100%)",
  },
  {
    id: "paper",
    name: "纸墨报刊",
    en: "Editorial Paper",
    tag: "EDITORIAL PAPER · CLASSIC",
    mode: "light",
    desc: "经典暖纸网格与钴蓝墨色，复古克制",
    swatch: "linear-gradient(135deg, #efece4 0%, #fffdf7 55%, #2440d2 100%)",
  },
];

export const SPHERE_MODES = [
  { id: "globe", label: "01 点阵星核", short: "点阵星核", pts: "1,650 pts", desc: "3D 点阵经纬 + 陀螺环遮挡 + 大圆弧线" },
  { id: "crystal", label: "02 晶化光尘", short: "晶化光尘", pts: "2,100 pts", desc: "烟熏晶壳 + 涡旋光尘 + 微电丝" },
  { id: "ferro", label: "03 磁流粒子", short: "磁流粒子", pts: "1,850 pts", desc: "液态谐波粒子云 + 光标引力隆起" },
];

export const SPHERE_TONES = [
  {
    id: "platinum",
    name: "铂金冰银",
    swatch: "linear-gradient(135deg, #ffffff 0%, #bae6fd 55%, #94a3b8 100%)",
    hi: [248, 250, 255],
    mid: [186, 218, 255],
    low: [100, 128, 168],
    rimRgb: "226, 240, 255",
    ambient: "rgba(186, 224, 255, 0.12)",
    accentHex: "#bae6fd",
  },
  {
    id: "champagne",
    name: "香槟暖金",
    swatch: "linear-gradient(135deg, #fef3c7 0%, #fde68a 55%, #a8a29e 100%)",
    hi: [255, 250, 240],
    mid: [246, 214, 152],
    low: [154, 126, 86],
    rimRgb: "254, 240, 206",
    ambient: "rgba(246, 208, 138, 0.11)",
    accentHex: "#fde68a",
  },
  {
    id: "glacier",
    name: "冰川星蓝",
    swatch: "linear-gradient(135deg, #cffafe 0%, #7dd3fc 55%, #818cf8 100%)",
    hi: [236, 250, 255],
    mid: [118, 188, 255],
    low: [68, 112, 188],
    rimRgb: "147, 210, 255",
    ambient: "rgba(96, 175, 255, 0.13)",
    accentHex: "#7dd3fc",
  },
];

export const THEME_IDS = new Set(THEMES.map((item) => item.id));
export const DEFAULT_THEME = "obsidian";
const STORAGE_KEY = "ferry_ui_theme_v3";
const SPHERE_MODE_KEY = "ferry_sphere_mode";
const SPHERE_TONE_KEY = "ferry_sphere_tone";
const STAGE_MODE_KEY = "ferry_stage_mode";

export function normalizeTheme(id) {
  return THEME_IDS.has(id) ? id : DEFAULT_THEME;
}

export function getThemeMeta(id) {
  return THEMES.find((item) => item.id === id) || THEMES[0];
}

export function loadStoredTheme() {
  try {
    return normalizeTheme(window.localStorage.getItem(STORAGE_KEY) || DEFAULT_THEME);
  } catch {
    return DEFAULT_THEME;
  }
}

export function applyTheme(id) {
  const next = normalizeTheme(id);
  document.documentElement.dataset.theme = next;
  try {
    window.localStorage.setItem(STORAGE_KEY, next);
  } catch {
    /* 忽略受限存储环境 */
  }
  return next;
}

export function loadSphereMode() {
  try {
    const v = window.localStorage.getItem(SPHERE_MODE_KEY);
    return SPHERE_MODES.some((m) => m.id === v) ? v : "globe";
  } catch {
    return "globe";
  }
}

export function saveSphereMode(id) {
  try {
    window.localStorage.setItem(SPHERE_MODE_KEY, id);
  } catch { /* ignore */ }
}

export function loadSphereTone() {
  try {
    const v = window.localStorage.getItem(SPHERE_TONE_KEY);
    return SPHERE_TONES.some((t) => t.id === v) ? v : "platinum";
  } catch {
    return "platinum";
  }
}

export function saveSphereTone(id) {
  try {
    window.localStorage.setItem(SPHERE_TONE_KEY, id);
  } catch { /* ignore */ }
}

export function loadStageMode() {
  try {
    const v = window.localStorage.getItem(STAGE_MODE_KEY);
    return v === "list" ? "list" : "orbit";
  } catch {
    return "orbit";
  }
}

export function saveStageMode(mode) {
  try {
    window.localStorage.setItem(STAGE_MODE_KEY, mode);
  } catch { /* ignore */ }
}
