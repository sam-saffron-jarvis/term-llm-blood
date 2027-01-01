import { useBlurAfterPointer } from '../hooks/use-blur-after-pointer';
import { useThinkingShortcut } from '../hooks/use-thinking-shortcut';
import { computed, signal, useSignal, type ReadonlySignal } from '@preact/signals';
import type { ComponentType, RefObject } from 'preact';
import { rushActive } from '../domain/steering';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'preact/hooks';
import { useStore } from '../app/context';
import { SWARM_NEW_TURN_REQUIRED, SWARM_HELP } from '../domain/swarm';
import { composerOpen } from './composer-open';
import { overlayManager } from '../platform/overlay-manager';
import { DeferredVoiceOperation } from '../platform/deferred-voice';
import type { VoiceSnapshot } from '../platform/voice';
import type { PendingIntent } from '../platform/storage';
import { ComposerAddMenu } from './ComposerAddMenu';
import type {
  ComposerCompletionAria,
  ComposerCompletionHandle,
  ComposerCompletionsProps,
} from './ComposerCompletions';
import { ContextMeter } from './ContextMeter';
import { Icon } from './Icon';
import type { LiveStatusProps } from './LiveStatus';
import { RuntimePicker } from './RuntimePicker';
import { requestTranscriptScrollToTail } from './transcript-scroll';
import { lazyComponent } from './lazyComponent';

const LazyComposerCompletions = lazyComponent<ComposerCompletionsProps>(() =>
  import('./ComposerCompletions')
    .then((module) => module.ComposerCompletions)
    .catch(() => () => null),
);

/** Preloads slash, mention, and emoji completion code on demand or in tests. */
export const preloadComposerCompletions = () => LazyComposerCompletions.preload();

function resizePrompt(element: HTMLTextAreaElement | null): void {
  if (!element) return;
  element.style.height = 'auto';
  if (element.value) element.style.height = `${Math.min(element.scrollHeight, 200)}px`;
}

// On touch-only devices the on-screen keyboard's return key should add a new
// line, as in other chat apps; the send button sends. Same check as ChipPicker.
function touchOnlyInput(): boolean {
  return Boolean(globalThis.matchMedia?.('(hover: none) and (pointer: coarse)').matches);
}

// A one-line slash command can't need a new line, so return still runs it on touch.
function singleLineCommand(value: string): boolean {
  return /^\/\S/.test(value.trim()) && !value.trim().includes('\n');
}

export function insertTranscriptAtCaret(value: string, transcript: string, caret: number) {
  const clean = transcript.trim();
  if (!clean) return { value, caret: Math.max(0, Math.min(value.length, caret)) };
  const position = Math.max(0, Math.min(value.length, caret));
  const before = value.slice(0, position);
  const after = value.slice(position);
  const leading = before && !/\s$/.test(before) && !/^\s/.test(clean) ? ' ' : '';
  const trailing = after && !/\s$/.test(clean) && !/^\s/.test(after) ? ' ' : '';
  const insertion = `${leading}${clean}${trailing}`;
  return {
    value: `${before}${insertion}${after}`,
    caret: before.length + leading.length + clean.length,
  };
}

function voiceTime(milliseconds = 0): string {
  const seconds = Math.max(0, Math.floor(milliseconds / 1000));
  return `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`;
}

type VoiceControls = Pick<
  VoiceSnapshot,
  'phase' | 'generation' | 'owner' | 'transcript' | 'capability'
>;

const VOICE_BUSY_PHASES: ReadonlyArray<VoiceSnapshot['phase']> = [
  'requesting-permission',
  'recording',
  'preparing',
  'transcribing',
];

// `label` is the phase announcement without ticking numbers; `copy` is the
// visible text, which adds the timer or upload percentage.
function voiceStatusText(state: VoiceSnapshot): { label: string; copy: string } {
  let label = '';
  let copy: string | undefined;
  switch (state.phase) {
    case 'requesting-permission':
      label = 'Requesting microphone access…';
      break;
    case 'recording':
      label = 'Recording';
      copy = `${label} ${voiceTime(state.durationMs)}`;
      break;
    case 'preparing':
      label = 'Preparing recording…';
      break;
    case 'transcribing':
      if (state.stage === 'uploading') {
        label = 'Uploading';
        const percent = state.total
          ? ` ${Math.min(100, Math.round(((state.loaded || 0) / state.total) * 100))}%`
          : '…';
        copy = `${label}${percent}`;
      } else if (state.stage === 'stalled') {
        label = 'Upload stalled';
      } else {
        label = 'Transcribing…';
        copy = `${label} ${voiceTime(state.elapsedMs)}`;
      }
      break;
    case 'complete':
      label = 'Transcription inserted.';
      break;
    case 'cancelled':
      label = 'Voice recording cancelled.';
      break;
    case 'failed':
      label = state.error || 'Voice transcription failed.';
      break;
  }
  return { label, copy: copy ?? label };
}

function VoiceStatusIndicator({ state }: { state: VoiceSnapshot }) {
  const stalled = state.phase === 'transcribing' && state.stage === 'stalled';
  const mark =
    state.phase === 'failed' || stalled
      ? 'alert-circle'
      : state.phase === 'complete'
        ? 'check'
        : state.phase === 'cancelled'
          ? 'close'
          : '';
  return (
    <span class="voice-status-indicator" aria-hidden="true">
      <span
        class={
          mark
            ? 'voice-status-mark'
            : state.phase === 'recording'
              ? 'voice-status-dot'
              : 'voice-status-spinner'
        }
      >
        {mark && <Icon class="glyph-icon" name={mark} />}
      </span>
    </span>
  );
}

