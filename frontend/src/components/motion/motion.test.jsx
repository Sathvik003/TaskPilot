import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useRef, useState } from 'react';
import AnimatedNumber from './AnimatedNumber';
import TabIndicator from './TabIndicator';
import ExpandableRegion from './ExpandableRegion';
import DirectionalView from './DirectionalView';
import IconMorph from './IconMorph';
import ExpandingIconButton from './ExpandingIconButton';
import useFlipList from './useFlipList';
import useElasticOverscroll from './useElasticOverscroll';
import SwipeToAction from './SwipeToAction';
import HoldToConfirmButton from './HoldToConfirmButton';
import SelectionToolbar from './SelectionToolbar';
import ConnectedSteps from './ConnectedSteps';
import { EmptySwap, SkeletonSwap } from './Presence';
import ThemeToggle from './ThemeToggle';
import { burst } from './particleBurst';
import { useMagnetic, useSpotlight } from './pointerEffects';
import { applyTheme, currentTheme, switchTheme } from './theme';
import { motionAllowed } from './motionPrefs';
import ConversionFileList from '../converter/ConversionFileList';
import { sortFiles } from '../cloud/organizer/organizerSort';
import { Moon, Sun } from 'lucide-react';

const motionOn = () => {
  globalThis.__TP_MOTION__ = true;
};

/** Gives an element a fixed layout box (jsdom has no layout). */
function setRect(el, { left = 0, top = 0, width = 100, height = 30 }) {
  el.getBoundingClientRect = () => ({ left, top, width, height, right: left + width, bottom: top + height, x: left, y: top });
}

