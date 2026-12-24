// What an image or a video on the whole screen answers to: pinch, double tap, drag, a swipe to the next one, the
// keys. The rules are plain functions (relay/test/web-visor.test.ts); the screen that uses them is views/entregas.js.

import { h } from './dom.js';

export const ZOOM_MAX = 8;
/** An image smaller than the screen grows to fill it, up to this many times its size: past that it is only blur. */
const GROW_MAX = 4;
/** Between two taps of a double tap; a single one is only known to be single after it. */
const DOUBLE_MS = 300;
const TAP_SLOP = 10;

const clamp = (v, low, high) => Math.max(low, Math.min(high, v));

/** The size an image is drawn at to use all of a `w`×`h` stage without being cut. */
export function fitBox(natW, natH, w, h2) {
  if (!(natW > 0 && natH > 0 && w > 0 && h2 > 0)) return { w: 0, h: 0 };
  const k = Math.min(w / natW, h2 / natH, GROW_MAX);
  return { w: Math.round(natW * k), h: Math.round(natH * k) };
}

/** How much a double tap zooms: until the image covers the stage, and always enough to notice (2 to 5 times). */
export function doubleZoom(fit, w, h2) {
  if (!fit.w || !fit.h) return 2.5;
  return clamp(Math.max(w / fit.w, h2 / fit.h), 2, 5);
}

/** What a finger that moved (`dx`, `dy`) in `ms` asks for: 1 the next one, -1 the previous one, 0 nothing. */
export function swipeStep(dx, dy, ms, width) {
  const x = Math.abs(dx);
  if (x < Math.abs(dy) * 1.5) return 0;
  const far = x > Math.min(120, (width || 400) * 0.22);
  const quick = x > 36 && x / Math.max(1, ms) > 0.45;
  return far || quick ? (dx < 0 ? 1 : -1) : 0;
}

/** Whether `el` is inside something that scrolls sideways (a wide table, code): there a swipe is its own. */
export function scrollsSideways(el, root) {
  for (let at = el; at && at !== root && at.nodeType === 1; at = at.parentNode) {
    if (at.scrollWidth > at.clientWidth + 4 && /auto|scroll/.test(getComputedStyle(at).overflowX)) return true;
  }
  return false;
}

/** What a key asks the viewer: `prev`, `next`, `close` or ''. What is being typed or played keeps its keys. */
export function keyAsk(event) {
  if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey || event.shiftKey) return '';
  const target = event.target && event.target.nodeType === 1 ? event.target : null;
  const tag = target ? String(target.localName || '') : '';
  if (/^(input|textarea|select)$/.test(tag) || (target && target.isContentEditable)) return '';
  if (event.key === 'Escape') return 'close';
  if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return '';
  if (/^(video|audio)$/.test(tag) || (target && scrollsSideways(target, null))) return '';
  return event.key === 'ArrowLeft' ? 'prev' : 'next';
}

/**
 * A swipe over something that keeps its own gestures (a document that scrolls, a video with its controls): looked at
 * only when the finger leaves, so that nothing of theirs is taken. `skip(target, touch)` leaves one alone.
 */
export function onSwipe(target, step, skip = () => false) {
  let from = null;
  target.addEventListener('touchstart', (e) => {
    const t = e.touches[0];
    from = e.touches.length === 1 && !skip(e.target, t) ? { x: t.clientX, y: t.clientY, at: performance.now() } : null;
  }, { passive: true });
  target.addEventListener('touchcancel', () => {
    from = null;
  }, { passive: true });
  target.addEventListener('touchend', (e) => {
    const start = from;
    from = null;
    if (!start || e.touches.length || document.fullscreenElement) return;
    const t = e.changedTouches[0];
    const ms = performance.now() - start.at;
    const way = ms < 700 ? swipeStep(t.clientX - start.x, t.clientY - start.y, ms, innerWidth) : 0;
    if (way) step(way);
  }, { passive: true });
}

/**
 * An image that uses all of its stage and zooms: pinch, double tap (or double click), the wheel, and drag once it is
 * bigger. At its own size a finger that slides sideways asks for another one: `onStep(1 | -1)`, with `can(way)` to
 * know whether there is one. `onTap()` is a single touch. Returns `{el, by(factor), reset()}`.
 */
