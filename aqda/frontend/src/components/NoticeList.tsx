import { X } from 'lucide-react';
import { closeNotice, holdNotice, letGoOfNotice, useNotices } from './notices';

/** The messages at the bottom of the window (see notices.ts). Unlike an alert they take
 *  neither the focus nor the text being typed. */
export function NoticeList() {
  const notices = useNotices();
  // A message stays as long as the mouse or the keyboard is on it.
  const letGo = (id: number, box: HTMLElement, focused: EventTarget | null) => {
    if (!box.matches(':hover') && !box.contains(focused as Node | null)) letGoOfNotice(id);
  };
  return (
    <div className="aqda-notices fixed inset-x-0 bottom-4 z-[80] flex flex-col items-center gap-2 px-4 pointer-events-none">
      {notices.map((notice) => (
        <div
          key={notice.id}
          className={`pointer-events-auto flex items-start gap-3 max-w-lg rounded-lg border px-4 py-2.5 text-sm shadow-lg ${
            notice.failed ? 'border-red-200 bg-red-50 text-red-900' : 'border-gray-700 bg-gray-800 text-white'
          }`}
          role={notice.failed ? 'alert' : 'status'}
          onMouseEnter={() => holdNotice(notice.id)}
          onMouseLeave={(e) => letGo(notice.id, e.currentTarget, window.document.activeElement)}
          onFocus={() => holdNotice(notice.id)}
          onBlur={(e) => letGo(notice.id, e.currentTarget, e.relatedTarget)}
          data-notice={notice.failed ? 'failed' : 'done'}
        >
          <span className="min-w-0 max-h-60 overflow-auto break-words whitespace-pre-line">{notice.text}</span>
          {notice.action && (
            <button
              onClick={() => { closeNotice(notice.id); notice.action!.run(); }}
              className="shrink-0 font-medium underline hover:no-underline"
            >
              {notice.action.label}
            </button>
          )}
          <button
            onClick={() => closeNotice(notice.id)}
            className="mt-0.5 shrink-0 opacity-60 hover:opacity-100"
            title="Close"
            aria-label="Close"
          >
            <X size={14} />
          </button>
        </div>
      ))}
    </div>
  );
}