function VoiceStatus({
  snapshot,
  voice,
}: {
  snapshot: ReadonlySignal<VoiceSnapshot>;
  voice: DeferredVoiceOperation;
}) {
  const state = snapshot.value;
  const busy = VOICE_BUSY_PHASES.includes(state.phase);
  const failed = state.phase === 'failed';
  const { label, copy } = voiceStatusText(state);

  // The announcer stays mounted (even while idle) and only changes on phase or
  // stage changes, so screen readers hear neither timer ticks nor upload
  // percentages, and the final message survives the strip's dismissal.
  // Failures are announced through a separate alert that mounts with them.
  const [announcement, setAnnouncement] = useState('');
  useEffect(() => {
    if (label && !failed) setAnnouncement(label);
  }, [label, failed]);

  return (
    <>
      <span class="visually-hidden" role="status" aria-live="polite" aria-atomic="true">
        {announcement}
      </span>
      {failed && (
        <span class="visually-hidden" role="alert">
          {label}
        </span>
      )}
      {state.phase !== 'idle' && (
        <div
          id="voiceStatus"
          class={`voice-status voice-status-${state.phase}`}
          role="group"
          aria-label="Voice dictation"
        >
          <div class="voice-status-summary">
            <VoiceStatusIndicator state={state} />
            <span class="voice-status-copy">{copy}</span>
          </div>
          {(busy || failed) && (
            <div class="voice-status-actions">
              {state.phase === 'recording' && (
                <button
                  type="button"
                  class="btn primary voice-status-action"
                  onClick={() => voice.stop()}
                >
                  Stop
                </button>
              )}
              {failed && state.retryable && (
                <button
                  type="button"
                  class="btn primary voice-status-action"
                  onClick={() => voice.retry()}
                >
                  Retry
                </button>
              )}
              {busy && (
                <button
                  type="button"
                  class="btn voice-status-cancel"
                  onClick={() => voice.cancel()}
                >
                  Cancel
                </button>
              )}
              {failed && (
                <button
                  type="button"
                  class="btn voice-status-cancel"
                  onClick={() => voice.discard()}
                >
                  Discard
                </button>
              )}
            </div>
          )}
        </div>
      )}
    </>
  );
}

let loadedLiveStatus: ComponentType<LiveStatusProps> | null = null;

function LiveStatus({ live, attachPhoto }: LiveStatusProps) {
  const phase = live.phase.value;
  const visible = phase !== 'idle' && phase !== 'ended';
  const [Panel, setPanel] = useState(() => loadedLiveStatus);
  useEffect(() => {
    if (!visible || Panel) return;
    let active = true;
    void import('./LiveStatus')
      .then(({ LiveStatus: component }) => {
        loadedLiveStatus = component;
        if (active) setPanel(() => component);
      })
      .catch(() => {
        // Keep Stop available even if the optional transcript panel cannot load.
      });
    return () => {
      active = false;
    };
  }, [visible, Panel]);
  if (!visible) return null;
  return Panel ? (
    <Panel live={live} attachPhoto={attachPhoto} />
  ) : (
    <div class="live-status">
      <span role="status">Live voice</span>
      <button type="button" class="btn" onClick={() => void live.stop()}>
        Stop
      </button>
    </div>
  );
}

let loadedQueuePreview: ComponentType<{ selectedSteering: string | null }> | null = null;
let queuePreviewImport: Promise<ComponentType<{ selectedSteering: string | null }>> | null = null;

// No attachment strip code or styles on a text-only cold start. Leave files removable
// even if this optional UI chunk cannot be downloaded (for example after a deploy).
export const DraftAttachments = lazyComponent<{ prompt: RefObject<HTMLTextAreaElement | null> }>(
  () =>
    import('./DraftAttachments')
      .then((module) => module.DraftAttachments)
      .catch(() => {
        return function UnavailableAttachments() {
          const store = useStore();
          return (
            <div role="status">
              Could not load attachment previews. Reload or remove files.
              {store.attachments.value.map((file) => (
                <button key={file.id} type="button" onClick={() => store.removeAttachment(file.id)}>
                  Remove {file.name}
                </button>
              ))}
            </div>
          );
        };
      }),
);

// Recovery UI is only needed after an ambiguous send, not to open a chat. The
// server that lost the send usually cannot serve this chunk either, so the
// message stays discardable without it.
export const UnconfirmedSendNotice = lazyComponent<{
  ownerId: string;
  intents?: PendingIntent[];
}>(() =>
  import('./UnconfirmedSends')
    .then((module) => module.UnconfirmedSendNotice)
    .catch(() => {
      return function UnavailableSendStatus({ ownerId, intents }) {
        const store = useStore();
        return (
          <div class="unconfirmed-send">
            <span role="status">
              Delivery unconfirmed. It may still be running.
              {intents?.map((intent) => ` ${intent.content}`)}
            </span>
            <button type="button" class="btn" onClick={() => store.discardUnconfirmedSend(ownerId)}>
              Discard message
            </button>
          </div>
        );
      };
    }),
);

/**
 * New-chat runtime IDs have no server/sidebar owner after a reload, so their
 * unconfirmed sends stay listed above whichever conversation is open.
 */
