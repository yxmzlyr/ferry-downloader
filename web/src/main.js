import { createApp } from "vue";
import App from "./App.vue";
import "./styles/base.css";
import { applyTheme, loadStoredTheme } from "./utils/themes";

applyTheme(loadStoredTheme());
createApp(App).mount("#app");
