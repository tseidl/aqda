import { useSyncExternalStore } from 'react';

/** A short message at the bottom of the window: something that failed and has no place of its
 *  own on the page, or something just done that can be undone. */
export interface Notice {
  id: number;
  text: string;
  /** A failure stays until it is closed; anything else goes away by itself, or when the next
   *  message of its kind comes. */
  failed?: boolean;
  action?: { label: string; run: () => void };
}

const SHOWN_AT_MOST = 3;
const SHOWN_FOR = 7_000;  // milliseconds
const listeners = new Set<() => void>();
const timers = new Map<number, ReturnType<typeof setTimeout>>();
let notices: Notice[] = [];
let lastId = 0;

function publish(next: Notice[]) {
  notices = next;
  listeners.forEach((listener) => listener());
}

export function closeNotice(id: number) {
  holdNotice(id);
  publish(notices.filter((notice) => notice.id !== id));
}

/** Keep a message for as long as the mouse or the keyboard is on it (until letGoOfNotice). */
export function holdNotice(id: number) {
  clearTimeout(timers.get(id));
  timers.delete(id);
}

/** Let a message go away by itself after a while; a failure stays. */
export function letGoOfNotice(id: number) {
  holdNotice(id);
  if (notices.some((notice) => notice.id === id && !notice.failed)) {
    timers.set(id, setTimeout(() => closeNotice(id), SHOWN_FOR));
  }
}

// Show a message. The same failure again (every save, while AQDA is closed) is shown once.
// Of the things done only the last one is shown: whoever goes on has accepted the one before.
export function showNotice(notice: Omit<Notice, 'id'>) {
  const id = ++lastId;
  const next = notices.filter((shown) => (
    notice.failed ? !shown.failed || shown.text !== notice.text : shown.failed
  ));
  // No room: a message that would go away by itself makes way first, then the oldest.
  if (next.length >= SHOWN_AT_MOST) {
    next.splice(Math.max(next.findIndex((shown) => !shown.failed), 0), 1);
  }
  publish([...next, { ...notice, id }]);
  letGoOfNotice(id);
}

/** The messages shown now, the newest last. */
export function useNotices(): Notice[] {
  return useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    () => notices,
  );
}
