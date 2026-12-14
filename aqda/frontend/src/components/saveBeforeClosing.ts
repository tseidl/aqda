import { useEffect, useRef } from 'react';
import type { QueryClient } from '@tanstack/react-query';
import { queueMemoRequest } from './memoDrafts';

/** Sends what an editor still holds unsaved. Resolves to false if that could not be saved. */
type SaveNow = () => Promise<boolean> | boolean | void;

// The editors that are open and may hold text not sent to AQDA yet: a memo or a code
// definition whose save waits for a pause in typing, a memo being typed on a passage.
const openEditors = new Set<{ current: SaveNow }>();

/** While the component is shown, "Close AQDA" asks it to save what it still holds. */
export function useSaveBeforeClosing(saveNow: SaveNow) {
  const latest = useRef(saveNow);
  useEffect(() => { latest.current = saveNow; });
  useEffect(() => {
    openEditors.add(latest);
    return () => { openEditors.delete(latest); };
  }, []);
}

/** Save everything that is still being written, and wait until AQDA has it.
 *
 *  Closing AQDA stops the program that saves; whatever is sent after that is lost. So the
 *  open editors send their text now, and this waits for those saves and for every save
 *  that was already under way. Resolves to false if something could not be saved (a memo
 *  text is then kept in this browser, as after any failed memo save). */
export async function saveOpenEdits(queryClient: QueryClient): Promise<boolean> {
  const results = await Promise.all(
    [...openEditors].map(async (editor) => {
      try {
        return (await editor.current()) !== false;
      } catch {
        return false;
      }
    }),
  );
  // Memo saves go one after another; this one comes after all of them.
  await queueMemoRequest(() => Promise.resolve());
  // Everything else (a new coding, a renamed code) is a mutation of the query client.
  const deadline = Date.now() + 15000;
  while (queryClient.isMutating() > 0 && Date.now() < deadline) {
    await new Promise((resolve) => setTimeout(resolve, 50));
  }
  return results.every(Boolean) && queryClient.isMutating() === 0;
}
