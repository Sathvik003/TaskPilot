import {
  CheckCircle2,
  Clock,
  AlertCircle,
  Activity,
} from 'lucide-react';

const activityLog = [
  {
    id: 1,
    action: 'Scanned Downloads folder — 247 files found',
    time: '2 min ago',
    status: 'completed',
  },
  {
    id: 2,
    action: 'Categorized 180 files into 6 groups',
    time: '1 min ago',
    status: 'completed',
  },
  {
    id: 3,
    action: 'Creating sub-folder: Images',
    time: 'Just now',
    status: 'pending',
  },
  {
    id: 4,
    action: 'Failed to access System32 directory — permission denied',
    time: '5 min ago',
    status: 'failed',
  },
  {
    id: 5,
    action: 'Moved 42 image files to Images folder',
    time: '3 min ago',
    status: 'completed',
  },
];

function StatusIcon({ status }) {
  switch (status) {
    case 'completed':
      return <CheckCircle2 size={14} className="text-emerald-400" />;
    case 'pending':
      return <Clock size={14} className="text-amber-400" />;
    case 'failed':
      return <AlertCircle size={14} className="text-red-400" />;
    default:
      return null;
  }
}

function statusBadge(status) {
  const styles = {
    completed: 'text-emerald-400 bg-emerald-500/10',
    pending: 'text-amber-400 bg-amber-500/10',
    failed: 'text-red-400 bg-red-500/10',
  };
  const labels = {
    completed: 'Completed',
    pending: 'Pending',
    failed: 'Failed',
  };
  return (
    <span className={`text-[10px] font-semibold px-2 py-0.5 rounded-full whitespace-nowrap ${styles[status]}`}>
      {labels[status]}
    </span>
  );
}

export default function ActivityPanel() {
  return (
    <div className="bg-dark-850 border border-dark-500/40 rounded-2xl overflow-hidden animate-slide-up">
      {/* Header */}
      <div className="flex items-center gap-2.5 px-5 py-3.5 border-b border-dark-600/50">
        <Activity size={16} className="text-accent-400" />
        <h3 className="text-sm font-semibold text-white">Activity Log</h3>
        <span className="text-[10px] font-medium text-slate-500 bg-dark-600 px-2 py-0.5 rounded-full">
          Live
        </span>
      </div>

      {/* Log entries */}
      <div className="divide-y divide-dark-600/30">
        {activityLog.map((entry) => (
          <div
            key={entry.id}
            className="flex items-center gap-3 px-5 py-3 hover:bg-dark-700/30 transition-colors duration-150"
          >
            <StatusIcon status={entry.status} />
            <p className="text-[12.5px] text-slate-300 flex-1 truncate">{entry.action}</p>
            <span className="text-[10px] text-slate-600 whitespace-nowrap mr-2">{entry.time}</span>
            {statusBadge(entry.status)}
          </div>
        ))}
      </div>
    </div>
  );
}
