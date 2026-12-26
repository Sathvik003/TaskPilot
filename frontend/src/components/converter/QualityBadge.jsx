/**
 * PDF -> Word quality grade from the backend's evidence-based checks (text completeness,
 * reading order, structure, page size, fonts). The grade describes text and structure
 * fidelity only; it never claims an exact visual match.
 */
const GRADE_STYLES = {
  high: { label: 'High fidelity', className: 'bg-emerald-500/12 text-emerald-800 border-emerald-300/70' },
  good: { label: 'Good fidelity', className: 'bg-sky-500/10 text-sky-800 border-sky-300/70' },
  needs_review: { label: 'Needs review', className: 'bg-amber-500/12 text-amber-900 border-amber-300/80' },
  poor: { label: 'Poor fidelity', className: 'bg-rose-500/12 text-rose-800 border-rose-300/80' },
  image_based: { label: 'Image-based (not editable)', className: 'bg-slate-500/10 text-slate-700 border-slate-300/80' },
};

export default function QualityBadge({ quality }) {
  if (!quality || !GRADE_STYLES[quality.grade]) return null;
  const style = GRADE_STYLES[quality.grade];
  const label = quality.label || style.label;
  return (
    <span
      title={quality.summary || label}
      aria-label={`Conversion quality: ${label}`}
      className={`inline-flex items-center px-2 py-0.5 rounded-full border text-[10px] font-semibold ${style.className}`}
    >
      {label}
    </span>
  );
}
