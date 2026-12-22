import "@fontsource-variable/space-grotesk/wght.css";
import "@fontsource-variable/jetbrains-mono/wght.css";
import "./i18n";
import App from "./App.svelte";
import { mount } from "svelte";
import { installWaylandShortcut } from "./lib/waylandShortcut";
import { installLinkGuard } from "./lib/utils/links";
import { installErrorRecorder } from "./lib/errorRecorder";

// First in the page's own code (imports run before it), so it sees the app mount.
installErrorRecorder();

// The theme class is set by the settings store (stores/settings.ts) when App imports it, before the first paint: dark
// unless the person picked light. Deciding it here as well let the page and the Light Mode switch disagree.

installWaylandShortcut();
installLinkGuard(); // a link never takes the window away from the app

const app = mount(App, {
  target: document.getElementById("app")!,
});

export default app;
