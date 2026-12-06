import { CheckSquare, Clock, Zap } from 'lucide-react';

const stats = [
  {
    label: 'Tasks Completed',
    value: '128',
    change: '+12 this week',
    icon: CheckSquare,
    color: 'text-emerald-400',
    bgColor: 'bg-emerald-500/10',
  },
  {
    label: 'Time Saved',
    value: '34h',
    change: '+2.5h today',
    icon: Clock,
    color: 'text-blue-400',
    bgColor: 'bg-blue-500/10',
  },
  {
    label: 'Successful Automations',
    value: '96%',
    change: '↑ 3% from last month',
    icon: Zap,
    color: 'text-amber-400',
    bgColor: 'bg-amber-500/10',
  },
];

export default function StatsBar() {
  return (
    <div className="grid grid-cols-1 sm:grid-cols-3 gap-3 animate-slide-up">
      {stats.map((stat, i) => {
        const Icon = stat.icon;
        return (
          <div
            key={i}
            className="bg-dark-850 border border-dark-500/40 rounded-2xl p-5 flex items-start gap-4 hover:border-dark-400/50 transition-all duration-200 group"
          >
            <div className={`p-2.5 rounded-xl ${stat.bgColor}`}>
              <Icon size={18} className={stat.color} />
            </div>
            <div>
              <p className="text-[22px] font-bold text-white leading-none tracking-tight">
                {stat.value}
              </p>
              <p className="text-[12px] text-slate-400 font-medium mt-1">{stat.label}</p>
              <p className="text-[10.5px] text-slate-600 mt-0.5">{stat.change}</p>
            </div>
          </div>
        );
      })}
    </div>
  );
}
