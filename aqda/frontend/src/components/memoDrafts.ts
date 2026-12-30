import { useSyncExternalStore } from 'react';

/** A memo edit the server did not accept, kept until it is restored, saved, or discarded. */
export interface MemoDraft {
  key: string;
  projectId: number;
  title: string;
  content: string;
}

// Kept edits survive a reload of the page; they stay in this browser on this computer.
const STORAGE_KEY = 'aqda.memoDrafts';
const listeners = new Set<() => void>();
let snapshot: MemoDraft[] = readStored();

// Load kept edits from an earlier page session.
function readStored(): MemoDraft[] {
  try {
    const parsed = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? '[]');
    return Array.isArray(parsed) ? parsed : [];
  } catch {
    return [];
  }
}

// Store the kept edits and tell subscribed components.
function publish(next: MemoDraft[]) {
  snapshot = next;
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify(next));
  } catch {
    // storage unavailable or full: the edits stay available until the page is closed
  }
  listeners.forEach((listener) => listener());
}

// Another tab of AQDA keeps or drops edits in the same storage; follow it, so that saving
// here does not write an older list over that tab's kept edits.
if (typeof window !== 'undefined') {
  window.addEventListener('storage', (event) => {
    if (event.key !== STORAGE_KEY) return;
    snapshot = readStored();
    listeners.forEach((listener) => listener());
  });
}

/** The name under which a memo's unsaved edit is kept. The time of creation belongs to it,
 *  because a project replaced by a file can have another memo under the same number. */
export const memoDraftKey = (memo: { project_id: number; id: number; created_at: string }) =>
  [memo.project_id, memo.id, memo.created_at].join('\u0000');

// Keep (or replace) the unsaved edit for one memo.
export function keepMemoDraft(draft: MemoDraft) {
  publish([...snapshot.filter((kept) => kept.key !== draft.key), draft]);
}

// Forget the kept edit for one memo, once it is saved or discarded. With `saved`, only if it
// says the same as what was saved.
export function dropMemoDraft(key: string, saved?: { title: string; content: string }) {
  const done = (kept: MemoDraft) => kept.key === key
    && (!saved || (kept.title === saved.title && kept.content === saved.content));
  if (snapshot.some(done)) publish(snapshot.filter((kept) => !done(kept)));
}

// Forget every kept edit of a project that is deleted for good, so that memo text does not
// stay behind in this browser.
export function dropMemoDraftsOfProject(projectId: number) {
  if (snapshot.some((kept) => kept.projectId === projectId)) {
    publish(snapshot.filter((kept) => kept.projectId !== projectId));
  }
}

/** Kept memo edits of one project; components re-render when the set changes. */
export function useMemoDrafts(projectId: number): MemoDraft[] {
  const all = useSyncExternalStore(
    (listener) => {
      listeners.add(listener);
      return () => { listeners.delete(listener); };
    },
    () => snapshot,
  );
  return all.filter((draft) => draft.projectId === projectId);
}

// Every memo save and delete in the app, one after another.
let queue: Promise<unknown> = Promise.resolve();

/** Run a memo request after all earlier ones, so an older save can never land last. */
export function queueMemoRequest<T>(request: () => Promise<T>): Promise<T> {
  const result = queue.then(request);
  queue = result.catch(() => undefined);
  return result;
}
