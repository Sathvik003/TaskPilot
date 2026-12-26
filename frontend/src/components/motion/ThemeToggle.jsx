import { useEffect, useState } from 'react';
import { Moon, Sun } from 'lucide-react';
import ExpandingIconButton from './ExpandingIconButton';
import IconMorph from './IconMorph';
import { currentTheme, switchTheme } from './theme';

/** Light / dark switch: reveal from the click point (14), sun-moon morph (7), label on hover (8). */
export default function ThemeToggle() {
  const [theme, setTheme] = useState(() => currentTheme());
  useEffect(() => {
    const sync = (e) => setTheme(e.detail || currentTheme());
    window.addEventListener('taskpilot:theme', sync);
    return () => window.removeEventListener('taskpilot:theme', sync);
  }, []);
  const dark = theme === 'dark';
  return (
    <ExpandingIconButton
      label="Dark theme"
      aria-pressed={dark}
      data-testid="theme-toggle"
      className="bg-white border-[#191A1D]/[0.09] text-[#5A5B63] hover:text-[#191A1D] hover:bg-[#F5F5F2]"
      icon={<IconMorph active={dark} from={Sun} to={Moon} size={15} />}
      onClick={(e) => {
        const next = dark ? 'light' : 'dark';
        // Keyboard activation has no pointer position: reveal from the button's centre.
        const r = e.currentTarget.getBoundingClientRect();
        const x = e.clientX || r.left + r.width / 2;
        const y = e.clientY || r.top + r.height / 2;
        switchTheme(next, x, y);
        setTheme(next);
      }}
    />
  );
}
