import { createApp } from "vue";
import App from "./App.vue";
import "./styles/base.css";
import { applyTheme, loadStoredTheme } from "./utils/themes";

if (
  typeof window !== "undefined" &&
  (window.location.search.includes("desktop=1") || Boolean(window.pywebview))
) {
  document.documentElement.dataset.desktop = "1";
}

applyTheme(loadStoredTheme());
createApp(App).mount("#app");
