import type { Code } from '../api';

/** How the code list is ordered: the researcher's own order (drag and drop), or by name. */
export type CodeSort = 'manual' | 'name';

// Names compare without regard to case or accents ("ärger" next to "Arger", not after "Z"),
// and numbers in names count as numbers ("Code 2" before "Code 10").
const nameCollator = new Intl.Collator(undefined, { sensitivity: 'base', numeric: true });

/** Compare two names (of codes, documents, variables and their values) for sorting. */
export const compareNames = (a: string, b: string): number => nameCollator.compare(a, b);

/** Compare two codes that share a parent, in the order they are displayed. */
export function compareSiblings(a: Code, b: Code, sort: CodeSort): number {
  return (
    (sort === 'manual' ? a.sort_order - b.sort_order : 0)
    || compareNames(a.name, b.name)
    || a.id - b.id
  );
}

/** The codes in the order of the code list: every code followed by the codes below it.
 *  A code whose parent is not in the list counts as a top-level code. */
export function orderCodes(codes: Code[], sort: CodeSort): Code[] {
  const ids = new Set(codes.map((c) => c.id));
  const children = new Map<number | null, Code[]>();
  for (const code of codes) {
    const parent = code.parent_id != null && ids.has(code.parent_id) ? code.parent_id : null;
    const siblings = children.get(parent);
    if (siblings) siblings.push(code);
    else children.set(parent, [code]);
  }
  const ordered: Code[] = [];
  const visited = new Set<number>();
  const visit = (parent: number | null) => {
    const siblings = [...(children.get(parent) ?? [])].sort((a, b) => compareSiblings(a, b, sort));
    for (const code of siblings) {
      if (visited.has(code.id)) continue;
      visited.add(code.id);
      ordered.push(code);
      visit(code.id);
    }
  };
  visit(null);
  // Codes in a parent loop (which the server refuses) would be unreachable; keep them anyway.
  for (const code of codes) if (!visited.has(code.id)) ordered.push(code);
  return ordered;
}

/** How many parents each code has (0 = top level), for indenting a flat list. */
export function codeDepths(codes: Code[]): Map<number, number> {
  const byId = new Map(codes.map((c) => [c.id, c]));
  const depths = new Map<number, number>();
  for (const code of codes) {
    let depth = 0;
    const seen = new Set([code.id]);
    let parent = code.parent_id != null ? byId.get(code.parent_id) : undefined;
    while (parent && !seen.has(parent.id)) {
      seen.add(parent.id);
      depth += 1;
      parent = parent.parent_id != null ? byId.get(parent.parent_id) : undefined;
    }
    depths.set(code.id, depth);
  }
  return depths;
}

// Lower case without accents, so that typing "arger" finds "Ärger", as the sorting does.
function fold(text: string): string {
  return text.normalize('NFD').replace(/\p{Diacritic}/gu, '').toLocaleLowerCase();
}

/** Narrow a code list to the codes whose name contains the typed text. Their parents stay
 *  in the list, so a match is shown where it sits in the hierarchy; `matches` tells the two
 *  apart. Without typed text every code is kept and every code is a match. */
export function filterCodes(codes: Code[], typed: string): { shown: Code[]; matches: Set<number> } {
  const needle = fold(typed.trim());
  if (!needle) return { shown: codes, matches: new Set(codes.map((c) => c.id)) };
  const byId = new Map(codes.map((c) => [c.id, c]));
  const matches = new Set<number>();
  const keep = new Set<number>();
  for (const code of codes) {
    if (!fold(code.name).includes(needle)) continue;
    matches.add(code.id);
    let current: Code | undefined = code;
    while (current && !keep.has(current.id)) {
      keep.add(current.id);
      current = current.parent_id != null ? byId.get(current.parent_id) : undefined;
    }
  }
  return { shown: codes.filter((c) => keep.has(c.id)), matches };
}

/** Whether a code with exactly this name (apart from case) exists. */
export function hasCodeNamed(codes: Code[], name: string): boolean {
  const wanted = name.trim().toLocaleLowerCase();
  return codes.some((c) => c.name.trim().toLocaleLowerCase() === wanted);
}

/** Indentation for a code's name in a plain dropdown, which cannot indent by itself. */
export function indentedName(code: Code, depths: Map<number, number>): string {
  return '   '.repeat(depths.get(code.id) ?? 0) + code.name;
}
