import { FolderOpen, FileSearch, FolderTree, FileText } from 'lucide-react';

const prompts = [
  {
    text: 'Organize my Downloads folder',
    icon: FolderOpen,
    color: 'from-blue-500/10 to-blue-600/5',
    border: 'border-blue-500/10 hover:border-blue-500/25',
    iconColor: 'text-blue-400',
  },
  {
    text: 'Find duplicate files',
    icon: FileSearch,
    color: 'from-amber-500/10 to-amber-600/5',
    border: 'border-amber-500/10 hover:border-amber-500/25',
    iconColor: 'text-amber-400',
  },
  {
    text: 'Organize my project folders',
    icon: FolderTree,
    color: 'from-emerald-500/10 to-emerald-600/5',
    border: 'border-emerald-500/10 hover:border-emerald-500/25',
    iconColor: 'text-emerald-400',
  },
  {
    text: 'Summarize my documents',
    icon: FileText,
    color: 'from-violet-500/10 to-violet-600/5',
    border: 'border-violet-500/10 hover:border-violet-500/25',
    iconColor: 'text-violet-400',
  },
];

export default function PromptCards({ onSelect }) {
  return (
    <div className="grid grid-cols-2 lg:grid-cols-4 gap-3 animate-slide-up">
      {prompts.map((prompt, i) => {
        const Icon = prompt.icon;
        return (
          <button
            key={i}
            onClick={() => onSelect(prompt.text)}
            className={`group relative flex flex-col items-start gap-3 p-4 rounded-xl bg-gradient-to-br ${prompt.color} border ${prompt.border} transition-all duration-200 hover:-translate-y-0.5 hover:shadow-lg hover:shadow-black/20 cursor-pointer text-left`}
          >
            <div className="p-2 rounded-lg bg-dark-800/60">
              <Icon size={18} className={prompt.iconColor} />
            </div>
            <span className="text-[12.5px] text-slate-300 font-medium leading-snug">
              {prompt.text}
            </span>
          </button>
        );
      })}
    </div>
  );
}
