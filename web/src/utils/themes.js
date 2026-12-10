export const THEMES = [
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

export const THEME_IDS = new Set(THEMES.map((item) => item.id));
export const DEFAULT_THEME = "arc";
const STORAGE_KEY = "ferry_ui_theme";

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
