import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import './index.css';
import './motion.css';
import './theme-dark.css';
import App from './App.jsx';
import { initTheme } from './components/motion/theme';

initTheme(); // saved (or OS) light/dark theme before the first paint

createRoot(document.getElementById('root')).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
