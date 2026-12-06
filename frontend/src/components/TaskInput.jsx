import { Send, Sparkles } from 'lucide-react';

export default function TaskInput({ value, onChange, onSubmit }) {
  const handleKeyDown = (e) => {
    if (e.key === 'Enter' && !e.shiftKey) {
      e.preventDefault();
      onSubmit();
    }
  };

  return (
    <div className="relative animate-fade-in">
      <div className="relative group">
        <div className="absolute -inset-0.5 bg-gradient-to-r from-accent-500/20 via-accent-400/10 to-accent-600/20 rounded-2xl blur-sm opacity-0 group-focus-within:opacity-100 transition-opacity duration-300" />
        <div className="relative flex items-center bg-dark-800 border border-dark-500/50 rounded-2xl focus-within:border-accent-500/40 transition-all duration-200">
          <Sparkles size={18} className="ml-5 text-slate-600 flex-shrink-0" />
          <textarea
            value={value}
            onChange={(e) => onChange(e.target.value)}
            onKeyDown={handleKeyDown}
            placeholder="What would you like TaskPilot to do?"
            rows={1}
            className="flex-1 bg-transparent text-[14px] text-slate-200 placeholder-slate-600 px-4 py-4 outline-none resize-none font-medium"
          />
          <button
            onClick={onSubmit}
            disabled={!value.trim()}
            className={`mr-3 p-2.5 rounded-xl transition-all duration-200 cursor-pointer flex-shrink-0 ${
              value.trim()
                ? 'bg-accent-500 text-white shadow-lg shadow-accent-500/25 hover:bg-accent-400 hover:shadow-accent-400/30 active:scale-95'
                : 'bg-dark-700 text-slate-600 cursor-not-allowed'
            }`}
          >
            <Send size={16} />
          </button>
        </div>
      </div>
    </div>
  );
}
