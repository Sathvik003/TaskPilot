import { motionAllowed } from './motionPrefs';

const COLORS = ['#7770E8', '#22C55E', '#F59E0B', '#EC4899', '#38BDF8'];

/**
 * Particle-burst feedback (interaction 22): a short burst of small particles from the centre
 * of `el` to celebrate a finished task (a conversion that completed, a ZIP that is ready).
 * Decorative only (aria-hidden, pointer-events: none), removed after it plays, skipped with
 * reduced motion or without the Web Animations API. Returns the number of particles made.
 */
export function burst(el, { count = 18, spread = 70 } = {}) {
  if (!el || !motionAllowed() || typeof document === 'undefined') return 0;
  const probe = document.createElement('span');
  if (typeof probe.animate !== 'function') return 0;
  const rect = el.getBoundingClientRect();
  const layer = document.createElement('span');
  layer.setAttribute('aria-hidden', 'true');
  layer.className = 'tp-burst-layer';
  layer.style.cssText = `position:fixed;left:${rect.left + rect.width / 2}px;top:${rect.top + rect.height / 2}px;width:0;height:0;pointer-events:none;z-index:60;`;
  document.body.appendChild(layer);
  let pending = count;
  for (let i = 0; i < count; i += 1) {
    const p = document.createElement('span');
    const size = 4 + Math.random() * 4;
    p.style.cssText = `position:absolute;left:${-size / 2}px;top:${-size / 2}px;width:${size}px;height:${size}px;border-radius:${i % 3 ? '50%' : '2px'};background:${COLORS[i % COLORS.length]};`;
    layer.appendChild(p);
    const angle = (Math.PI * 2 * i) / count + Math.random() * 0.4;
    const dist = spread * (0.6 + Math.random() * 0.6);
    const x = Math.cos(angle) * dist;
    const y = Math.sin(angle) * dist;
    const a = p.animate(
      [
        { transform: 'translate(0, 0) scale(1)', opacity: 1 },
        { transform: `translate(${x}px, ${y}px) scale(1)`, opacity: 1, offset: 0.7 },
        { transform: `translate(${x * 1.1}px, ${y * 1.1 + 18}px) scale(0.4)`, opacity: 0 },
      ],
      { duration: 700 + Math.random() * 250, easing: 'cubic-bezier(0.22, 1, 0.36, 1)' },
    );
    a.onfinish = () => {
      pending -= 1;
      if (pending <= 0) layer.remove();
    };
  }
  window.setTimeout(() => layer.remove(), 1400);
  return count;
}
