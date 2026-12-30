import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { Power } from 'lucide-react';
import { system } from '../api';
import { saveOpenEdits } from './saveBeforeClosing';

export function CloseAqdaButton() {
  const queryClient = useQueryClient();
  const [closing, setClosing] = useState(false);
  const [closed, setClosed] = useState(false);
  // Shared projects whose latest changes did not reach their folder before closing.
  const [notSynced, setNotSynced] = useState<string[]>([]);
  // False if AQDA could not find out whether the shared projects reached their folders.
  const [syncChecked, setSyncChecked] = useState(true);

  const close = async () => {
    if (!confirm('Close AQDA? All local changes are already saved. Shared projects will be synced before shutdown.')) return;
    setClosing(true);
    try {
      // A memo or code definition still being typed is sent first, and its save awaited:
      // the page that follows says that everything is saved.
      const saved = await saveOpenEdits(queryClient);
      if (!saved && !confirm(
        'Something you were writing could not be saved just now. A memo text is kept in this browser and offered again '
        + 'under Memos the next time; other unsaved text (such as a code definition) would be lost.\n\nClose AQDA anyway?'
      )) {
        setClosing(false);
        return;
      }
      let result = await system.shutdown();
      if (result.transcribing) {
        if (!confirm(
          'A recording is still being transcribed. Closing AQDA stops that, and you would have to start it again.\n\n'
          + 'Close AQDA anyway?'
        )) {
          setClosing(false);
          return;
        }
        result = await system.shutdown(true);
      }
      if (!result.closing) throw new Error(result.message);
      setNotSynced(result.not_synced ?? []);
      setSyncChecked(result.sync_checked !== false);
      setClosed(true);
    } catch (error) {
      setClosing(false);
      alert(error instanceof Error ? error.message : 'AQDA could not close automatically. Press Ctrl+C once in the terminal.');
    }
  };

  return (
    <>
      <button
        onClick={close}
        disabled={closing}
        className="flex items-center gap-1.5 px-3 py-1.5 text-sm text-gray-600 hover:text-red-700 hover:bg-red-50 rounded-md disabled:opacity-50"
        title="Save shared projects and close AQDA safely"
      >
        <Power size={16} /> {closing ? 'Closing…' : 'Close AQDA'}
      </button>
      {closed && (
        <div className="fixed inset-0 z-[100] bg-gray-50 flex items-center justify-center p-6">
          <div className="max-w-md text-center bg-white border border-gray-200 rounded-xl shadow-sm p-8">
            <div className="w-12 h-12 mx-auto mb-4 rounded-full bg-green-100 text-green-700 flex items-center justify-center">
              <Power size={22} />
            </div>
            <h1 className="text-xl font-semibold text-gray-900 mb-2">AQDA is closed safely</h1>
            {!syncChecked ? (
              <p className="text-sm text-gray-600" data-sync-not-checked>
                Your changes are saved on this computer. AQDA could not check whether the latest changes to your shared
                projects reached their folders; it puts there what is missing the next time it runs. You can close this
                browser tab.
              </p>
            ) : notSynced.length === 0 ? (
              <p className="text-sm text-gray-600">
                Your local changes were saved and shared projects were given a final sync. You can close this browser tab.
              </p>
            ) : (
              <p className="text-sm text-gray-600">
                Your changes are saved on this computer. The latest changes to {notSynced.map((name) => `“${name}”`).join(', ')} could
                not be put in the shared folder now; AQDA does that the next time it runs. You can close this browser tab.
              </p>
            )}
          </div>
        </div>
      )}
    </>
  );
}