function LocalUnconfirmedSends({ standalone = false }: { standalone?: boolean }) {
  const store = useStore();
  const active = store.activeSessionId.value;
  const owners = Object.entries(store.pendingIntents.value).flatMap(([ownerId, intents]) => {
    if (!ownerId.startsWith('draft_') || ownerId === active) return [];
    const unconfirmed = intents.filter((intent) => intent.state === 'unconfirmed');
    return unconfirmed.length ? [{ ownerId, intents: unconfirmed }] : [];
  });
  if (!owners.length) return null;
  const section = (
    <section class="unconfirmed-sends" aria-label="Unconfirmed new conversations">
      {owners.map(({ ownerId, intents }) => (
        <UnconfirmedSendNotice key={ownerId} ownerId={ownerId} intents={intents} />
      ))}
    </section>
  );
  // A delegated child view has no composer, but the warning keeps its place.
  return standalone ? (
    <div class="composer">
      <div class="composer-inner">{section}</div>
    </div>
  ) : (
    section
  );
}

export function Composer() {
  const store = useStore();
  useThinkingShortcut(store.thinking);
  return composerOpen(store) ? <ConversationComposer /> : <LocalUnconfirmedSends standalone />;
}

function ConversationComposer() {
  const store = useStore();
  const runActive = store.runActive.value;
  const canStop = store.canStop.value;
  const canSteer = store.canSteer.value;
  const camera = useRef<HTMLInputElement>(null);
  const textarea = useRef<HTMLTextAreaElement>(null);
  const actions = useRef<HTMLDivElement>(null);
  useBlurAfterPointer(actions, '.context-meter, .composer-runtime');
  const pendingLiveOwners = useSignal(new Set<string>());
  const [selectedSteering, setSelectedSteering] = useState<string | null>(null);
  const voice = useMemo(
    () =>
      new DeferredVoiceOperation(
        (form, controls) => store.endpoints.transcribe(form, controls),
        (owner) => owner === store.composerOwnerKey(),
      ),
    [store],
  );
  const voiceSnapshot = useMemo(() => signal(voice.snapshot), [voice]);
  const [voiceState, setVoiceState] = useState<VoiceControls>(voice.snapshot);
  const appliedVoiceGeneration = useRef(0);
  const [cursor, setCursor] = useState(store.prompt.value.length);
  const completionHandle = useRef<ComposerCompletionHandle | null>(null);
  const completionsRequested = useRef(false);
  const [completionAria, setCompletionAria] = useState<ComposerCompletionAria>({ expanded: false });
  const updateCompletionAria = useCallback((next: ComposerCompletionAria) => {
    setCompletionAria((previous) =>
      previous.expanded === next.expanded && previous.activeDescendant === next.activeDescendant
        ? previous
        : next,
    );
  }, []);
  useLayoutEffect(() => {
    const unsubscribe = voice.subscribe((snapshot) => {
      voiceSnapshot.value = snapshot;
      setVoiceState((previous) =>
        previous.phase === snapshot.phase &&
        previous.generation === snapshot.generation &&
        previous.owner === snapshot.owner &&
        previous.transcript === snapshot.transcript &&
        previous.capability === snapshot.capability
          ? previous
          : {
              phase: snapshot.phase,
              generation: snapshot.generation,
              owner: snapshot.owner,
              transcript: snapshot.transcript,
              capability: snapshot.capability,
            },
      );
    });
    return () => {
      unsubscribe();
      voice.dispose();
    };
  }, [voice, voiceSnapshot]);
  useEffect(
    () => () => {
      void store.liveStore.stop();
    },
    [store],
  );
  // Resize once before paint for both keyboard input and programmatic drafts.
  useLayoutEffect(() => resizePrompt(textarea.current), [store.prompt.value]);
  useEffect(() => {
    const focusOnType = (event: KeyboardEvent) => {
      const input = textarea.current;
      if (
        event.defaultPrevented ||
        event.ctrlKey ||
        event.metaKey ||
        event.altKey ||
        event.isComposing ||
        [...event.key].length !== 1 ||
        event.key === ' ' ||
        (store.diff.peek().open && (event.key === '[' || event.key === ']')) ||
        overlayManager.size > 0 ||
        !input ||
        input.disabled ||
        input.readOnly ||
        input.closest('[inert], [hidden], [aria-hidden="true"]')
      )
        return;
      const target = event.composedPath()[0];
      // Buttons and links keep focus after a click but ignore printable keys,
      // so typing from them goes to the composer. Modal popovers make the
      // composer inert, so the focus check below leaves their keys alone.
      if (
        target instanceof Element &&
        target.closest(
          'input, textarea, select, [contenteditable], ' +
            '[role="textbox"], [role="combobox"], [role="menu"], [role="listbox"], ' +
            '[role="slider"], [role="spinbutton"], .shell-overlay',
        )
      )
        return;
      input.focus();
      if (document.activeElement !== input) return;
      // Moving focus does not reliably deliver the triggering character to the
      // textarea. Insert it once, then use the normal input handler.
      event.preventDefault();
      input.setSelectionRange(input.value.length, input.value.length);
      input.setRangeText(event.key, input.value.length, input.value.length, 'end');
      input.dispatchEvent(
        new InputEvent('input', { bubbles: true, inputType: 'insertText', data: event.key }),
      );
    };
    window.addEventListener('keydown', focusOnType);
    return () => window.removeEventListener('keydown', focusOnType);
  }, [store]);

  const session = store.draftActive.value ? null : store.activeSession.value;
  const messagePlaceholder = 'Type a message…';
  const projectId =
    session?.projectId || (store.draftActive.value ? store.activeProjectId.value : '') || '';
  const worktreeDir = store.currentWorktreeDir.value;
  const draftActive = store.draftActive.value;
  // A new chat's skills follow its workspace selection until the first send.
  useEffect(() => {
    if (draftActive) void store.loadSkills().catch(() => undefined);
  }, [store, draftActive, projectId, worktreeDir]);
  const composerOwner = store.composerOwnerKey();
  const liveTextPending = pendingLiveOwners.value.has(composerOwner);
  const syncSelection = (input: HTMLTextAreaElement) => {
    setCursor(input.selectionStart);
    completionHandle.current?.syncSelection(input);
  };
  useEffect(() => {
    if (
      voice.snapshot.owner &&
      voice.snapshot.owner !== composerOwner &&
      !['idle', 'cancelled'].includes(voice.snapshot.phase)
    )
      voice.cancel();
  }, [voice, composerOwner]);
  useEffect(() => {
    if (voiceState.phase === 'complete' && voiceState.transcript) {
      if (
        voiceState.owner !== store.composerOwnerKey() ||
        appliedVoiceGeneration.current === voiceState.generation
      )
        return;
      appliedVoiceGeneration.current = voiceState.generation;
      const inserted = insertTranscriptAtCaret(store.prompt.peek(), voiceState.transcript, cursor);
      store.prompt.value = inserted.value;
      store.composer.recordDictationHandover(
        voiceState.owner,
        voiceState.transcript,
        inserted.value,
        voice.consumeHandoverAudio(voiceState.generation),
      );
      setCursor(inserted.caret);
      requestAnimationFrame(() => {
        textarea.current?.focus();
        textarea.current?.setSelectionRange(inserted.caret, inserted.caret);
      });
    }
  }, [voiceState, voice, store, cursor]);
  // Kept apart from the insertion effect: inserting moves the caret, which
  // re-runs that effect and would clear this timer before it fires.
  useEffect(() => {
    if (voiceState.phase !== 'complete' && voiceState.phase !== 'cancelled') return;
    const timer = window.setTimeout(
      () => voice.settle(),
      voiceState.phase === 'complete' ? 1_200 : 800,
    );
    return () => clearTimeout(timer);
  }, [voice, voiceState.phase, voiceState.generation]);
  const prompt = store.prompt.value;
  const sessionId = session?.id || '';
  completionsRequested.current ||= /[/@:]/.test(prompt);
  const linkedDevicesMode = store.linkedDevicesMode.value;
  const canAttach = store.composer.attachmentsAllowed.value;
  const canMCP = !linkedDevicesMode || store.linkedComposerActions.value.mcp;
  const canGoal = !linkedDevicesMode || store.linkedComposerActions.value.goals;
  const canUseWorktrees = store.worktreesAvailable();
  const commandAllowed = (command: string) =>
    (command !== '/mcp' || canMCP) &&
    (command !== '/goal' || canGoal) &&
    (command !== '/cache' || !linkedDevicesMode) &&
    (command !== '/worktree' || !linkedDevicesMode || canUseWorktrees);
  const project = store.projects.value.find((entry) => entry.id === store.activeProjectId.value);
  const bindingBlocked = store.draftActive.value && Boolean(project && project.available === false);
  // False is the server saying no approval-governed action exists; unknown
  // (undefined) keeps the existing warnings.
  const approvalRelevant =
    (session ? session.approvalActions : store.draftApprovalActions.value) !== false;
  const approvalChanged = Boolean(
    approvalRelevant &&
    session?.approvalDefaultMode &&
    ((session.approvalEffectiveMode &&
      session.approvalEffectiveMode !== session.approvalDefaultMode) ||
      session.guardianAutoSuspended ||
      (session.approvalRequestedMode === 'auto' && session.guardianAvailable === false)),
  );

  const pathNotesPending = store.branchStore.pending(store.activeSessionId.value);
  const swarm = /^\s*\/swarm(?:\s|$)/i.test(prompt);
  const sendOrCommand = () => {
    const value = store.prompt.peek().trim();
    // Only slash commands need parsing; leave the original task untouched.
    const [token, args = ''] = value.startsWith('/') ? value.split(/\s+(.*)/s, 2) : [''];
    const name = token.toLowerCase();
    const command = args ? '' : name;
    if (name === '/swarm') {
      if (!args) {
        store.prompt.value = '';
        store.toast(SWARM_HELP);
      } else if (voiceBusy || transitioning || liveTextPending) {
        store.toast(SWARM_NEW_TURN_REQUIRED, 'error');
      } else {
        requestTranscriptScrollToTail();
        void store.send({ fromComposer: true, swarm: true });
      }
      return;
    }
    if (store.warnIfPathNotesPending()) return;
    if (voiceBusy || (store.workspaceShown.peek() && !store.startupDone.peek())) return;
    if (name === '/thinking' || name === '/reasoning') {
      const result = store.thinking.command(args);
      // As in the TUI, a rejected command stays in the composer to be corrected.
      if (result.kind === 'success') store.prompt.value = '';
      store.toast(result.message, result.kind);
      return;
    }
    // Compaction can accept queued guidance, not commands that mutate the session.
    if (store.runEngine.compacting.peek() && (!store.canSteer.peek() || value.startsWith('/')))
      return;
    if (!commandAllowed(command)) {
      store.toast(`${command} is unavailable on this linked device.`, 'error');
      return;
    }
    if (command === '/agents' || command === '/stats' || command === '/inspect') {
      store.prompt.value = '';
      store.modal.value = command.slice(1) as 'agents' | 'inspect' | 'stats';
      return;
    }
    if (name === '/commit') {
      void store.commitStore.open(args).then((started) => {
        if (started && store.prompt.peek().trim() === value) store.prompt.value = '';
      });
      return;
    }
    if (name === '/side') {
      if (store.openSideQuestion(args)) store.prompt.value = '';
      return;
    }
    if (name === '/fork' || name === '/thread') {
      void store.branchCommand(name.slice(1) as 'fork' | 'thread', args);
      return;
    }
    if (command === '/new') return store.newChat();
    if (name === '/archive' || name === '/pin' || name === '/rename') {
      if (args) {
        store.toast(`${name} does not accept arguments.`, 'error');
        return;
      }
      store.prompt.value = '';
      const gerund =
        command === '/archive' ? 'archiving' : command === '/pin' ? 'pinning' : 'renaming';
      const participle =
        command === '/archive' ? 'archived' : command === '/pin' ? 'pinned' : 'renamed';
      if (!session || store.draftActive.value) {
        store.toast(`Start the conversation before ${gerund}.`, 'error');
      } else if (session.delegated || session.parentSessionId) {
        store.toast(`Subagent conversations can't be ${participle}.`, 'error');
      } else if (command === '/archive') {
        void store.archiveSession(session).catch((error) => store.toast(error, 'error'));
      } else if (command === '/pin') {
        void store.pinSession(session).catch((error) => store.toast(error, 'error'));
      } else {
        store.openRename(session);
      }
      return;
    }
    if (command === '/shell') {
      store.openShell();
      return;
    }
    if (name === '/cache') {
      const mode = args.toLowerCase();
      if (!commandAllowed('/cache')) {
        store.toast('/cache is unavailable on this linked device.', 'error');
      } else if (mode && !/^(?:auto|5m|1h|stats)$/.test(mode)) {
        store.toast('Usage: /cache [auto|5m|1h|stats]', 'error');
      } else if (!session || store.draftActive.value) {
        store.toast('Start the conversation before using /cache.', 'error');
      } else if (mode === 'stats') {
        store.prompt.value = '';
        store.modal.value = 'inspect-cache';
      } else {
        store.prompt.value = '';
        void store.endpoints.promptCache(session.id, mode).then(
          (status) => store.toast(status.message, 'success'),
          (error) => store.toast(error, 'error'),
        );
      }
      return;
    }
    if (command === '/approvals') {
      if (store.config.approvals === false) {
        store.prompt.value = '';
        store.toast('Approval controls are disabled for a Yolo server.', 'error');
      } else if (!session || store.draftActive.value) {
        store.toast('Start the conversation before changing approval mode.', 'error');
      } else {
        store.modal.value = 'approvals';
      }
      return;
    }
    if (name === '/persistent') {
      if (runActive || liveActive || canSteer || !args) {
        store.toast('Use /persistent <prompt> on a new Astra 6.3 turn.', 'error');
        return;
      }
      requestTranscriptScrollToTail();
      void store.send({ persistent: true, inputText: args });
      return;
    }
    if (command === '/goal') {
      store.modal.value = 'goal';
      return;
    }
    if (command === '/mcp') {
      store.modal.value = 'mcp';
      void store.loadMCP();
      return;
    }
    if (command === '/skills') {
      store.modal.value = 'skills';
      void store.loadSkills();
      return;
    }
    if (command === '/paths' || command === '/tree') {
      store.prompt.value = '';
      void store.loadBranchTree();
      return;
    }
    if (command === '/worktree') {
      store.modal.value = 'worktrees';
      void store.loadWorktrees();
      return;
    }
    if (command === '/model' || command === '/effort') {
      store.prompt.value = '';
      store.runtime.pickerOpen.value = true;
      return;
    }
    if (command === '/undo' || command === '/redo') {
      store.prompt.value = '';
      void store.mutateTranscript(command.slice(1) as 'undo' | 'redo');
      return;
    }
    if (command === '/compact') {
      store.prompt.value = '';
      void store.selectionStore.compactSession();
      return;
    }
    const skill =
      /^\/[a-z0-9](?:[a-z0-9-]*[a-z0-9])?$/.test(token) &&
      store.skills.value.find(
        (entry) => entry.name === token.slice(1) && !entry.collides_with_builtin,
      );
    if (skill) {
      if (runActive && skill.execution !== 'isolated') {
        store.toast('This main-conversation skill cannot run while a response is active.', 'error');
        return;
      }
      store.prompt.value = '';
      void store.invokeSkill(token.slice(1), args);
      return;
    }
    if (pendingLiveOwners.peek().has(composerOwner)) return;
    requestTranscriptScrollToTail();
    if (liveTextMode && !store.canSteer.peek()) {
      pendingLiveOwners.value = new Set(pendingLiveOwners.peek()).add(composerOwner);
      void store.liveStore.sendText(value).then((sent) => {
        const remaining = new Set(pendingLiveOwners.peek());
        remaining.delete(composerOwner);
        pendingLiveOwners.value = remaining;
        if (store.composerOwnerKey() !== composerOwner) return;
        if (store.prompt.peek().trim() !== value) return;
        if (sent) store.prompt.value = '';
        else if (!store.attachments.peek().length) void store.send({ fromComposer: true });
      });
      return;
    }
    if (store.canSteer.peek()) void store.steer(value);
    else void store.send({ fromComposer: true });
  };
  const startVoice = () => {
    void voice.start(composerOwner, cursor);
  };
  const toggleLiveCall = () => {
    if (store.liveStore.active.peek()) void store.liveStore.stop();
    else void store.liveStore.start();
  };
  const pending = store.steering.value.filter((entry) => entry.sessionId === sessionId);
  const hasUnsent = Boolean(store.runEngine.unsentSteering.value[sessionId]?.length);
  const stop = store.runEngine.stops.value[sessionId];
  const sendingSteering = pending.some(
    ({ state }) => state === 'sending' || state === 'unconfirmed',
  );
  const activeRush = store.activeRush.value;
  const transitioning = rushActive(activeRush);
  const accepted = pending.some((entry) => entry.state === 'pending');
  const canRush = store.runEngine.canRush.value;
  const [QueuePreview, setQueuePreview] = useState(() => loadedQueuePreview);
  useEffect(() => {
    if ((!pending.length && !hasUnsent && !transitioning) || loadedQueuePreview) {
      if (loadedQueuePreview) setQueuePreview(() => loadedQueuePreview);
      return;
    }
    let active = true;
    queuePreviewImport ||= import('./SteeringQueuePreview').then(
      ({ SteeringQueuePreview }) => SteeringQueuePreview,
    );
    void queuePreviewImport
      .then((component) => {
        loadedQueuePreview = component;
        if (active) setQueuePreview(() => component);
      })
      .catch(() => {
        queuePreviewImport = null;
      });
    return () => {
      active = false;
    };
  }, [pending.length, hasUnsent, transitioning]);
  const waitingInteraction = store.interactionOrder.value
    .map((key) => store.interactions.value[key])
    .find(
      (entry) =>
        entry?.sessionId === store.activeSession.value?.id &&
        ['waiting', 'dismissed', 'failed'].includes(entry.state),
    );
  const voiceBusy = VOICE_BUSY_PHASES.includes(voiceState.phase);
  const liveActive = store.liveStore.active.value;
  const hasDraft = Boolean(store.prompt.value.trim()) || store.attachments.value.length > 0;
  // An empty composer has nothing to send, so the send control becomes the Live
  // button. A running turn keeps its progress indicator, and an open call always
  // keeps its stop control. Linked devices keep Live when their host advertises
  // it; dictation remains native-only.
  const liveButton =
    !hasDraft &&
    (liveActive ||
      (store.liveStore.enabled.value && store.liveStore.capability.value.supported && !runActive));
  // Allow launching Live even while a completion is actively streaming on the
  // same session, keeping Stop accessible and preserving the running turn.
  const canLaunchLiveWhileRunning =
    runActive &&
    !session?.delegated &&
    !session?.parentSessionId &&
    (!store.runEngine.compacting.value || canSteer) &&
    !liveActive &&
    store.liveStore.enabled.value &&
    store.liveStore.capability.value.supported;
  const liveLaunchLabel =
    store.liveStore.phase.value === 'failed' ? 'Retry live voice' : 'Start live voice';
  const liveLaunchProvisional = !sessionId || sessionId.startsWith('draft_');
  const liveTextMode =
    !swarm &&
    liveActive &&
    !canSteer &&
    Boolean(store.prompt.value.trim()) &&
    store.attachments.value.length === 0;
  const sendPending = store.sendPending.value || liveTextPending;
  const sendBlocked = store.sendBlocked.value || liveTextPending;
  const thinkingCommandReady = /^\/(thinking|reasoning)(?:\s|$)/i.test(store.prompt.value.trim());
  // Subscribe to the status predicate, not every streamed projection update.
  const unconfirmedSend = useMemo(
    () =>
      computed(
        () =>
          Boolean(
            store.pendingIntents.value[store.activeSessionId.value]?.some(
              (intent) => intent.state === 'unconfirmed' && intent.kind !== 'steering',
            ),
          ) || store.runEngine.activeProjection.value?.run.status === 'unconfirmed',
      ),
    [store],
  ).value;
  // A restored or hydrating workspace is editable, but nothing is sent (or
  // started) until startup is authoritative.
  const connecting = store.workspaceShown.value && !store.startupDone.value;
  const attachmentBlocked = store.attachments.value.some(
    (attachment) => attachment.status === 'preparing' || attachment.status === 'error',
  );
  const steering = !swarm && !liveTextMode && canSteer && hasDraft;
  const loading = !liveButton && !liveTextMode && runActive && !hasDraft;
  // With nothing to send, a stoppable run turns the send slot into a plain Stop
  // square. The transcript status dot is what shows that work is running.
  const stopInSend = loading && canStop;
  const clickSend = () => {
    if (stopInSend) void store.cancel();
    else sendOrCommand();
  };
  const compacting = store.runEngine.compacting.value;
  const ordinarySendLabel = stopInSend
    ? 'Stop'
    : pathNotesPending
      ? 'Waiting for path notes…'
      : compacting && !canSteer && !(liveButton && liveActive)
        ? 'Compacting conversation context'
        : connecting
          ? 'Connecting to term-llm'
          : liveButton
            ? liveActive
              ? 'Stop live voice'
              : liveLaunchLabel
            : liveTextMode
              ? 'Send text to live voice'
              : bindingBlocked
                ? 'Project unavailable'
                : sendPending
                  ? 'Sending message'
                  : loading
                    ? 'Response is running'
                    : sendBlocked
                      ? unconfirmedSend
                        ? 'Send unconfirmed'
                        : 'Checking whether sent'
                      : steering
                        ? 'Steer'
                        : 'Send message';
  const sendLabel = swarm ? 'Send message' : ordinarySendLabel;
  return (
    <footer class="composer">
      <div class="composer-inner">
        <LocalUnconfirmedSends />
        {waitingInteraction && (
          <button
            type="button"
            class="interaction-attention-banner"
            onClick={() => store.openInteraction(waitingInteraction.key)}
          >
            Decision waiting — Open
          </button>
        )}
        {stop && (
          <div role="status">
            {stop.phase === 'waiting'
              ? 'Waiting for the response ID to stop…'
              : stop.phase === 'unconfirmed'
                ? 'Stop not confirmed.'
                : 'Stopping…'}
          </div>
        )}
        {(pending.length > 0 || hasUnsent || (transitioning && !stop)) &&
          (QueuePreview ? (
            <QueuePreview selectedSteering={selectedSteering} />
          ) : (
            <div role="status">Pending steering…</div>
          ))}
        {unconfirmedSend && <UnconfirmedSendNotice ownerId={store.activeSessionId.value} />}
        {!linkedDevicesMode && <VoiceStatus snapshot={voiceSnapshot} voice={voice} />}
        <LiveStatus
          live={store.liveStore}
          attachPhoto={canAttach ? () => camera.current?.click() : undefined}
        />
        {!linkedDevicesMode && !voiceState.capability.supported && (
          <span class="voice-unsupported" id="voiceUnsupported">
            {voiceState.capability.reason}
          </span>
        )}
        {linkedDevicesMode &&
          store.liveStore.enabled.value &&
          !store.liveStore.capability.value.supported && (
            <span class="voice-unsupported" id="liveUnsupported">
              {store.liveStore.capability.value.reason}
            </span>
          )}
        {store.config.approvals !== false && approvalChanged && session && (
          <button
            type="button"
            class={`approval-mode-chip approval-mode-${session.approvalEffectiveMode || 'prompt'}`}
            onClick={() => {
              store.modal.value = 'approvals';
            }}
          >
            <span class="approval-mode-chip-label">Approvals</span> ·{' '}
            {session.guardianAutoSuspended
              ? 'Guardian paused · Prompting'
              : session.approvalRequestedMode === 'auto' && session.guardianAvailable === false
                ? 'Guardian unavailable · Auto fails closed'
                : `${(session.approvalEffectiveMode || 'prompt')[0].toUpperCase()}${(session.approvalEffectiveMode || 'prompt').slice(1)} for this chat`}
            {!session.guardianAutoSuspended &&
            !(session.approvalRequestedMode === 'auto' && session.guardianAvailable === false) &&
            session.approvalDefaultMode
              ? ` · default ${session.approvalDefaultMode}`
              : ''}
          </button>
        )}
        {canGoal && store.goal.value && (
          <button
            type="button"
            id="goalChip"
            class={`goal-chip goal-${store.goal.value.status || 'active'}`}
            onClick={() => {
              store.modal.value = 'goal';
            }}
          >
            <span class="goal-chip-label">Goal</span> · {store.goal.value.status || 'active'}
            {store.goal.value.token_budget
              ? ` · ${store.goal.value.tokens_used || 0}/${store.goal.value.token_budget} tok`
              : ''}{' '}
            · {store.goal.value.objective}
          </button>
        )}
        {bindingBlocked && (
          <div class="composer-binding-error" role="alert">
            This project is unavailable. Restore it or choose No project before sending.
          </div>
        )}
        {pathNotesPending && <div class="branch-tree-note">Waiting for path notes…</div>}
        <div class="composer-box">
          {store.attachments.value.length > 0 && <DraftAttachments prompt={textarea} />}
          {completionsRequested.current && (
            <LazyComposerCompletions
              handleRef={completionHandle}
              textarea={textarea}
              prompt={prompt}
              cursor={cursor}
              setCursor={setCursor}
              composerOwner={composerOwner}
              sessionId={sessionId}
              projectId={projectId}
              worktreeDir={worktreeDir}
              runActive={runActive}
              commandAllowed={commandAllowed}
              onAriaChange={updateCompletionAria}
            />
          )}
          <textarea
            ref={textarea}
            id="promptInput"
            class="prompt"
            rows={1}
            placeholder={canSteer ? 'Steer conversation…' : messagePlaceholder}
            aria-label="Message"
            autoComplete="off"
            spellcheck={false}
            aria-autocomplete="list"
            aria-controls="slashCommandMenu"
            aria-activedescendant={completionAria.activeDescendant}
            aria-expanded={completionAria.expanded}
            value={store.prompt.value}
            onPaste={(event) => {
              if (!canAttach) return;
              const files = Array.from(event.clipboardData?.items || [])
                .filter((item) => item.kind === 'file')
                .map((item) => item.getAsFile())
                .filter((item): item is File => Boolean(item));
              if (files.length) store.addAttachments(files);
            }}
            onFocus={(event) => {
              void LazyComposerCompletions.preload();
              syncSelection(event.currentTarget);
            }}
            onBlur={() => {
              completionHandle.current?.onBlur();
            }}
            onSelect={(event) => syncSelection(event.currentTarget)}
            onCompositionEnd={(event) => syncSelection(event.currentTarget)}
            onClick={(event) => syncSelection(event.currentTarget)}
            onInput={(event) => {
              setCursor(event.currentTarget.selectionStart);
              store.prompt.value = event.currentTarget.value;
              completionHandle.current?.onInput(event.currentTarget);
            }}
            onKeyUp={(event) => syncSelection(event.currentTarget)}
            onKeyDown={(event) => {
              // Safari can end composition before the confirming keydown, while
              // still reporting legacy IME keyCode 229. Guard every action first.
              if (event.isComposing || event.keyCode === 229) return;
              if (completionHandle.current?.onKeyDown(event)) return;
              if (event.key === 'Escape' && sendingSteering && !transitioning) {
                event.preventDefault();
                if (!event.repeat && canStop) void store.cancel();
                return;
              }
              if (event.key === 'Escape' && (accepted || transitioning)) {
                event.preventDefault();
                if (!event.repeat && canRush) void store.rush();
                return;
              }
              if (!store.prompt.value && store.attachments.value.length === 0 && pending.length) {
                const index = pending.findIndex((entry) => entry.id === selectedSteering);
                if (event.key === 'ArrowUp') {
                  event.preventDefault();
                  setSelectedSteering(
                    pending[index < 0 ? pending.length - 1 : Math.max(0, index - 1)].id,
                  );
                  return;
                }
                if (event.key === 'ArrowDown' && index >= 0) {
                  event.preventDefault();
                  setSelectedSteering(pending[index + 1]?.id || null);
                  return;
                }
                if (event.key === 'Delete' && selectedSteering && !transitioning && !stop) {
                  event.preventDefault();
                  void store.cancelSteering(selectedSteering);
                  return;
                }
              }
              if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
                // Ctrl/Cmd+Enter still sends, e.g. from a tablet keyboard.
                if (
                  touchOnlyInput() &&
                  !event.ctrlKey &&
                  !event.metaKey &&
                  !singleLineCommand(store.prompt.value)
                )
                  return;
                event.preventDefault();
                sendOrCommand();
              }
            }}
          />
          <ComposerAddMenu
            camera={camera}
            canMCP={canMCP}
            canGoal={canGoal}
            canUseWorktrees={canUseWorktrees}
          />
          <div ref={actions} class="composer-actions">
            {!store.selectionStore.headerLoading.value && (
              <>
                <ContextMeter />
                <RuntimePicker />
              </>
            )}
            {canStop && !stopInSend && (
              <button
                class="stop-btn visible"
                id="stopBtn"
                type="button"
                onClick={() => void store.cancel()}
              >
                Stop
              </button>
            )}
            {canLaunchLiveWhileRunning && (
              <button
                class="composer-icon-btn live-launch-btn"
                id="liveBtn"
                type="button"
                title={liveLaunchLabel}
                aria-label={liveLaunchLabel}
                disabled={connecting || voiceBusy || bindingBlocked || liveLaunchProvisional}
                onClick={toggleLiveCall}
              >
                <Icon name="live" />
              </button>
            )}
            {!linkedDevicesMode && (
              <button
                class={`composer-icon-btn voice-btn ${voiceState.phase === 'recording' ? 'recording' : ''} ${voiceBusy ? 'busy' : ''}`}
                id="voiceBtn"
                type="button"
                aria-label="Record voice message"
                aria-describedby={!voiceState.capability.supported ? 'voiceUnsupported' : undefined}
                disabled={
                  !voiceState.capability.supported ||
                  voiceBusy ||
                  voiceState.phase === 'failed' ||
                  liveActive
                }
                onPointerEnter={() => voice.preload()}
                onFocus={() => voice.preload()}
                onClick={startVoice}
              >
                <Icon name="microphone" />
              </button>
            )}
            <button
              class={`send-btn ${liveButton ? 'live' : ''} ${liveButton && ['listening', 'speaking'].includes(store.liveStore.phase.value) ? 'live-pulse' : ''} ${loading || (liveButton && store.liveStore.phase.value === 'working') ? 'loading' : ''} ${steering ? 'steer' : ''} ${stopInSend ? 'stop' : ''}`}
              id="sendBtn"
              key={stopInSend ? 'stop' : 'send'}
              type="button"
              title={sendLabel}
              aria-label={sendLabel}
              aria-pressed={liveButton ? liveActive : undefined}
              disabled={
                swarm
                  ? connecting || bindingBlocked || attachmentBlocked
                  : !stopInSend &&
                    (pathNotesPending ||
                      (voiceBusy && thinkingCommandReady) ||
                      connecting ||
                      (!thinkingCommandReady &&
                        ((compacting && !canSteer && !(liveButton && liveActive)) ||
                          (liveButton
                            ? !liveActive && (voiceBusy || bindingBlocked)
                            : liveTextMode
                              ? liveTextPending
                              : (sendBlocked && !loading) ||
                                voiceBusy ||
                                bindingBlocked ||
                                attachmentBlocked ||
                                (!hasDraft && !loading)))))
              }
              onClick={liveButton ? toggleLiveCall : clickSend}
            >
              <Icon
                class="arrow"
                name={liveButton ? 'live' : stopInSend ? 'stop' : steering ? 'steer' : 'send'}
              />
              <span class="spinner" aria-hidden="true" />
            </button>
          </div>
        </div>
      </div>
    </footer>
  );
}
