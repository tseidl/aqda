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

type MemoIdentity = { project_id: number; created_at: string; modified_at: string; title: string };

/** Identity of a memo that survives a collaborator's version replacing its ID. */
export const memoDraftKey = (memo: MemoIdentity) =>
  [memo.project_id, memo.created_at, memo.modified_at, memo.title].join('\u0000');

/** The memo a kept edit belongs to, or undefined when that cannot be said for certain.
 *
 *  The memo as it was when the edit was made is the first choice. A collaborator's edit
 *  changes its title or its time of change, so the fallback is the memo of this project
 *  created at the same moment. Either way the memo must be the only candidate: an edit
 *  offered on the wrong memo would replace that memo's text. */
export function memoForDraft<T extends MemoIdentity>(draft: MemoDraft, memos: T[]): T | undefined {
  const exact = memos.filter((memo) => memoDraftKey(memo) === draft.key);
  if (exact.length > 0) return exact.length === 1 ? exact[0] : undefined;
  // After a collaborator changed the memo's text it still has its time of creation and its
  // title (or, when only its ID was replaced, its time of change). A memo that shares only
  // the second of its creation is another memo; so is, to be safe, one that was retitled:
  // its kept edit stays in the list below for copying.
  const [project, createdAt, modifiedAt, title] = draft.key.split('\u0000');
  if (!createdAt) return undefined;
  const sameStart = memos.filter(
    (memo) => String(memo.project_id) === project && memo.created_at === createdAt
      && (memo.title === title || memo.modified_at === modifiedAt),
  );
  return sameStart.length === 1 ? sameStart[0] : undefined;
}

// Keep (or replace) the unsaved edit for one memo.
export function keepMemoDraft(draft: MemoDraft) {
  publish([...snapshot.filter((kept) => kept.key !== draft.key), draft]);
}

// Forget the kept edit for one memo, once it is saved or discarded.
export function dropMemoDraft(key: string) {
  if (snapshot.some((kept) => kept.key === key)) {
    publish(snapshot.filter((kept) => kept.key !== key));
  }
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