afterEach(() => {
  document.documentElement.classList.remove('dark', 'reduced-motion');
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('motion preferences', () => {
  it('turns motion off for the app reduced-motion setting', () => {
    motionOn();
    expect(motionAllowed()).toBe(true);
    document.documentElement.classList.add('reduced-motion');
    expect(motionAllowed()).toBe(false);
  });

  it('turns motion off for the operating-system preference', () => {
    motionOn();
    vi.stubGlobal('matchMedia', (q) => ({ matches: q.includes('reduce'), media: q }));
    window.matchMedia = globalThis.matchMedia;
    expect(motionAllowed()).toBe(false);
    delete window.matchMedia;
  });
});

describe('3 / 12 · AnimatedNumber', () => {
  it('shows the real value at once when motion is off', () => {
    const { rerender } = render(<AnimatedNumber value={10} />);
    expect(screen.getByText('10')).toBeInTheDocument();
    rerender(<AnimatedNumber value={2500} />);
    expect(screen.getByText('2,500')).toBeInTheDocument();
  });

  it('counts up through in-between values and can be retargeted mid-count', () => {
    motionOn();
    const frames = [];
    vi.stubGlobal('requestAnimationFrame', (cb) => frames.push(cb));
    vi.stubGlobal('cancelAnimationFrame', () => {});
    let now = 1000;
    vi.spyOn(performance, 'now').mockImplementation(() => now);
    const flush = (t) => {
      now = t;
      const run = frames.splice(0);
      act(() => run.forEach((cb) => cb(t)));
    };
    const { container, rerender } = render(<AnimatedNumber value={0} duration={1000} />);
    rerender(<AnimatedNumber value={100} duration={1000} />);
    flush(1500); // halfway: ease-out cubic gives 87.5
    const mid = Number(container.textContent);
    expect(mid).toBeGreaterThan(0);
    expect(mid).toBeLessThan(100);
    // Retarget while counting: it continues from the number on screen, not from 0 or 100.
    rerender(<AnimatedNumber value={0} duration={1000} />);
    flush(1600);
    const after = Number(container.textContent);
    expect(after).toBeLessThanOrEqual(mid);
    expect(after).toBeGreaterThan(0);
    flush(3000);
    expect(container.textContent).toBe('0');
  });
});

function Tabs({ active }) {
  return (
    <div className="relative" data-testid="tabs">
      <TabIndicator activeKey={active} />
      {['a', 'b'].map((k, i) => (
        <button key={k} type="button" aria-selected={active === k} data-left={i * 120} data-width={100 + i * 20}>
          {k}
        </button>
      ))}
    </div>
  );
}

describe('2 · TabIndicator', () => {
  const original = HTMLButtonElement.prototype.getBoundingClientRect;
  beforeEach(() => {
    HTMLButtonElement.prototype.getBoundingClientRect = function rect() {
      const left = Number(this.dataset.left || 0);
      const width = Number(this.dataset.width || 0);
      return { left, top: 0, width, height: 30, right: left + width, bottom: 30, x: left, y: 0 };
    };
  });
  afterEach(() => {
    HTMLButtonElement.prototype.getBoundingClientRect = original;
  });

  it('sits under the selected tab and moves to the next one', () => {
    const { rerender } = render(<Tabs active="a" />);
    const indicator = screen.getByTestId('tab-indicator');
    expect(indicator.style.transform).toContain('translate3d(0px, 0px, 0)');
    expect(indicator.style.width).toBe('100px');
    rerender(<Tabs active="b" />);
    expect(indicator.dataset.active).toBe('b');
    expect(indicator.style.transform).toContain('translate3d(120px, 0px, 0)');
    expect(indicator.style.width).toBe('120px');
  });
});

describe('4 · ExpandableRegion', () => {
  it('mounts content only while open', () => {
    const { rerender } = render(<ExpandableRegion open={false}>Body text</ExpandableRegion>);
    expect(screen.queryByText('Body text')).not.toBeInTheDocument();
    rerender(<ExpandableRegion open>Body text</ExpandableRegion>);
    expect(screen.getByText('Body text')).toBeInTheDocument();
    rerender(<ExpandableRegion open={false}>Body text</ExpandableRegion>);
    expect(screen.queryByText('Body text')).not.toBeInTheDocument();
  });

  it('with motion, keeps content mounted while it collapses, then removes it', () => {
    motionOn();
    vi.useFakeTimers();
    const { rerender } = render(<ExpandableRegion open duration={300}>Body text</ExpandableRegion>);
    rerender(<ExpandableRegion open={false} duration={300}>Body text</ExpandableRegion>);
    expect(screen.getByText('Body text')).toBeInTheDocument();
    act(() => vi.advanceTimersByTime(400));
    expect(screen.queryByText('Body text')).not.toBeInTheDocument();
  });
});

describe('9 · DirectionalView', () => {
  it('slides forward for a later view and back for an earlier one', () => {
    motionOn();
    const { rerender, container } = render(<DirectionalView viewKey="a" index={0}>A</DirectionalView>);
    expect(container.firstChild.dataset.direction).toBe('none');
    rerender(<DirectionalView viewKey="c" index={2}>C</DirectionalView>);
    expect(container.firstChild.dataset.direction).toBe('forward');
    expect(container.firstChild.className).toContain('tp-dir-forward');
    rerender(<DirectionalView viewKey="b" index={1}>B</DirectionalView>);
    expect(container.firstChild.dataset.direction).toBe('back');
  });

  it('does not slide with reduced motion', () => {
    const { rerender, container } = render(<DirectionalView viewKey="a" index={0}>A</DirectionalView>);
    rerender(<DirectionalView viewKey="b" index={1}>B</DirectionalView>);
    expect(container.firstChild.dataset.direction).toBe('none');
  });
});

describe('7 / 8 · IconMorph and ExpandingIconButton', () => {
  it('morphs between two icons and keeps the label as the accessible name', () => {
    const { container, rerender } = render(
      <ExpandingIconButton label="Dark theme" icon={<IconMorph active={false} from={Sun} to={Moon} />} />,
    );
    expect(screen.getByRole('button', { name: 'Dark theme' })).toBeInTheDocument();
    expect(container.querySelector('[data-morph]').dataset.morph).toBe('from');
    rerender(<ExpandingIconButton label="Dark theme" icon={<IconMorph active from={Sun} to={Moon} />} />);
    expect(container.querySelector('[data-morph]').dataset.morph).toBe('to');
  });
});

function FlipList({ order }) {
  const ref = useRef(null);
  useFlipList(ref, [order.join(',')]);
  return (
    <div ref={ref}>
      {order.map((k) => (
        <div key={k} data-flip-key={k} ref={(el) => el && setRect(el, { top: order.indexOf(k) * 40 })}>
          {k}
        </div>
      ))}
    </div>
  );
}

describe('10 / 12 · FLIP list', () => {
  beforeEach(() => {
    Element.prototype.animate = vi.fn(() => ({ cancel: vi.fn(), onfinish: null }));
  });
  afterEach(() => {
    delete Element.prototype.animate;
  });

  it('animates rows from their old position to the new one when the order changes', () => {
    motionOn();
    const { rerender } = render(<FlipList order={['a', 'b', 'c']} />);
    expect(Element.prototype.animate).not.toHaveBeenCalled(); // no animation on first render
    rerender(<FlipList order={['c', 'a', 'b']} />);
    const moves = Element.prototype.animate.mock.calls.map((c) => c[0][0].transform);
    expect(moves).toContain('translate(0px, -40px)'); // a: was at 0, now at 40
    expect(moves).toContain('translate(0px, 80px)'); // c: was at 80, now at 0
  });

  it('a reorder mid-animation cancels the running one and starts from the current position', () => {
    motionOn();
    const cancel = vi.fn();
    Element.prototype.animate = vi.fn(() => ({ cancel, onfinish: null }));
    const { rerender } = render(<FlipList order={['a', 'b']} />);
    rerender(<FlipList order={['b', 'a']} />);
    rerender(<FlipList order={['a', 'b']} />);
    expect(cancel).toHaveBeenCalled();
  });

  it('does nothing with reduced motion', () => {
    const { rerender } = render(<FlipList order={['a', 'b']} />);
    rerender(<FlipList order={['b', 'a']} />);
    expect(Element.prototype.animate).not.toHaveBeenCalled();
  });
});

function Elastic() {
  const ref = useElasticOverscroll();
  return (
    <div ref={ref} data-testid="scroller">
      <div data-testid="content">rows</div>
    </div>
  );
}

describe('18 · Elastic overscroll', () => {
  it('stretches the content at the top edge and never changes the scroll position', () => {
    motionOn();
    vi.useFakeTimers();
    render(<Elastic />);
    const scroller = screen.getByTestId('scroller');
    Object.defineProperty(scroller, 'scrollHeight', { value: 500 });
    Object.defineProperty(scroller, 'clientHeight', { value: 200 });
    scroller.scrollTop = 0;
    fireEvent.wheel(scroller, { deltaY: -60 });
    expect(screen.getByTestId('content').style.transform).toMatch(/translateY\(\d/);
    expect(scroller.dataset.overscroll).toBe('top');
    expect(scroller.scrollTop).toBe(0);
    act(() => vi.advanceTimersByTime(200));
    expect(screen.getByTestId('content').style.transform).toBe('');
  });
});

describe('19 · SwipeToAction', () => {
  const swipe = (row, dx) => {
    fireEvent.pointerDown(row, { pointerId: 1, clientX: 300, clientY: 10, button: 0, pointerType: 'touch' });
    fireEvent.pointerMove(row, { pointerId: 1, clientX: 300 + dx, clientY: 12 });
    fireEvent.pointerUp(row, { pointerId: 1, clientX: 300 + dx, clientY: 12 });
  };

  it('runs the action only when swiped past the threshold', () => {
    const onAction = vi.fn();
    render(
      <SwipeToAction onAction={onAction} actionLabel="Remove">
        <div>Row</div>
      </SwipeToAction>,
    );
    const row = screen.getByText('Row').parentElement;
    Object.defineProperty(row, 'offsetWidth', { value: 400 });
    swipe(row, -60); // 60 of 400 px: springs back
    expect(onAction).not.toHaveBeenCalled();
    swipe(row, -220); // past 38%
    expect(onAction).toHaveBeenCalledTimes(1);
  });

  it('ignores vertical drags (scrolling)', () => {
    const onAction = vi.fn();
    render(
      <SwipeToAction onAction={onAction} actionLabel="Remove">
        <div>Row</div>
      </SwipeToAction>,
    );
    const row = screen.getByText('Row').parentElement;
    fireEvent.pointerDown(row, { pointerId: 1, clientX: 100, clientY: 10, button: 0 });
    fireEvent.pointerMove(row, { pointerId: 1, clientX: 80, clientY: 120 });
    fireEvent.pointerUp(row, { pointerId: 1 });
    expect(onAction).not.toHaveBeenCalled();
  });
});

describe('20 · HoldToConfirmButton', () => {
  beforeEach(() => vi.useFakeTimers());

  it('confirms only after the full hold; releasing early cancels', () => {
    const onConfirm = vi.fn();
    render(
      <HoldToConfirmButton onConfirm={onConfirm} duration={1000}>
        Delete
      </HoldToConfirmButton>,
    );
    const button = screen.getByRole('button', { name: /delete/i });
    fireEvent.click(button);
    expect(onConfirm).not.toHaveBeenCalled();

    fireEvent.pointerDown(button, { pointerId: 1, button: 0, pointerType: 'mouse' });
    expect(button).toHaveTextContent('Keep holding...');
    act(() => vi.advanceTimersByTime(600));
    fireEvent.pointerUp(button, { pointerId: 1 });
    act(() => vi.advanceTimersByTime(2000));
    expect(onConfirm).not.toHaveBeenCalled();
    expect(button).toHaveTextContent('Delete');

    fireEvent.pointerDown(button, { pointerId: 1, button: 0, pointerType: 'mouse' });
    act(() => vi.advanceTimersByTime(1000));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('works from the keyboard (hold Enter / Space) with the same rule', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirmButton onConfirm={onConfirm} duration={800}>Delete</HoldToConfirmButton>);
    const button = screen.getByRole('button', { name: /delete/i });
    fireEvent.keyDown(button, { key: 'Enter' });
    act(() => vi.advanceTimersByTime(300));
    fireEvent.keyUp(button, { key: 'Enter' });
    act(() => vi.advanceTimersByTime(1000));
    expect(onConfirm).not.toHaveBeenCalled();
    fireEvent.keyDown(button, { key: ' ' });
    act(() => vi.advanceTimersByTime(800));
    expect(onConfirm).toHaveBeenCalledTimes(1);
  });

  it('does nothing while disabled', () => {
    const onConfirm = vi.fn();
    render(<HoldToConfirmButton onConfirm={onConfirm} disabled>Delete</HoldToConfirmButton>);
    fireEvent.pointerDown(screen.getByRole('button', { name: /delete/i }), { pointerId: 1, button: 0 });
    act(() => vi.advanceTimersByTime(5000));
    expect(onConfirm).not.toHaveBeenCalled();
  });
});

describe('21 / 23 · SelectionToolbar', () => {
  it('appears with the selection, stacks the picked items, and leaves when cleared', () => {
    const onClear = vi.fn();
    const { rerender } = render(<SelectionToolbar count={0} names={[]} onClear={onClear} />);
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
    rerender(<SelectionToolbar count={2} names={['a.txt', 'b.txt']} onClear={onClear} />);
    expect(screen.getByRole('toolbar')).toHaveTextContent('2 items selected');
    expect(screen.getByTestId('selection-stack').dataset.stack).toBe('2');
    rerender(<SelectionToolbar count={5} names={['a', 'b', 'c', 'd', 'e']} onClear={onClear} />);
    expect(screen.getByTestId('selection-stack').dataset.stack).toBe('3'); // at most three cards
    fireEvent.click(screen.getByRole('button', { name: 'Clear selection' }));
    expect(onClear).toHaveBeenCalled();
    rerender(<SelectionToolbar count={0} names={[]} onClear={onClear} />);
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
  });

  it('with motion, plays a leave animation before it unmounts', () => {
    motionOn();
    vi.useFakeTimers();
    const { rerender } = render(<SelectionToolbar count={1} names={['a']} />);
    rerender(<SelectionToolbar count={0} names={[]} />);
    expect(screen.getByRole('toolbar').dataset.state).toBe('leaving');
    act(() => vi.advanceTimersByTime(300));
    expect(screen.queryByRole('toolbar')).not.toBeInTheDocument();
  });
});

describe('22 · Particle burst', () => {
  it('makes nothing with reduced motion or without the Web Animations API', () => {
    const el = document.createElement('div');
    expect(burst(el)).toBe(0);
    motionOn();
    expect(burst(el)).toBe(0); // jsdom has no Element.animate
  });

  it('creates a decorative particle layer that removes itself', () => {
    motionOn();
    const finished = [];
    Element.prototype.animate = vi.fn(() => {
      const a = { onfinish: null };
      finished.push(a);
      return a;
    });
    const el = document.createElement('div');
    document.body.appendChild(el);
    expect(burst(el, { count: 6 })).toBe(6);
    const layer = document.querySelector('.tp-burst-layer');
    expect(layer).toHaveAttribute('aria-hidden', 'true');
    finished.forEach((a) => a.onfinish?.());
    expect(document.querySelector('.tp-burst-layer')).toBeNull();
    delete Element.prototype.animate;
    el.remove();
  });
});

describe('15 · ConnectedSteps', () => {
  it('marks finished steps, the current step and fills the connector', () => {
    render(<ConnectedSteps steps={['Add', 'Choose', 'Convert', 'Done']} current={2} fraction={0.5} label="Steps" />);
    const items = screen.getAllByRole('listitem');
    expect(items[2]).toHaveAttribute('aria-current', 'step');
    expect(items[0]).not.toHaveAttribute('aria-current');
    expect(screen.getByRole('list', { name: 'Steps' })).toBeInTheDocument();
  });
});

describe('16 / 24 · Skeleton and empty-state swaps', () => {
  it('holds a skeleton while loading, then shows the content', () => {
    const { rerender } = render(
      <SkeletonSwap loading label="Loading things">
        <p>Loaded</p>
      </SkeletonSwap>,
    );
    expect(screen.getByRole('status', { name: 'Loading things' })).toBeInTheDocument();
    expect(screen.queryByText('Loaded')).not.toBeInTheDocument();
    rerender(
      <SkeletonSwap loading={false} label="Loading things">
        <p>Loaded</p>
      </SkeletonSwap>,
    );
    expect(screen.getByText('Loaded')).toBeInTheDocument();
    expect(screen.queryByTestId('skeleton')).not.toBeInTheDocument();
  });

  it('switches between a list and its empty state', () => {
    const { rerender, container } = render(<EmptySwap empty={false} emptyState={<p>Nothing here</p>}><p>List</p></EmptySwap>);
    expect(container.firstChild.dataset.view).toBe('list');
    rerender(<EmptySwap empty emptyState={<p>Nothing here</p>}><p>List</p></EmptySwap>);
    expect(screen.getByText('Nothing here')).toBeInTheDocument();
    expect(container.firstChild.dataset.view).toBe('empty');
  });

  it('with motion, the old view leaves before the empty state enters', () => {
    motionOn();
    vi.useFakeTimers();
    const { rerender, container } = render(<EmptySwap empty={false} emptyState={<p>Nothing here</p>}><p>List</p></EmptySwap>);
    rerender(<EmptySwap empty emptyState={<p>Nothing here</p>}><p>List</p></EmptySwap>);
    expect(container.firstChild.className).toContain('tp-swap-out');
    act(() => vi.advanceTimersByTime(200));
    expect(screen.getByText('Nothing here')).toBeInTheDocument();
    expect(container.firstChild.className).toContain('tp-empty-in');
  });
});

describe('14 · Theme switching', () => {
  it('switches instantly (no View Transitions in jsdom), saves the choice and updates the toggle', () => {
    applyTheme('light');
    render(<ThemeToggle />);
    const toggle = screen.getByTestId('theme-toggle');
    expect(toggle).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(toggle, { clientX: 40, clientY: 20 });
    expect(currentTheme()).toBe('dark');
    expect(document.documentElement.classList.contains('dark')).toBe(true);
    expect(window.localStorage.getItem('taskpilot.theme')).toBe('dark');
    expect(toggle).toHaveAttribute('aria-pressed', 'true');
    expect(switchTheme('light', 0, 0)).toBe('instant');
    expect(currentTheme()).toBe('light');
  });

  it('reveals from the click position when View Transitions exist', async () => {
    motionOn();
    applyTheme('light');
    const animate = vi.fn();
    document.documentElement.animate = animate;
    document.startViewTransition = vi.fn((cb) => {
      cb();
      return { ready: Promise.resolve(), finished: Promise.resolve() };
    });
    expect(switchTheme('dark', 30, 40)).toBe('animated');
    await waitFor(() => expect(animate).toHaveBeenCalled());
    expect(JSON.stringify(animate.mock.calls[0][0])).toContain('circle(0px at 30px 40px)');
    expect(currentTheme()).toBe('dark');
    delete document.startViewTransition;
    delete document.documentElement.animate;
  });
});

function Spot() {
  const ref = useRef(null);
  useSpotlight(ref);
  return <div ref={ref} data-testid="spot" />;
}

describe('6 · Mouse-following spotlight', () => {
  it('follows the pointer with a fine pointer', () => {
    motionOn();
    window.matchMedia = (q) => ({ matches: q.includes('pointer: fine'), media: q });
    render(<Spot />);
    const el = screen.getByTestId('spot');
    setRect(el, { left: 10, top: 20, width: 200, height: 100 });
    fireEvent.pointerMove(el, { clientX: 60, clientY: 70 });
    expect(el.style.getPropertyValue('--spot-x')).toBe('50px');
    expect(el.style.getPropertyValue('--spot-y')).toBe('50px');
    delete window.matchMedia;
  });
});

function ConverterHarness({ initial }) {
  const [files, setFiles] = useState(initial);
  return (
    <ConversionFileList
      files={files}
      onRemoveFile={(path) => setFiles((f) => f.filter((x) => x.original_path !== path))}
      onRestoreFile={(path, index) =>
        setFiles((f) => {
          const next = [...f];
          next.splice(index, 0, initial.find((x) => x.original_path === path));
          return next;
        })
      }
      onReorder={(from, to) =>
        setFiles((f) => {
          const next = [...f];
          const [m] = next.splice(from, 1);
          next.splice(to, 0, m);
          return next;
        })
      }
      onClearAll={() => setFiles([])}
    />
  );
}

const convFile = (name) => ({
  original_path: `C:/synthetic/${name}`,
  name,
  category: 'PDF',
  source_format: 'PDF',
  valid: true,
  size_formatted: '1 KB',
});

describe('11 / 13 / 24 · Converter file list', () => {
  const names = () => Array.from(screen.getByTestId('converter-file-rows').querySelectorAll('[data-flip-key]')).map((r) => r.dataset.flipKey.split('/').pop());

  it('reorders with the keyboard (Alt + arrow) on the drag handle', () => {
    render(<ConverterHarness initial={[convFile('a.pdf'), convFile('b.pdf'), convFile('c.pdf')]} />);
    fireEvent.keyDown(screen.getByRole('button', { name: /reorder a\.pdf/i }), { key: 'ArrowDown', altKey: true });
    expect(names()).toEqual(['b.pdf', 'a.pdf', 'c.pdf']);
  });

  it('undo puts a removed entry back in its original place and says the file was not touched', async () => {
    render(<ConverterHarness initial={[convFile('a.pdf'), convFile('b.pdf'), convFile('c.pdf')]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Remove b.pdf' }));
    await waitFor(() => expect(names()).toEqual(['a.pdf', 'c.pdf']));
    const status = screen.getByText(/the file itself is untouched/i);
    expect(status).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: /undo/i }));
    expect(names()).toEqual(['a.pdf', 'b.pdf', 'c.pdf']);
    expect(screen.queryByText(/the file itself is untouched/i)).not.toBeInTheDocument();
  });

  it('shows an empty state after the last file is removed', async () => {
    render(<ConverterHarness initial={[convFile('only.pdf')]} />);
    fireEvent.click(screen.getByRole('button', { name: 'Remove only.pdf' }));
    expect(await screen.findByTestId('converter-list-empty')).toBeInTheDocument();
  });
});

describe('10 · Organizer file sorting', () => {
  const files = [
    { name: 'b.txt', extension: '.txt', size_bytes: 30 },
    { name: 'a10.pdf', extension: '.pdf', size_bytes: 10 },
    { name: 'a2.pdf', extension: '.pdf', size_bytes: 20 },
  ];
  it('sorts by name (natural order), size and type in both directions', () => {
    expect(sortFiles(files, 'name', 'asc').map((f) => f.name)).toEqual(['a2.pdf', 'a10.pdf', 'b.txt']);
    expect(sortFiles(files, 'size', 'desc').map((f) => f.size_bytes)).toEqual([30, 20, 10]);
    expect(sortFiles(files, 'type', 'asc').map((f) => f.name)).toEqual(['a10.pdf', 'a2.pdf', 'b.txt']);
    expect(sortFiles(files, 'upload', 'asc')).toBe(files);
    expect(sortFiles(files, 'upload', 'desc').map((f) => f.name)).toEqual(['a2.pdf', 'a10.pdf', 'b.txt']);
    expect(files.map((f) => f.name)).toEqual(['b.txt', 'a10.pdf', 'a2.pdf']); // input not mutated
  });
});

describe('17 · Real-time input feedback', () => {
  it('shows a check as soon as the value is valid and a pending marker before', async () => {
    const { LiveStatus } = await import('../auth/AuthUi');
    const { validateEmail } = await import('../auth/authFormUtils');
    const { rerender } = render(<LiveStatus value="" validate={validateEmail} label="Email address" />);
    const status = screen.getByTestId('live-status-email-address');
    expect(status.dataset.state).toBe('idle');
    rerender(<LiveStatus value="someone@exa" validate={validateEmail} label="Email address" />);
    expect(status.dataset.state).toBe('invalid');
    expect(screen.queryByText('Email address looks valid')).not.toBeInTheDocument();
    rerender(<LiveStatus value="someone@example.com" validate={validateEmail} label="Email address" />);
    expect(status.dataset.state).toBe('valid');
    expect(screen.getByText('Email address looks valid')).toBeInTheDocument();
  });
});

function Magnet({ disabled = false }) {
  const ref = useRef(null);
  useMagnetic(ref, { strength: 6, radius: 70 });
  return (
    <button ref={ref} type="button" disabled={disabled}>
      Convert
    </button>
  );
}

describe('5 · Magnetic button', () => {
  // Button box: 100 x 40 at (100, 100); centre (150, 120); reach = 50 + 70 = 120 px.
  const setup = ({ fine = true, disabled = false } = {}) => {
    window.matchMedia = (q) => ({ matches: fine && q.includes('pointer: fine'), media: q });
    vi.stubGlobal('requestAnimationFrame', (cb) => {
      cb(0);
      return 1;
    });
    vi.stubGlobal('cancelAnimationFrame', () => {});
    const utils = render(<Magnet disabled={disabled} />);
    const button = screen.getByRole('button', { name: 'Convert' });
    setRect(button, { left: 100, top: 100, width: 100, height: 40 });
    return { ...utils, button };
  };
  const move = (x, y) => fireEvent.pointerMove(window, { clientX: x, clientY: y });
  const offset = (button) => button.style.translate.split(' ').map((v) => parseFloat(v));
  afterEach(() => {
    delete window.matchMedia;
  });

  it('leans toward a nearby pointer, more strongly the closer it is, and at most the strength', () => {
    motionOn();
    const { button } = setup();
    expect(button).toHaveClass('tp-magnetic');
    move(210, 120); // 60 px to the right of centre
    const [x1, y1] = offset(button);
    expect(x1).toBeGreaterThan(0);
    expect(y1).toBe(0);
    expect(button).toHaveClass('tp-magnet-active');
    move(150, 60); // 60 px above centre
    const [x2, y2] = offset(button);
    expect(x2).toBe(0);
    expect(y2).toBeLessThan(0);
    move(180, 120); // 30 px right: nearer, but the pull never exceeds the strength
    const [x3] = offset(button);
    expect(Math.abs(x3)).toBeLessThanOrEqual(6);
    expect(button.style.translate).toBe('2.25px 0.00px'); // (30/120) * 6 * 2 * (1 - 30/120) = 2.25
  });

  it('springs back when the pointer moves out of reach, leaves the window or the window loses focus', () => {
    motionOn();
    const { button } = setup();
    move(200, 120);
    expect(button.style.translate).not.toBe('');
    move(400, 120); // 250 px away, beyond the 120 px reach
    expect(button.style.translate).toBe('');
    expect(button).not.toHaveClass('tp-magnet-active');
    move(200, 120);
    fireEvent.pointerOut(window, { relatedTarget: null });
    expect(button.style.translate).toBe('');
    move(200, 120);
    fireEvent.blur(window);
    expect(button.style.translate).toBe('');
  });

  it('stays still with reduced motion, and lets go if reduced motion turns on mid-pull', () => {
    const { button } = setup(); // test default: motion off
    move(200, 120);
    expect(button.style.translate).toBe('');
    motionOn();
    move(200, 120);
    expect(button.style.translate).not.toBe('');
    document.documentElement.classList.add('reduced-motion');
    move(201, 120);
    expect(button.style.translate).toBe('');
  });

  it('ignores touch-only devices and disabled buttons', () => {
    motionOn();
    const touch = setup({ fine: false });
    move(200, 120);
    expect(touch.button.style.translate).toBe('');
    expect(touch.button).not.toHaveClass('tp-magnetic');
    touch.unmount();
    const off = setup({ disabled: true });
    move(200, 120);
    expect(off.button.style.translate).toBe('');
  });

  it('removes its listeners and offset on unmount', () => {
    motionOn();
    const { button, unmount } = setup();
    move(200, 120);
    unmount();
    expect(button.style.translate).toBe('');
    expect(button).not.toHaveClass('tp-magnetic');
  });
});
