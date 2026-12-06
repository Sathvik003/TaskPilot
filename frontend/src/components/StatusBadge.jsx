import { Wifi, WifiOff } from 'lucide-react';

export default function StatusBadge({ online = false }) {
  return (
    <div
      className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-full text-xs font-medium border transition-colors duration-200 ${
        online
          ? 'bg-emerald-500/10 border-emerald-500/20 text-emerald-400'
          : 'bg-dark-700 border-dark-500/50 text-slate-500'
      }`}
    >
      <span className="relative flex h-2 w-2">
        {online && (
          <span className="animate-ping absolute inline-flex h-full w-full rounded-full bg-emerald-400 opacity-75" />
        )}
        <span
          className={`relative inline-flex rounded-full h-2 w-2 ${
            online ? 'bg-emerald-400' : 'bg-slate-600'
          }`}
        />
      </span>
      {online ? (
        <>
          <Wifi size={12} /> Agent Online
        </>
      ) : (
        <>
          <WifiOff size={12} /> Agent Offline
        </>
      )}
    </div>
  );
}
