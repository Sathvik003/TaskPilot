/**
 * Keyboard shortcut parser, conflict validator, and localStorage persistence
 * for TaskPilot's File Converter radial wheel trigger.
 */

export const CONVERTER_SHORTCUT_STORAGE_KEY = 'taskpilot_converter_shortcut';
export const DEFAULT_CONVERTER_SHORTCUT = 'Ctrl+Shift+Space';

const RESERVED_SHORTCUTS = new Set([
  'Ctrl+C',
  'Ctrl+V',
  'Ctrl+X',
  'Ctrl+A',
  'Ctrl+Z',
  'Ctrl+Y',
  'Ctrl+F',
  'Ctrl+R',
  'Ctrl+W',
  'Ctrl+T',
  'Ctrl+N',
  'Ctrl+P',
  'Ctrl+S',
  'Ctrl+L',
  'Ctrl+Q',
  'Ctrl+Shift+R',
  'Ctrl+Shift+I',
  'Alt+F4',
  'Escape',
  'Enter',
  'Tab',
  'F5',
  'F11',
  'F12',
]);

const MODIFIER_KEYS = new Set(['Control', 'Shift', 'Alt', 'Meta']);

export function normalizeKeyName(rawKey) {
  if (!rawKey) return '';
  if (rawKey === ' ') return 'Space';
  if (rawKey === 'Spacebar') return 'Space';
  if (rawKey.length === 1) return rawKey.toUpperCase();
  if (/^f([1-9]|1[0-2])$/i.test(rawKey)) return rawKey.toUpperCase();
  return rawKey.charAt(0).toUpperCase() + rawKey.slice(1);
}

/**
 * Converts a KeyboardEvent into a canonical shortcut string (e.g. "Ctrl+Shift+Space").
 * Returns `{ shortcut, isModifierOnly }`.
 */
export function keyboardEventToShortcut(event) {
  if (!event) return { shortcut: '', isModifierOnly: false };

  if (MODIFIER_KEYS.has(event.key)) {
    return { shortcut: '', isModifierOnly: true };
  }

  const parts = [];
  if (event.ctrlKey || event.metaKey) parts.push('Ctrl');
  if (event.altKey) parts.push('Alt');
  if (event.shiftKey) parts.push('Shift');

  const keyName = normalizeKeyName(event.key);
  if (keyName) parts.push(keyName);

  return { shortcut: parts.join('+'), isModifierOnly: false };
}

/**
 * Validates a candidate shortcut string against conflict & modifier rules.
 * Returns `{ valid: boolean, reason: string | null }`.
 */
export function validateConverterShortcut(shortcut) {
  if (!shortcut || typeof shortcut !== 'string') {
    return { valid: false, reason: 'Press a valid key combination.' };
  }

  const tokens = shortcut.split('+').filter(Boolean);
  if (tokens.length < 2) {
    return {
      valid: false,
      reason: 'Include at least one modifier key (Ctrl, Alt, or Shift) with a key.',
    };
  }

  const hasModifier = tokens.some((t) => t === 'Ctrl' || t === 'Alt' || t === 'Shift');
  const mainKey = tokens[tokens.length - 1];
  if (!hasModifier || !mainKey || mainKey === 'Ctrl' || mainKey === 'Alt' || mainKey === 'Shift') {
    return {
      valid: false,
      reason: 'Shortcut must combine a modifier key with a non-modifier key.',
    };
  }

  // Prevent bare Shift+Letter which breaks normal uppercase typing
  const onlyShift = tokens.length === 2 && tokens[0] === 'Shift';
  if (onlyShift && mainKey.length === 1) {
    return {
      valid: false,
      reason: 'Shift + single letter interferes with normal typing. Add Ctrl or Alt.',
    };
  }

  if (RESERVED_SHORTCUTS.has(shortcut)) {
    return {
      valid: false,
      reason: `${shortcut} conflicts with a reserved system or browser shortcut.`,
    };
  }

  return { valid: true, reason: null };
}

export function loadSavedConverterShortcut() {
  try {
    const saved = window.localStorage.getItem(CONVERTER_SHORTCUT_STORAGE_KEY);
    if (saved && validateConverterShortcut(saved).valid) {
      return saved;
    }
  } catch {
    // Ignore storage read errors
  }
  return DEFAULT_CONVERTER_SHORTCUT;
}

export function saveConverterShortcut(shortcut) {
  try {
    window.localStorage.setItem(CONVERTER_SHORTCUT_STORAGE_KEY, shortcut);
  } catch {
    // Ignore storage write errors
  }
}

export function formatShortcutDisplay(shortcut) {
  return (shortcut || DEFAULT_CONVERTER_SHORTCUT).split('+').join(' + ');
}

export function doesEventMatchShortcut(event, targetShortcut) {
  if (!event || !targetShortcut) return false;
  const { shortcut, isModifierOnly } = keyboardEventToShortcut(event);
  if (isModifierOnly || !shortcut) return false;
  return shortcut === targetShortcut;
}

export function isEditableTarget(target) {
  if (!target || !(target instanceof HTMLElement)) return false;
  const tag = target.tagName;
  if (tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT') return true;
  if (target.isContentEditable) return true;
  return false;
}
