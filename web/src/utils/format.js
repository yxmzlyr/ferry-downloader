const UNITS = ["B", "KB", "MB", "GB", "TB"];

export function formatBytes(value, digits = 1) {
  const size = Number(value) || 0;
  if (size <= 0) return "0 B";
  let index = 0;
  let current = size;
  while (current >= 1024 && index < UNITS.length - 1) {
    current /= 1024;
    index += 1;
  }
  const fixed = current >= 100 || index === 0 ? 0 : digits;
  return `${current.toFixed(fixed)} ${UNITS[index]}`;
}

export function formatSpeed(bytesPerSecond) {
  if (!bytesPerSecond) return "—";
  return `${formatBytes(bytesPerSecond)}/s`;
}

export function formatEta(seconds) {
  if (seconds === null || seconds === undefined || !Number.isFinite(seconds) || seconds <= 0) return "—";
  if (seconds < 60) return `${Math.max(1, Math.round(seconds))} 秒`;
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分 ${Math.round(seconds % 60)} 秒`;
  return `${Math.floor(seconds / 3600)} 小时 ${Math.round((seconds % 3600) / 60)} 分`;
}

export function progressOf(task) {
  if (task.status === "done") return 1;
  if (!task.total) return 0;
  return Math.min(1, task.downloaded / task.total);
}

export function percentOf(task) {
  if (task.status === "done") return 100;
  if (!task.total) return 0;
  return Math.min(100, (task.downloaded / task.total) * 100);
}

const STATUS_META = {
  queued: { label: "排队中", tone: "neutral" },
  probing: { label: "解析中", tone: "neutral" },
  downloading: { label: "下载中", tone: "active" },
  merging: { label: "合并校验", tone: "active" },
  paused: { label: "已暂停", tone: "muted" },
  done: { label: "已完成", tone: "ok" },
  error: { label: "失败", tone: "bad" },
  cancelled: { label: "已取消", tone: "muted" },
};

export function statusMeta(status) {
  return STATUS_META[status] || { label: status, tone: "neutral" };
}

export function shortPath(path, limit = 46) {
  if (!path) return "";
  if (path.length <= limit) return path;
  const head = path.slice(0, 14);
  const tail = path.slice(-(limit - 17));
  return `${head}…${tail}`;
}

export function extractUrls(text) {
  return String(text || "")
    .split(/[\s,;]+/)
    .map((item) => item.trim())
    .filter((item) => /^(https?:\/\/|magnet:\?)/i.test(item));
}

export const KIND_META = {
  http: { label: "直链", icon: "download" },
  hls: { label: "HLS 流", icon: "video" },
  torrent: { label: "BT", icon: "magnet" },
  video: { label: "视频", icon: "video" },
  browser: { label: "网页直抓", icon: "source" },
};

export function kindMeta(kind) {
  return KIND_META[kind] || KIND_META.http;
}

export function progressText(task) {
  if (task.kind === "hls") return `${task.downloaded} / ${task.total || "?"} 片`;
  if (task.kind === "torrent" && !task.total) return "正在获取元数据";
  const total = task.total ? formatBytes(task.total) : "未知大小";
  return `${formatBytes(task.downloaded)} / ${total}`;
}

export function formatDuration(seconds) {
  const value = Number(seconds) || 0;
  if (value <= 0) return "—";
  const minutes = Math.floor(value / 60);
  const rest = Math.round(value % 60);
  return minutes ? `${minutes} 分 ${rest} 秒` : `${rest} 秒`;
}

export function formatAgo(timestamp) {
  if (!timestamp) return "尚未检查";
  const diff = Date.now() / 1000 - timestamp;
  if (diff < 60) return "刚刚";
  if (diff < 3600) return `${Math.floor(diff / 60)} 分钟前`;
  if (diff < 86400) return `${Math.floor(diff / 3600)} 小时前`;
  return `${Math.floor(diff / 86400)} 天前`;
}
