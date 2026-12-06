import { useState } from 'react';
import {
  CheckCircle2,
  Circle,
  Loader2,
  ListChecks,
  Play,
  Pencil,
} from 'lucide-react';

const samplePlan = [
  { id: 1, text: 'Scan the Downloads folder for all files', status: 'completed' },
  { id: 2, text: 'Categorize files by type (images, documents, archives, media)', status: 'completed' },
  { id: 3, text: 'Create organized sub-folders for each category', status: 'in-progress' },
  { id: 4, text: 'Move files into the appropriate folders', status: 'pending' },
  { id: 5, text: 'Generate a summary report of changes', status: 'pending' },
];

function StepIcon({ status }) {
  switch (status) {
    case 'completed':
      return <CheckCircle2 size={16} className="text-emerald-400 flex-shrink-0" />;
    case 'in-progress':
      return <Loader2 size={16} className="text-accent-400 animate-spin flex-shrink-0" />;
    default:
      return <Circle size={16} className="text-slate-600 flex-shrink-0" />;
  }
}

function statusLabel(status) {
  switch (status) {
    case 'completed':
      return <span className="text-[10px] font-medium text-emerald-400 bg-emerald-500/10 px-2 py-0.5 rounded-full">Done</span>;
    case 'in-progress':
      return <span className="text-[10px] font-medium text-accent-400 bg-accent-500/10 px-2 py-0.5 rounded-full">Running</span>;
    default:
      return <span className="text-[10px] font-medium text-slate-500 bg-dark-600 px-2 py-0.5 rounded-full">Pending</span>;
  }
}

export default function PlanPreview() {
  const [approved, setApproved] = useState(false);
  const [editing, setEditing] = useState(false);

  const handleApprove = () => {
    setApproved(true);
    setEditing(false);
    setTimeout(() => setApproved(false), 2500);
  };

  const handleEdit = () => {
    setEditing(true);
    setTimeout(() => setEditing(false), 2500);
  };

  return (
    <div className="bg-dark-850 border border-dark-500/40 rounded-2xl overflow-hidden animate-slide-up">
      {/* Header */}
      <div className="flex items-center justify-between px-5 py-3.5 border-b border-dark-600/50">
        <div className="flex items-center gap-2.5">
          <ListChecks size={16} className="text-accent-400" />
          <h3 className="text-sm font-semibold text-white">Task Plan</h3>
          <span className="text-[10px] font-medium text-slate-500 bg-dark-600 px-2 py-0.5 rounded-full">
            {samplePlan.length} steps
          </span>
        </div>
      </div>

      {/* Steps */}
      <div className="px-5 py-3">
        <ul className="space-y-1">
          {samplePlan.map((step) => (
            <li
              key={step.id}
              className="flex items-center gap-3 py-2.5 px-3 rounded-lg hover:bg-dark-700/50 transition-colors duration-150 group"
            >
              <StepIcon status={step.status} />
              <span className="text-[13px] text-slate-300 font-medium flex-1">
                <span className="text-slate-600 mr-2 text-xs">{step.id}.</span>
                {step.text}
              </span>
              {statusLabel(step.status)}
            </li>
          ))}
        </ul>
      </div>

      {/* Actions */}
      <div className="flex items-center gap-2.5 px-5 py-3.5 border-t border-dark-600/50 bg-dark-900/50">
        <button
          onClick={handleApprove}
          className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold transition-all duration-200 cursor-pointer ${
            approved
              ? 'bg-emerald-500/15 border border-emerald-500/30 text-emerald-400'
              : 'bg-accent-500 text-white hover:bg-accent-400 shadow-lg shadow-accent-500/20 hover:shadow-accent-400/25 active:scale-[0.97]'
          }`}
        >
          {approved ? (
            <>
              <CheckCircle2 size={14} /> Plan Approved
            </>
          ) : (
            <>
              <Play size={14} /> Approve Plan
            </>
          )}
        </button>
        <button
          onClick={handleEdit}
          className={`flex items-center gap-2 px-4 py-2 rounded-xl text-xs font-semibold border transition-all duration-200 cursor-pointer ${
            editing
              ? 'bg-amber-500/10 border-amber-500/30 text-amber-400'
              : 'bg-transparent border-dark-500/50 text-slate-400 hover:text-white hover:border-slate-500 active:scale-[0.97]'
          }`}
        >
          <Pencil size={14} />
          {editing ? 'Edit Mode Active' : 'Edit Plan'}
        </button>
      </div>
    </div>
  );
}
