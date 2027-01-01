import { useEffect, useMemo, useState } from 'preact/hooks';
import type { DiffLine } from '../domain/types';

type Highlighter = typeof import('../domain/rich-highlight');
let loaded: Highlighter | null = null;
let loading: Promise<Highlighter> | null = null;

/** One readiness boundary and one prepared batch per visible file, not per line. */
export function useDiffHighlighting(
  lines: DiffLine[],
  language: string,
  limit: number,
  enabled: boolean,
) {
  // Languages this mount finished waiting for: one with its grammar settled, one
  // that already fell back to plain rows.
  const [settled, setSettled] = useState('');
  const [failed, setFailed] = useState('');
  const highlight =
    loaded && failed !== language && (settled === language || loaded.languageReady(language))
      ? loaded.highlightDiffLine
      : null;
  useEffect(() => {
    if (!enabled) {
      // Reopening the file tries again.
      setFailed('');
      return;
    }
    if (!language || highlight || failed === language) return;
    let live = true;
    // Publish plain, usable rows if the optional chunk stalls. The late result
    // is ignored for this mount to avoid a second visual upgrade after fallback.
    const deadline = setTimeout(() => {
      if (live) {
        live = false;
        setFailed(language);
      }
    }, 250);
    loading ||= import('../domain/rich-highlight').then((module) => (loaded = module));
    void loading.then(
      async (module) => {
        await module.loadLanguage(language);
        clearTimeout(deadline);
        if (live) setSettled(language);
      },
      () => {
        clearTimeout(deadline);
        loading = null;
        if (live) setFailed(language);
      },
    );
    return () => {
      live = false;
      clearTimeout(deadline);
    };
  }, [enabled, language, highlight, failed]);
  const html = useMemo(
    () =>
      enabled && language && highlight
        ? lines.slice(0, limit).map((line) => highlight(line.content, language))
        : [],
    [enabled, lines, language, limit, highlight],
  );
  return { html, pending: enabled && Boolean(language) && !highlight && failed !== language };
}
