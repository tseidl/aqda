import { useState, useMemo } from 'react';
import { useQuery } from '@tanstack/react-query';
import { AlertTriangle, Trash2 } from 'lucide-react';
import { codings as codingsApi, type Code, type Coding } from '../api';
import { CodingAnswers } from './CodingFieldsForm';
import { useCodingFields } from './codingFields';
import { CoderLabel } from './CoderLabel';
import { PanelActions } from './Panel';
import { NO_CODER_NAME, useModelRuns } from './coderLayers';
import { codeDepths, compareNames, indentedName } from './codeOrder';
import { useRemoveCoding } from './removeCoding';

interface Props {
  projectId: number;
  codes: Code[];
  /** The code whose segments are shown; null for all. Kept by the workspace, so that the
   *  Codes panel can set it and it is still there after a look at another panel. */
  chosenCodeId: number | null;
  onChooseCode: (codeId: number | null) => void;
  onNavigate: (docId: number, startPos?: number, endPos?: number) => void;
}

export function SegmentsBrowser({ projectId, codes, chosenCodeId, onChooseCode, onNavigate }: Props) {
  const removeCoding = useRemoveCoding(projectId);
  // A code that was deleted or merged away is no longer in the list; the filter then shows
  // all codes, as the dropdown does.
  const filterCodeId = chosenCodeId !== null && codes.some((c) => c.id === chosenCodeId)
    ? chosenCodeId
    : null;
  // The dropdown lists the codes as in the Codes tab, child codes indented.
  const codeDepth = useMemo(() => codeDepths(codes), [codes]);
  const [filterCoder, setFilterCoder] = useState<string>('');
  // The project's coding fields, for showing and editing each segment's answers.
  const codingFields = useCodingFields(projectId);

  const { data: allCodings = [] } = useQuery({
    queryKey: ['codings', 'project', projectId, filterCodeId],
    queryFn: () =>
      codingsApi.list(
        filterCodeId
          ? { code_id: filterCodeId, project_id: projectId }
          : { project_id: projectId }
      ),
  });

  const { runs: runList, loaded: runsLoaded } = useModelRuns(projectId);

  // Who coded the (code-filtered) codings, for the coder dropdown: hand coders by name
  // ("hand:<name>") and model runs by their run ("run:<id>"), never by the label text.
  const coderOptions = useMemo(() => {
    const hand = new Set<string>();
    const runLabels = new Map<number, string>();
    for (const c of allCodings) {
      if (c.run_id == null) hand.add(c.coder ?? '');
      else runLabels.set(c.run_id, c.run_label ?? c.coder ?? 'Model run');
    }
    const named = [...hand].filter(Boolean).sort(compareNames);
    const handOptions = named.map((name) => ({ value: `hand:${name}`, label: name }));
    // Codings without a coder name are a choice only next to other coders.
    if (hand.has('') && (named.length > 0 || runLabels.size > 0)) {
      handOptions.push({ value: 'hand:', label: NO_CODER_NAME });
    }
    const runOptions = [...runLabels.entries()]
      .sort((a, b) => b[0] - a[0])
      .map(([id, label]) => ({ value: `run:${id}`, label }));
    return { hand: handOptions, runs: runOptions };
  }, [allCodings]);

  // A chosen run that no longer exists (removed, or no longer in the project) is dropped,
  // so the dropdown shows "All coders" and the choice does not come back by itself.
  if (filterCoder.startsWith('run:') && runsLoaded &&
      !runList.some((run) => !run.removed && `run:${run.id}` === filterCoder)) {
    setFilterCoder('');
  }

  // Ignore a stale coder selection that no longer appears under the current code
  // filter, so switching codes never leaves the list silently empty.
  const effectiveCoder = filterCoder &&
    [...coderOptions.hand, ...coderOptions.runs].some((o) => o.value === filterCoder) ? filterCoder : '';

  // Coder filtering is done client-side over the already-loaded codings.
  const shownCodings = useMemo(() => {
    if (!effectiveCoder) return allCodings;
    if (effectiveCoder.startsWith('run:')) {
      return allCodings.filter((c: Coding) => `run:${c.run_id}` === effectiveCoder);
    }
    const name = effectiveCoder.slice(5);
    return allCodings.filter((c: Coding) => c.run_id == null && (c.coder ?? '') === name);
  }, [allCodings, effectiveCoder]);

  return (
    <div className="p-2">
      <PanelActions>
        <span className="text-xs text-gray-400 px-1 whitespace-nowrap">
          {shownCodings.length.toLocaleString()} segment{shownCodings.length !== 1 ? 's' : ''}
        </span>
      </PanelActions>

      {/* Filter by code */}
      <select
        value={filterCodeId ?? ''}
        onChange={(e) => onChooseCode(e.target.value ? Number(e.target.value) : null)}
        className="w-full px-2 py-1.5 text-sm border border-gray-200 rounded-md mb-2 focus:outline-none focus:ring-1 focus:ring-indigo-500"
      >
        <option value="">All codes</option>
        {codes.map((c) => (
          <option key={c.id} value={c.id}>
            {indentedName(c, codeDepth)} ({c.coding_count ?? 0})
          </option>
        ))}
      </select>

      {/* Filter by coder or model run — shown only when codings carry attribution */}
      {coderOptions.hand.length + coderOptions.runs.length > 0 && (
        <select
          value={effectiveCoder}
          onChange={(e) => setFilterCoder(e.target.value)}
          className="w-full px-2 py-1.5 text-sm border border-gray-200 rounded-md mb-2 focus:outline-none focus:ring-1 focus:ring-indigo-500"
        >
          <option value="">All coders</option>
          {coderOptions.runs.length === 0 ? (
            coderOptions.hand.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)
          ) : (<>
            {coderOptions.hand.length > 0 && (
              <optgroup label="Coded by hand">
                {coderOptions.hand.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </optgroup>
            )}
            <optgroup label="Model runs">
              {coderOptions.runs.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </optgroup>
          </>)}
        </select>
      )}

      {shownCodings.length === 0 ? (
        <p className="text-sm text-gray-400 text-center py-8">
          {filterCodeId || effectiveCoder ? 'No matching segments' : 'No coded segments yet'}
        </p>
      ) : (
        <div className="space-y-1">
          {shownCodings.map((coding: Coding) => (
            <div
              key={coding.id}
              className="p-2 rounded-md hover:bg-gray-50 border border-gray-100 group"
            >
              {/* The code, in full; left out while the list shows a single code */}
              {filterCodeId === null && (
                <div className="flex items-start gap-1.5 mb-1">
                  <span
                    className="w-2.5 h-2.5 mt-[3px] rounded-sm shrink-0"
                    style={{ backgroundColor: coding.code_color }}
                  />
                  <span className="text-xs font-medium text-gray-700 min-w-0 break-words">
                    {coding.code_name}
                  </span>
                </div>
              )}
              <button
                onClick={() => onNavigate(coding.document_id, coding.start_pos, coding.end_pos)}
                className="block w-full text-left"
              >
                <p className="text-xs text-gray-600 leading-relaxed cursor-pointer hover:text-gray-800">
                  &ldquo;{coding.selected_text.length > 120
                    ? coding.selected_text.slice(0, 120) + '...'
                    : coding.selected_text}&rdquo;
                </p>
              </button>
              <div className="flex items-center gap-2 mt-1">
                <span className="text-[11px] text-gray-400 truncate flex-1" title={coding.document_name}>
                  {coding.document_name}
                </span>
                <CoderLabel coding={coding} />
                {coding.repair_status?.startsWith('review_') && (
                  <span
                    className="text-amber-600 shrink-0"
                    title="AQDA repaired this older segment to the nearest matching text. Please verify it."
                  >
                    <AlertTriangle size={12} />
                  </span>
                )}
                <button
                  onClick={() => removeCoding(coding)}
                  className="p-0.5 text-gray-300 hover:text-red-500 shrink-0"
                  title="Remove coding"
                >
                  <Trash2 size={12} />
                </button>
              </div>
              {/* Field answers (none in a project without coding fields) */}
              <CodingAnswers coding={coding} fields={codingFields} projectId={projectId} />
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
