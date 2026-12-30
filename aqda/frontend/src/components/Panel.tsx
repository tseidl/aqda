import { useContext, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import { PanelHeaderSlot } from './panelHeader';

/** A side panel: its one heading with the buttons beside it, and the content below. */
export function Panel({ label, buttons, children }: {
  label: string;
  buttons: ReactNode;
  children: ReactNode;
}) {
  const [slot, setSlot] = useState<HTMLElement | null>(null);
  return (
    <>
      <div className="px-3 py-2 border-b border-gray-100 flex items-center justify-between gap-2 shrink-0">
        <span className="text-xs font-semibold text-gray-500 uppercase tracking-wider">{label}</span>
        <div className="flex items-center gap-1 min-w-0">
          <div ref={setSlot} className="flex items-center gap-1 min-w-0" />
          {buttons}
        </div>
      </div>
      <PanelHeaderSlot.Provider value={slot}>{children}</PanelHeaderSlot.Provider>
    </>
  );
}

/** What a panel's content shows in the panel's heading row: its buttons, or a count. */
export function PanelActions({ children }: { children: ReactNode }) {
  const slot = useContext(PanelHeaderSlot);
  return slot && createPortal(children, slot);
}
