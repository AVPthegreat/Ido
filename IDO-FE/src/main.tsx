import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import "./index.css";
import App from "./App.tsx";
import { pickEntry } from "./entry";
import { Landing } from "./pages/Landing";
import { applyPalette } from "./palette";

applyPalette();

// "/" is the landing page, "/dashboard" the review dashboard (src/entry.ts).
const entry = pickEntry(window.location.pathname, window.location.hash);
if (entry.redirect) window.history.replaceState(null, "", entry.redirect);
if (entry.page === "dashboard") document.title = "Ido · Review dashboard";

createRoot(document.getElementById("root")!).render(
  <StrictMode>{entry.page === "dashboard" ? <App /> : <Landing />}</StrictMode>
);
