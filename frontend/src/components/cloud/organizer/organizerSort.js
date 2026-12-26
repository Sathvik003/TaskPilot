/** File sorting for the web organizer's file list (animated sorting, interaction 10). */
export const SORTS = [
  { id: 'upload', label: 'Upload order' },
  { id: 'name', label: 'Name' },
  { id: 'size', label: 'Size' },
  { id: 'type', label: 'Type' },
];

/** Sorts a copy of the file list; 'upload' keeps the server's order. */
export function sortFiles(list, key, dir) {
  if (key === 'upload') return dir === 'desc' ? [...list].reverse() : list;
  const by = {
    name: (a, b) => a.name.localeCompare(b.name, undefined, { numeric: true, sensitivity: 'base' }),
    size: (a, b) => (a.size_bytes || 0) - (b.size_bytes || 0),
    type: (a, b) => (a.extension || '').localeCompare(b.extension || '') || a.name.localeCompare(b.name),
  }[key];
  const sorted = [...list].sort(by);
  return dir === 'desc' ? sorted.reverse() : sorted;
}
