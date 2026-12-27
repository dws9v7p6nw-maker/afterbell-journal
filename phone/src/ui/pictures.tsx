// Chart screenshots. They are made smaller, then kept in this browser with the journal.
import { useEffect, useLayoutEffect, useRef, useState } from "react";
import { createPortal } from "react-dom";
import { getImage, newId } from "../data/store";
import type { Shot } from "../data/types";

const fresh = new Map<string, string>();           // added but not saved yet
const seen = new Map<string, string>();            // the ones shown last
const remember = (id: string, data: string) => { seen.delete(id); seen.set(id, data); if (seen.size > 80) seen.delete(seen.keys().next().value!); };

export async function addPicture(file: Blob): Promise<Shot> {
  const bitmap = await createImageBitmap(file).catch(() => { throw new Error("That file isn’t a picture this browser can open."); });
  const scale = Math.min(1, 2200 / Math.max(bitmap.width, bitmap.height)), canvas = document.createElement("canvas");
  canvas.width = Math.round(bitmap.width * scale); canvas.height = Math.round(bitmap.height * scale);
  const on = canvas.getContext("2d")!;
  on.fillStyle = "#fff"; on.fillRect(0, 0, canvas.width, canvas.height);
  on.drawImage(bitmap, 0, 0, canvas.width, canvas.height);
  const data = canvas.toDataURL("image/jpeg", 0.88), id = newId();
  if (!data.startsWith("data:image/jpeg")) throw new Error("That picture couldn’t be read.");
  fresh.set(id, data);
  return { id, timeframe: "" };
}
/** The pictures of a form that still have to be saved with it. */
export const newPictures = (images: Shot[]) => Object.fromEntries(images.filter((i) => fresh.has(i.id)).map((i) => [i.id, fresh.get(i.id)!]));

/** undefined: on its way. "": not there. */
function usePicture(id: string): string | undefined {
  const known = () => fresh.get(id) ?? seen.get(id), [got, setGot] = useState<{ id: string; data: string } | null>(null);
  useEffect(() => {
    if (known() != null) return;
    let here = true;
    getImage(id).then((d) => { if (d) remember(id, d); if (here) setGot({ id, data: d ?? "" }); }, () => { if (here) setGot({ id, data: "" }); });
    return () => { here = false; };
  }, [id]);
  return known() ?? (got?.id === id ? got.data : undefined);
}

/** Read only while it is near the screen. Further away it is let go of: hundreds of pictures held at once fill a phone's memory. */
export function Picture({ id, alt, onClick }: { id: string; alt: string; onClick?: () => void }) {
  const box = useRef<HTMLDivElement>(null), [near, setNear] = useState(false);
  useEffect(() => {
    const eye = new IntersectionObserver((e) => setNear(e[e.length - 1].isIntersecting), { rootMargin: "600px" });
    eye.observe(box.current!);
    return () => eye.disconnect();
  }, []);
  return <div ref={box} className="pic">{near && <Shown id={id} alt={alt} onClick={onClick} />}</div>;
}
/** Its own component, so that what it read goes when it does. (React keeps the last props a screen had, picture and all.) */
function Shown({ id, alt, onClick }: { id: string; alt: string; onClick?: () => void }) {
  const data = usePicture(id);
  return data ? <img src={data} alt={alt || "Screenshot"} draggable={false} onClick={onClick} /> : data === "" ? <span>This screenshot is missing</span> : null;
}

const FullPicture = ({ id, alt, at }: { id: string; alt: string; at: React.RefObject<HTMLImageElement | null> }) => <img ref={at} src={usePicture(id) || undefined} alt={alt || "Screenshot"} draggable={false} />;

