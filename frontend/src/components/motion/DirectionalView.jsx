import { useState } from 'react';
import { motionAllowed } from './motionPrefs';

/**
 * Direction-aware transition (interaction 9): content for a later position (next tab, next
 * page in the navigation order) slides in from the right, an earlier one from the left.
 * `index` is the position of the current view; `viewKey` identifies it.
 */
export default function DirectionalView({ viewKey, index, children, className = '' }) {
  const [nav, setNav] = useState({ key: viewKey, index, dir: 'none' });
  if (nav.key !== viewKey) {
    // Derived during render (React's "adjust state when a prop changes" pattern).
    setNav({ key: viewKey, index, dir: index > nav.index ? 'forward' : index < nav.index ? 'back' : 'none' });
  }
  const dir = motionAllowed() && nav.key === viewKey ? nav.dir : 'none';
  return (
    <div key={viewKey} data-direction={dir} className={`tp-dir-view ${dir !== 'none' ? `tp-dir-${dir}` : ''} ${className}`}>
      {children}
    </div>
  );
}
