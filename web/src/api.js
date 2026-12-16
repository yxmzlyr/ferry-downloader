const HEADERS = { "Content-Type": "application/json", "x-duocheng-client": "1" };

async function request(path, { method = "GET", body } = {}) {
  const response = await fetch(path, {
    method,
    headers: method === "GET" ? undefined : HEADERS,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  const text = await response.text();
  const data = text ? JSON.parse(text) : null;
  if (!response.ok) {
    const detail = data && data.detail ? data.detail : `请求失败（${response.status}）`;
    throw new Error(typeof detail === "string" ? detail : "请求参数不合法");
  }
  return data;
}

export const api = {
  list: () => request("/api/tasks"),
  probe: (payload) => request("/api/probe", { method: "POST", body: payload }),
  create: (payload) => request("/api/tasks", { method: "POST", body: payload }),
  patchTask: (id, patch) => request(`/api/tasks/${id}`, { method: "PATCH", body: patch }),
  reprobeTask: (id) => request(`/api/tasks/${id}/reprobe`, { method: "POST" }),
  pause: (id) => request(`/api/tasks/${id}/pause`, { method: "POST" }),
  resume: (id) => request(`/api/tasks/${id}/resume`, { method: "POST" }),
  cancel: (id) => request(`/api/tasks/${id}/cancel`, { method: "POST" }),
  remove: (id, deleteFile) =>
    request(`/api/tasks/${id}?delete_file=${deleteFile ? "true" : "false"}`, { method: "DELETE" }),
  pauseAll: () => request("/api/tasks/pause-all", { method: "POST" }),
  resumeAll: () => request("/api/tasks/resume-all", { method: "POST" }),
  retryFailed: () => request("/api/tasks/retry-failed", { method: "POST" }),
  clearDone: (deleteFiles = false) =>
    request(`/api/tasks/clear-done?delete_files=${deleteFiles ? "true" : "false"}`, { method: "POST" }),

  settings: () => request("/api/settings"),
  patchSettings: (patch) => request("/api/settings", { method: "PATCH", body: patch }),
  overview: () => request("/api/system/overview"),
  detectProxy: () => request("/api/system/detect-proxy", { method: "POST" }),
  readClipboard: () => request("/api/system/clipboard"),
  reveal: (path) => request("/api/system/reveal", { method: "POST", body: { path } }),
  openFile: (path) => request("/api/system/open", { method: "POST", body: { path } }),
  pickFolder: (initial) => request("/api/system/pick-folder", { method: "POST", body: { initial } }),
  pickFile: (initial, patterns = "*.txt") =>
    request("/api/system/pick-file", { method: "POST", body: { initial, patterns } }),

  subscriptions: () => request("/api/subscriptions"),
  createSubscription: (payload) => request("/api/subscriptions", { method: "POST", body: payload }),
  updateSubscription: (id, patch) => request(`/api/subscriptions/${id}`, { method: "PATCH", body: patch }),
  deleteSubscription: (id) => request(`/api/subscriptions/${id}`, { method: "DELETE" }),
  checkSubscription: (id) => request(`/api/subscriptions/${id}/check`, { method: "POST" }),

  updateStatus: () => request("/api/update"),
  updateCheck: (source) =>
    request("/api/update/check", {
      method: "POST",
      body: source !== undefined ? { source } : undefined,
    }),
  updateImport: (path) => request("/api/update/import", { method: "POST", body: { path } }),
  updatePick: (version) => request("/api/update/pick", { method: "POST", body: { version } }),
  updateDownload: (version) => request("/api/update/download", { method: "POST", body: { version } }),
  updateApply: () => request("/api/update/apply", { method: "POST" }),
  quit: () => request("/api/system/quit", { method: "POST" }),

  quarkStatus: () => request("/api/quark/status"),
  quarkQrStart: () => request("/api/quark/login/qr", { method: "POST" }),
  quarkQrPoll: (sessionId) => request(`/api/quark/login/qr/${encodeURIComponent(sessionId)}`),
  quarkImport: (browser) => request("/api/quark/login/import", { method: "POST", body: { browser } }),
  quarkLogout: () => request("/api/quark/logout", { method: "POST" }),
  quarkList: (payload) => request("/api/quark/list", { method: "POST", body: payload }),
  quarkDownload: (payload) => request("/api/quark/download", { method: "POST", body: payload }),
};
