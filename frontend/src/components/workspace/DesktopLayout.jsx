import Sidebar from '../Sidebar';
import TopBar from './TopBar';
import RollbackUndoToast from './RollbackUndoToast';
import RadialWheelModal from '../converter/RadialWheelModal';
import { useWorkspace } from '../../context/workspaceStore';

export default function DesktopLayout({ children, revealProgress = 1 }) {
  const { mainScrollRef, reducedMotion } = useWorkspace();

  const clamped = Math.max(0, Math.min(1, revealProgress));
  const isTransitioning = clamped < 0.999 && !reducedMotion;
  const sidebarShiftX = isTransitioning ? (1 - clamped) * -28 : 0;
  const topbarShiftY = isTransitioning ? (1 - clamped) * -14 : 0;

  return (
    <div className="flex h-screen overflow-hidden bg-[#F5F5F2] text-[#191A1D]">
      <div
        className="flex-shrink-0 relative z-30"
        style={
          isTransitioning
            ? { transform: `translate3d(${sidebarShiftX.toFixed(1)}px, 0, 0)`, willChange: 'transform' }
            : undefined
        }
      >
        <Sidebar />
      </div>
      <div className="flex-1 flex flex-col min-w-0 h-screen overflow-hidden">
        <div
          className="relative z-30"
          style={
            isTransitioning
              ? { transform: `translate3d(0, ${topbarShiftY.toFixed(1)}px, 0)`, willChange: 'transform' }
              : undefined
          }
        >
          <TopBar />
        </div>
        <main
          ref={mainScrollRef}
          className="flex-1 overflow-y-auto overflow-x-hidden relative z-10"
        >
          {children}
        </main>
      </div>
      {clamped >= 0.98 && <RollbackUndoToast />}
      {clamped >= 0.98 && <RadialWheelModal />}
    </div>
  );
}