export function zoomable(img, { onStep = null, onTap = null, can = () => true } = {}) {
  const stage = h('div', { class: 'zoom' }, img);
  let fit = { w: 0, h: 0 };
  let scale = 1;
  let x = 0;
  let y = 0;
  let last = null;        // the last tap, to know the second of a double one
  let tapping = 0;
  let pinch = null;
  let drag = null;
  const points = new Map();

  function draw(pull = 0) {
    img.style.transform = scale > 1 || pull ? `translate(${x + pull}px, ${y}px) scale(${scale})` : 'none';
    stage.classList.toggle('zoomed', scale > 1);
  }

  function apply() {
    if (scale <= 1.01) {
      scale = 1;
      x = 0;
      y = 0;
    }
    // as far as its edges reach the stage's: an image that fits a side stays centred on it
    const maxX = Math.max(0, (fit.w * scale - stage.clientWidth) / 2);
    const maxY = Math.max(0, (fit.h * scale - stage.clientHeight) / 2);
    x = clamp(x, -maxX, maxX);
    y = clamp(y, -maxY, maxY);
    draw();
  }

  function measure() {
    fit = fitBox(img.naturalWidth, img.naturalHeight, stage.clientWidth, stage.clientHeight);
    if (!fit.w) return;
    img.style.width = fit.w + 'px';
    img.style.height = fit.h + 'px';
    apply();
  }
  img.addEventListener('load', measure);
  // the phone turned, the window changed, the bar went away: the image takes the new size
  if (typeof ResizeObserver === 'function') new ResizeObserver(measure).observe(stage);

  function zoomTo(next, cx, cy) {
    const rect = stage.getBoundingClientRect();
    const px = cx == null ? 0 : cx - rect.left - rect.width / 2;
    const py = cy == null ? 0 : cy - rect.top - rect.height / 2;
    const target = clamp(next, 1, ZOOM_MAX);
    const ratio = target / scale;
    x = px - (px - x) * ratio;
    y = py - (py - y) * ratio;
    scale = target;
    apply();
  }

  const startDrag = (p, moved) => {
    drag = { x: p.x, y: p.y, ox: x, oy: y, at: performance.now(), moved, swipe: scale === 1 && p.touch && !moved };
  };
  const middle = () => {
    const [a, b] = [...points.values()];
    return { x: (a.x + b.x) / 2, y: (a.y + b.y) / 2, dist: Math.hypot(a.x - b.x, a.y - b.y) || 1 };
  };

  stage.addEventListener('pointerdown', (e) => {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    points.set(e.pointerId, { x: e.clientX, y: e.clientY, touch: e.pointerType !== 'mouse' });
    stage.classList.remove('settle');
    if (stage.setPointerCapture) stage.setPointerCapture(e.pointerId);
    if (points.size === 2) {
      pinch = { ...middle(), scale };
      drag = null;
      last = null;
      draw();
    } else if (points.size === 1) startDrag(points.get(e.pointerId), false);
  });
  stage.addEventListener('pointermove', (e) => {
    const p = points.get(e.pointerId);
    if (!p) return;
    p.x = e.clientX;
    p.y = e.clientY;
    if (pinch && points.size === 2) {
      const now = middle();
      x += now.x - pinch.x;         // two fingers also move it
      y += now.y - pinch.y;
      pinch.x = now.x;
      pinch.y = now.y;
      zoomTo(pinch.scale * (now.dist / pinch.dist), now.x, now.y);
      return;
    }
    if (!drag) return;
    const dx = e.clientX - drag.x;
    const dy = e.clientY - drag.y;
    if (Math.abs(dx) + Math.abs(dy) > TAP_SLOP) drag.moved = true;
    if (scale > 1) {
      x = drag.ox + dx;
      y = drag.oy + dy;
      apply();
    } else if (drag.swipe && drag.moved && onStep) {
      // it follows the finger; with nothing on that side, it gives a little and comes back
      draw(Math.abs(dx) > Math.abs(dy) ? dx * (can(dx < 0 ? 1 : -1) ? 1 : 0.2) : 0);
    }
  });

  function settle() {
    stage.classList.add('settle');
    apply();
  }

  stage.addEventListener('pointerup', (e) => {
    if (!points.delete(e.pointerId)) return;
    if (pinch) {
      pinch = null;
      // the finger left behind goes on dragging from where it is
      if (points.size === 1) startDrag([...points.values()][0], true);
      return;
    }
    const was = drag;
    drag = null;
    if (!was) return;
    if (was.moved) {
      const way = was.swipe && onStep ? swipeStep(e.clientX - was.x, e.clientY - was.y, performance.now() - was.at, stage.clientWidth) : 0;
      if (way && can(way)) onStep(way);
      else if (scale === 1) settle();
      return;
    }
    const now = performance.now();
    clearTimeout(tapping);
    if (last && now - last.at < DOUBLE_MS && Math.hypot(e.clientX - last.x, e.clientY - last.y) < 40) {
      last = null;
      stage.classList.add('settle');
      zoomTo(scale > 1 ? 1 : doubleZoom(fit, stage.clientWidth, stage.clientHeight), e.clientX, e.clientY);
      return;
    }
    last = { at: now, x: e.clientX, y: e.clientY };
    if (onTap && e.pointerType !== 'mouse') tapping = setTimeout(() => stage.isConnected && onTap(), DOUBLE_MS);
  });
  stage.addEventListener('pointercancel', (e) => {
    if (!points.delete(e.pointerId)) return;
    pinch = null;
    drag = null;
    last = null;
    if (scale === 1) settle();
  });
  stage.addEventListener('wheel', (e) => {
    e.preventDefault();
    stage.classList.remove('settle');
    zoomTo(scale * (e.deltaY < 0 ? 1.2 : 1 / 1.2), e.clientX, e.clientY);
  }, { passive: false });

  const smooth = (to) => {
    stage.classList.add('settle');
    zoomTo(to);
  };
  return { el: stage, by: (factor) => smooth(scale * factor), reset: () => smooth(1) };
}
