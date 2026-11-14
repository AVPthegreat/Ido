import { useEffect, useRef } from "react";
import { startAurora } from "../aurora";

/** The animated colour field behind every page (src/aurora.ts). Decorative: hidden from assistive tech.
 *  `calm` is for pages with text straight on the field (the dashboard, sign-in).
 *  The CSS gradient on .ido-backdrop shows until the canvas paints (and stays if it cannot). */
export function Backdrop({ scroll = false, calm = false }: { scroll?: boolean; calm?: boolean }) {
  const canvas = useRef<HTMLCanvasElement>(null);
  useEffect(
    () => (canvas.current ? startAurora(canvas.current, { scroll, intensity: calm ? 0.8 : 1 }) : undefined),
    [scroll, calm]
  );
  return (
    <div aria-hidden className="ido-backdrop">
      <canvas ref={canvas} className="ido-aurora" />
      <div className="ido-grain" />
    </div>
  );
}
