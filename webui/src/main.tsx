import { render } from "preact";
import { App } from "./components/App";
import "./styles.css";
import { applyStoredTheme } from "./theme";

applyStoredTheme();
const root = document.getElementById("app");
if (root !== null) render(<App />, root);
