import '../styles/features/composer-completions.css';
import type { RefObject, TargetedKeyboardEvent } from 'preact';
import { useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import {
  activeInlineSlashAtCursor,
  activeMentionAtCursor,
  applyCompletion,
  completedCursor,
  composerCompletions,
  mentionCompletions,
  modelMentionCompletions,
  type Completion,
  type MentionSearchResponse,
} from '../domain/completions';
import { cycleThinking, detailsShortcutLabel } from '../domain/thinking';
import { useEmojiCompletion } from './useEmojiCompletion';

const MENTION_MODEL_REVALIDATIONS = 10;

const completionId = ({ kind, value }: Completion) => `${kind}:${value}`;

export interface ComposerCompletionAria {
  expanded: boolean;
  activeDescendant?: string;
}

export interface ComposerCompletionHandle {
  syncSelection(input: HTMLTextAreaElement): void;
  onInput(input: HTMLTextAreaElement): void;
  onBlur(): void;
  onKeyDown(event: TargetedKeyboardEvent<HTMLTextAreaElement>): boolean;
}

export interface ComposerCompletionsProps {
  handleRef: RefObject<ComposerCompletionHandle | null>;
  textarea: RefObject<HTMLTextAreaElement | null>;
  prompt: string;
  cursor: number;
  setCursor: (next: number) => void;
  composerOwner: string;
  sessionId: string;
  projectId: string;
  worktreeDir: string;
  runActive: boolean;
  commandAllowed: (command: string) => boolean;
  onAriaChange: (aria: ComposerCompletionAria) => void;
}

export function ComposerCompletions({
  handleRef,
  textarea,
  prompt,
  cursor,
  setCursor,
  composerOwner,
  sessionId,
  projectId,
  worktreeDir,
  runActive,
  commandAllowed,
  onAriaChange,
}: ComposerCompletionsProps) {
  const store = useStore();
  const [highlight, setHighlight] = useState<{ id: string; index: number; query: string } | null>(
    null,
  );
  const [dismissed, setDismissed] = useState('');
  const interceptedEnter = useRef(false);
  const emoji = useEmojiCompletion(prompt, composerOwner);

  const mention = activeMentionAtCursor(prompt, cursor);
  const inlineSlash = activeInlineSlashAtCursor(prompt, cursor);
  const completionKey = `${composerOwner}\u0000${prompt}\u0000${cursor}`;
  const completionsDismissed = dismissed === completionKey;
  const mentionActive = Boolean(mention) && !completionsDismissed;
  const noProject = store.projectsEnabled.value && !projectId;
  const mentionContext = `${composerOwner}\u0000${projectId}\u0000${worktreeDir}\u0000${sessionId}\u0000${noProject}`;
  const mentionRequest = useMemo(
    () =>
      mentionActive
        ? {
            context: mentionContext,
            sessionId,
            body: {
              text: prompt,
              cursor_utf16: cursor,
              limit: 10,
              project_id: projectId,
              no_project: noProject,
              worktree_dir: worktreeDir,
            },
          }
        : null,
    [mentionActive, mentionContext, sessionId, prompt, cursor, projectId, noProject, worktreeDir],
  );
  const [mentionResults, setMentionResults] = useState<{
    request: NonNullable<typeof mentionRequest>;
    payload: MentionSearchResponse | null;
    modelsPending: boolean;
  } | null>(null);

  // Sync the emoji caret on mount if the user already typed `:` before this chunk loaded.
  const syncedOnMount = useRef(false);
  useLayoutEffect(() => {
    if (syncedOnMount.current) return;
    syncedOnMount.current = true;
    const input = textarea.current;
    if (input) emoji.sync(input);
  });

  // Preserve the path menu during the next search for the same token. Model
  // rows, in contrast, are bound to the exact text and caret that were searched.
  useLayoutEffect(() => {
    if (!mentionRequest) {
      setMentionResults(null);
      return;
    }
    const controller = new AbortController();
    let payload: MentionSearchResponse | null = null;
    let timer: number;
    const { body, sessionId: reqSessionId } = mentionRequest;
    const current = () => !controller.signal.aborted && store.prompt.peek() === body.text;
    const search = async (attempt: number) => {
      if (!current()) return;
      let modelsPending = false;
      try {
        payload = await store.endpoints.mentionSearch(body, reqSessionId, controller.signal);
        modelsPending = Boolean(payload.models_pending) && attempt < MENTION_MODEL_REVALIDATIONS;
      } catch {
        // A failed refresh does not discard already available rows.
      }
      if (!current()) return;
      setMentionResults({
        request: mentionRequest,
        payload,
        modelsPending,
      });
      if (modelsPending)
        timer = window.setTimeout(
          () => void search(attempt + 1),
          Math.min(250 * 2 ** attempt, 2_000),
        );
    };
    timer = window.setTimeout(() => void search(0), 50);
    return () => {
      clearTimeout(timer);
      controller.abort();
    };
  }, [store, mentionRequest]);

  const local = composerCompletions(
    prompt.slice(0, cursor),
    store.runtime.agentNames.value,
    store.skills.value,
    runActive,
    store.shellStore.enabled.value,
    store.config.approvals !== false,
    store.thinking.display.value,
    store.thinking.serverPolicy.value.raw,
  ).filter((entry) => commandAllowed(entry.label.split(' ')[0]));
  const visibleMentions =
    mentionResults?.request.context === mentionContext ? mentionResults : null;
  const currentMentions = visibleMentions?.request === mentionRequest ? visibleMentions : null;
  // Until the server classifies a new query, don't show stale file rows
  // for an explicit model namespace or a qualified query for a known provider.
  const unquotedQuery = mention && prompt[mention.start + 1] !== '"' ? mention.query : '';
  const qualifiedProvider = unquotedQuery.match(/^([^:/#\\]+):/)?.[1].toLowerCase();
  const previousModel = visibleMentions?.payload?.model_token;
  const previousProvider = previousModel?.query.split(':', 1)[0].toLowerCase();
  const pendingModel =
    !currentMentions &&
    (/^(?:model|m):/i.test(unquotedQuery) ||
      (qualifiedProvider &&
        (store.providers.value.some(({ id }) => id.toLowerCase() === qualifiedProvider) ||
          (previousModel?.start_utf16 === mention?.start &&
            previousProvider &&
            qualifiedProvider === previousProvider))));
  const modelOnly =
    (currentMentions?.payload?.active && currentMentions.payload.model_only) || pendingModel;
  const modelRows = modelMentionCompletions(currentMentions?.payload ?? null);
  const modelsPending = Boolean(currentMentions?.modelsPending);
  const files = mentionCompletions(visibleMentions?.payload ?? null, mention);
  const combined = emoji.items.length
    ? emoji.items
    : modelOnly
      ? modelRows.length
        ? modelRows
        : [
            {
              value: '',
              label: !currentMentions || modelsPending ? 'Loading models…' : 'No matching models',
              description: '',
              kind: 'model' as const,
              unavailable: true,
            },
          ]
      : mention
        ? qualifiedProvider
          ? [...local, ...modelRows, ...files]
          : [...local, ...files, ...modelRows]
        : local;
  const completions = completionsDismissed
    ? []
    : [...new Map(combined.map((entry) => [completionId(entry), entry])).values()];
  // Async discovery may insert rows before the one the user chose to
  // highlight. Keep its identity; clamp only when that row disappears.
  const highlightedIndex = highlight
    ? completions.findIndex((entry) => completionId(entry) === highlight.id)
    : -1;
  // A new query may shrink the list; preserve its existing clamp behavior.
  // For the same query, leave the highlight empty if the chosen row disappears
  // rather than silently letting Enter/Tab pick a different row.
  const activeIndex = highlight
    ? highlightedIndex >= 0 || highlight.query === completionKey
      ? highlightedIndex
      : Math.min(highlight.index, completions.length - 1)
    : Math.max(
        0,
        completions.findIndex(
          (entry) => entry.thinking && entry.value === cycleThinking(store.thinking.display.value),
        ),
      );
  const selectedOption = useRef<HTMLButtonElement>(null);
  useLayoutEffect(() => {
    const option = selectedOption.current;
    const panel = option?.parentElement;
    if (!option || !panel) return;
    // Keep the highlight visible without scrolling the focused composer or page.
    if (option.offsetTop < panel.scrollTop) panel.scrollTop = option.offsetTop;
    else if (option.offsetTop + option.offsetHeight > panel.scrollTop + panel.clientHeight)
      panel.scrollTop = option.offsetTop + option.offsetHeight - panel.clientHeight;
  }, [activeIndex, completions.length, completionKey]);

  const expanded = completions.length > 0;
  const activeDescendant =
    activeIndex >= 0 && expanded ? `composer-completion-${activeIndex}` : undefined;
  useLayoutEffect(() => {
    onAriaChange({ expanded, activeDescendant });
  }, [expanded, activeDescendant, onAriaChange]);

  const syncSelection = (input: HTMLTextAreaElement) => {
    if (emoji.sync(input)) {
      setDismissed('');
      // Keep the highlight while refining the same mention; reset it for a new token.
      if (
        !mention ||
        activeMentionAtCursor(input.value, input.selectionStart)?.start !== mention.start
      )
        setHighlight(null);
    }
  };

  const choose = (completion: Completion) => {
    const input = textarea.current;
    const value = store.prompt.peek();
    if (
      !input ||
      (completion.kind === 'model' &&
        (completion.unavailable ||
          value !== prompt ||
          store.composerOwnerKey() !== composerOwner ||
          input.selectionStart !== cursor)) ||
      (completion.kind === 'emoji' &&
        (input.value !== value ||
          input.selectionStart !== emoji.caret ||
          input.selectionEnd !== emoji.caret))
    )
      return;
    const nextCursor = completedCursor(value, completion);
    // Update the field synchronously so a following keystroke lands after the insertion.
    input.value = applyCompletion(value, completion);
    store.prompt.value = input.value;
    input.focus();
    input.setSelectionRange(nextCursor, nextCursor);
    setCursor(nextCursor);
    syncSelection(input);
    setHighlight(null);
    setDismissed('');
  };

  handleRef.current = {
    syncSelection,
    onInput(input) {
      syncSelection(input);
      setDismissed('');
      setHighlight(null);
    },
    onBlur() {
      emoji.close();
      if (emoji.items.length) setHighlight(null);
    },
    onKeyDown(event) {
      const pendingEmoji = emoji.pending && !completionsDismissed;
      if (event.key === 'Enter') {
        // A held Enter must not send immediately after completing (or waiting for the catalog).
        if (event.repeat && interceptedEnter.current) {
          event.preventDefault();
          return true;
        }
        interceptedEnter.current = false;
        if (pendingEmoji && !event.shiftKey) {
          event.preventDefault();
          interceptedEnter.current = true;
          return true;
        }
      }
      if (completions.length && ['ArrowDown', 'ArrowUp'].includes(event.key)) {
        event.preventDefault();
        const step = event.key === 'ArrowDown' ? 1 : -1;
        const start = activeIndex < 0 && step < 0 ? 0 : activeIndex;
        const index = (start + step + completions.length) % completions.length;
        const entry = completions[index];
        if (!(entry.kind === 'model' && entry.unavailable))
          setHighlight({ id: completionId(entry), index, query: completionKey });
        return true;
      }
      const selected = completions[activeIndex];
      // While the menu is open, return inserts the highlighted entry,
      // even for a bare / or @. Only a fully typed slash name runs or
      // sends as typed; Escape closes the menu to send the text as is.
      // A typed /thinking command runs as typed unless the user moved the
      // highlight, in which case return picks the highlighted mode.
      const thinkingTyped =
        !highlight &&
        /^\/(thinking|reasoning)(?:\s+(off|status|collapsed|expanded|raw|auto))?$/i.test(
          store.prompt.value.trim(),
        );
      const exactSlash =
        thinkingTyped ||
        (selected?.kind === 'slash' &&
          (inlineSlash ? `/${inlineSlash.query}` : store.prompt.value.trim()).toLowerCase() ===
            selected.value.toLowerCase());
      const accept =
        !event.shiftKey && (event.key === 'Tab' || (event.key === 'Enter' && !exactSlash));
      const highlightDisappeared = highlight && activeIndex < 0 && completions.length;
      if (accept && (selected || highlightDisappeared)) {
        event.preventDefault();
        interceptedEnter.current = event.key === 'Enter' && selected?.kind === 'emoji';
        if (selected) choose(selected);
        return true;
      }
      if (event.key === 'Escape' && (completions.length || pendingEmoji)) {
        event.preventDefault();
        setDismissed(completionKey);
        setHighlight(null);
        return true;
      }
      return false;
    },
  };

  if (!completions.length) return null;
  return (
    <div
      class={`slash-command-menu${completions[0]?.thinking ? ' thinking-args' : ''}`}
      id="slashCommandMenu"
      role="listbox"
      aria-label="Composer completions"
    >
      {completions.map((entry, index) => (
        <button
          ref={activeIndex === index ? selectedOption : undefined}
          id={`composer-completion-${index}`}
          type="button"
          role="option"
          tabIndex={-1}
          aria-selected={activeIndex === index}
          aria-disabled={entry.unavailable || undefined}
          class={`slash-command-option${entry.badge ? ' with-badge' : ''}${activeIndex === index ? ' selected' : ''}`}
          key={completionId(entry)}
          onMouseDown={(event) => {
            event.preventDefault();
          }}
          onClick={() => choose(entry)}
        >
          <strong class="slash-command-name">
            {entry.segments?.length
              ? entry.segments.map((segment, part) => (
                  <span class={segment.matched ? 'mention-completion-match' : ''} key={part}>
                    {segment.text}
                  </span>
                ))
              : entry.label}
          </strong>
          <span class="slash-command-description">{entry.description}</span>
          {entry.current ? (
            <span class="slash-command-badge current">current</span>
          ) : entry.badge ? (
            <span class="slash-command-badge">{entry.badge}</span>
          ) : entry.unavailable && entry.kind !== 'model' ? (
            <span class="slash-command-badge">disabled in config</span>
          ) : null}
        </button>
      ))}
      {modelsPending && (!modelOnly || modelRows.length > 0) && (
        <div class="slash-command-footer" role="status">
          Loading more models…
        </div>
      )}
      {completions[0]?.thinking && (
        <div class="slash-command-footer">
          <span>
            <code>/thinking</code> alone cycles collapsed → expanded → off
          </span>
          <span>{detailsShortcutLabel()} expand all thoughts + tools</span>
          <span>Click a thought to toggle it</span>
          <span>
            Alias <code>/reasoning</code>
          </span>
        </div>
      )}
    </div>
  );
}