/** One picture on the whole screen: pinch, double-tap or the mouse wheel to zoom, swipe or the arrow keys for the next one. */
export function Viewer({ images, start, onClose }: { images: Shot[]; start: number; onClose: (at: number) => void }) {
  // Another tab can take pictures off the trade while one is open here: then the nearest one left is shown, or none.
  const [want, setI] = useState(start), i = Math.min(want, images.length - 1), stage = useRef<HTMLDivElement>(null), img = useRef<HTMLImageElement>(null), done = useRef<HTMLButtonElement>(null), z = useRef({ s: 1, x: 0, y: 0 });
  const close = useRef(() => {});
  close.current = () => onClose(i);
  const step = (by: number) => setI((v) => Math.max(0, Math.min(images.length - 1, v + by)));
  const apply = () => { if (img.current) img.current.style.transform = `translate(${z.current.x}px, ${z.current.y}px) scale(${z.current.s})`; };
  useLayoutEffect(() => { z.current = { s: 1, x: 0, y: 0 }; apply(); }, [i]);
  useEffect(() => {
    const root = document.documentElement, was = root.style.overflow, from = document.activeElement as HTMLElement | null;
    root.style.overflow = "hidden";
    done.current?.focus();
    const key = (e: KeyboardEvent) => {
      if (e.key === "Escape") { e.stopImmediatePropagation(); close.current(); }
      if (e.key === "ArrowRight") step(1);
      if (e.key === "ArrowLeft") step(-1);
    };
    addEventListener("keydown", key, true);
    return () => { root.style.overflow = was; removeEventListener("keydown", key, true); from?.focus(); };
  }, []);

  useEffect(() => {
    const el = stage.current!, points = new Map<number, { x: number; y: number }>();
    let pinch: { d: number; s: number; px: number; py: number } | null = null, pan: { sx: number; sy: number; x: number; y: number; moved: boolean } | null = null, tapped = 0;
    const local = (x: number, y: number) => { const r = el.getBoundingClientRect(); return { x: x - r.left - (img.current?.offsetLeft ?? 0), y: y - r.top - (img.current?.offsetTop ?? 0) }; };
    const keepIn = () => {
      const w = img.current?.offsetWidth ?? 0, h = img.current?.offsetHeight ?? 0, v = z.current;
      v.x = Math.min(0, Math.max(w - v.s * w, v.x));
      v.y = v.s * h <= el.clientHeight ? (h - v.s * h) / 2 : Math.min(0, Math.max(h - v.s * h, v.y));
    };
    const begin = () => {
      const [a, b] = [...points.values()];
      pinch = pan = null;
      if (b) { const m = local((a.x + b.x) / 2, (a.y + b.y) / 2); pinch = { d: Math.hypot(a.x - b.x, a.y - b.y) || 1, s: z.current.s, px: (m.x - z.current.x) / z.current.s, py: (m.y - z.current.y) / z.current.s }; }
      else if (a) pan = { sx: a.x, sy: a.y, x: z.current.x, y: z.current.y, moved: false };
    };
    const down = (e: PointerEvent) => { el.setPointerCapture?.(e.pointerId); points.set(e.pointerId, { x: e.clientX, y: e.clientY }); begin(); };
    const move = (e: PointerEvent) => {
      if (!points.has(e.pointerId)) return;
      points.set(e.pointerId, { x: e.clientX, y: e.clientY });
      const [a, b] = [...points.values()];
      if (pinch && b) {
        const s = Math.min(6, Math.max(0.8, (pinch.s * Math.hypot(a.x - b.x, a.y - b.y)) / pinch.d)), m = local((a.x + b.x) / 2, (a.y + b.y) / 2);
        z.current = { s, x: m.x - pinch.px * s, y: m.y - pinch.py * s };
      } else if (pan) {
        const dx = e.clientX - pan.sx, dy = e.clientY - pan.sy;
        if (Math.hypot(dx, dy) > 8) pan.moved = true;
        if (z.current.s > 1) { z.current.x = pan.x + dx; z.current.y = pan.y + dy; }
      }
      apply();
    };
    const up = (e: PointerEvent) => {
      if (!points.delete(e.pointerId)) return;
      if (!points.size && pan) {
        if (!pan.moved) {
          const now = Date.now(), m = local(e.clientX, e.clientY);
          if (now - tapped < 320) { tapped = 0; z.current = z.current.s > 1 ? { s: 1, x: 0, y: 0 } : { s: 2.5, x: m.x * -1.5, y: m.y * -1.5 }; } else tapped = now;
        } else if (z.current.s <= 1) {
          const dx = e.clientX - pan.sx, dy = e.clientY - pan.sy;
          if (Math.abs(dx) > 60 && Math.abs(dx) > Math.abs(dy)) step(dx < 0 ? 1 : -1); else if (dy > 110 && dy > Math.abs(dx)) close.current();
        }
      }
      if (z.current.s <= 1.02) z.current = { s: 1, x: 0, y: 0 }; else keepIn();
      apply(); begin();
    };
    const wheel = (e: WheelEvent) => {
      e.preventDefault();
      const s = Math.min(6, Math.max(1, z.current.s * (e.deltaY < 0 ? 1.15 : 0.87))), m = local(e.clientX, e.clientY), px = (m.x - z.current.x) / z.current.s, py = (m.y - z.current.y) / z.current.s;
      z.current = s === 1 ? { s: 1, x: 0, y: 0 } : { s, x: m.x - px * s, y: m.y - py * s };
      if (s > 1) keepIn();
      apply();
    };
    el.addEventListener("pointerdown", down); el.addEventListener("pointermove", move); el.addEventListener("pointerup", up); el.addEventListener("pointercancel", up); el.addEventListener("wheel", wheel, { passive: false });
    return () => { el.removeEventListener("pointerdown", down); el.removeEventListener("pointermove", move); el.removeEventListener("pointerup", up); el.removeEventListener("pointercancel", up); el.removeEventListener("wheel", wheel); };
  }, []);

  useEffect(() => { if (!images.length) close.current(); }, [images.length]);
  const shown = images[i];
  if (!shown) return null;
  return createPortal(
    <div className="gviewer" role="dialog" aria-modal="true" aria-label="Screenshot">
      <div className="gvtop"><button type="button" ref={done} className="tbtn strong" onClick={() => onClose(i)}>Done</button><span className="gvtf">{shown.timeframe}</span></div>
      <div className="gstage" ref={stage}><FullPicture key={shown.id} id={shown.id} alt={shown.timeframe} at={img} /></div>
      <div className="gvfoot">
        {images.length > 1 && images.map((im, k) => <button type="button" key={im.id} className={k === i ? "on" : ""} onClick={() => setI(k)}>{im.timeframe || `Picture ${k + 1}`}</button>)}
        <span className="gvhint">Pinch, double-tap or scroll to zoom</span>
      </div>
    </div>, document.body);
}
