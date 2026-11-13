import { useEffect, useId, useRef, useState } from "react";
import { Check } from "lucide-react";
import { currentPalette, PALETTES, setPalette, type Palette } from "../palette";

/** A small colour-palette picker: one swatch button that opens a list of the three palettes.
 * Keyboard: Enter/Space opens, arrow keys move, Escape closes and returns focus. */
export function PaletteSwitcher({ className = "" }: { className?: string }) {
  const [open, setOpen] = useState(false);
  const [palette, setLocal] = useState<Palette>(() => currentPalette());
  const btn = useRef<HTMLButtonElement>(null);
  const list = useRef<HTMLUListElement>(null);
  const menuId = useId();
  const active = PALETTES.find((p) => p.id === palette) ?? PALETTES[0];

  useEffect(() => {
    const sync = () => setLocal(currentPalette());
    window.addEventListener("ido:palette", sync);
    return () => window.removeEventListener("ido:palette", sync);
  }, []);

  useEffect(() => {
    if (!open) return;
    const items = list.current?.querySelectorAll<HTMLButtonElement>("button");
    const current = Array.from(items ?? []).find((b) => b.getAttribute("aria-checked") === "true");
    (current ?? items?.[0])?.focus();
    const onDown = (e: MouseEvent) => {
      if (!list.current?.contains(e.target as Node) && !btn.current?.contains(e.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", onDown);
    return () => document.removeEventListener("mousedown", onDown);
  }, [open]);

  function choose(p: Palette) {
    setPalette(p);
    setLocal(p);
    setOpen(false);
    btn.current?.focus();
  }

  function onKey(e: React.KeyboardEvent<HTMLUListElement>) {
    const items = Array.from(list.current?.querySelectorAll<HTMLButtonElement>("button") ?? []);
    const i = items.indexOf(document.activeElement as HTMLButtonElement);
    if (e.key === "Escape") {
      e.preventDefault();
      setOpen(false);
      btn.current?.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n = items.length;
      items[(i + (e.key === "ArrowDown" ? 1 : n - 1) + n) % n]?.focus();
    } else if (e.key === "Tab") {
      setOpen(false);
    }
  }

  return (
    <div className={`relative ${className}`}>
      <button
        ref={btn}
        type="button"
        className="palette-trigger"
        aria-haspopup="true"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        aria-label={`Colour palette: ${active.label}. Change palette`}
        title={`Colour palette: ${active.label}`}
        onClick={() => setOpen((o) => !o)}
      >
        <span aria-hidden className="palette-dot" style={{ background: active.swatch }} />
        <span className="hidden text-xs font-semibold sm:inline">{active.label}</span>
      </button>
      {open && (
        <ul id={menuId} ref={list} role="menu" aria-label="Colour palette" className="palette-menu" onKeyDown={onKey}>
          {PALETTES.map((p) => (
            <li key={p.id} role="none">
              <button
                type="button"
                role="menuitemradio"
                aria-checked={p.id === palette}
                className="palette-item"
                onClick={() => choose(p.id)}
              >
                <span aria-hidden className="palette-dot size-5" style={{ background: p.swatch }} />
                <span className="flex-1 text-left">{p.label}</span>
                {p.id === palette && <Check aria-hidden size={15} />}
              </button>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}
