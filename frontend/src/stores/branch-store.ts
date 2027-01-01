import { signal, type ReadonlySignal, type Signal } from '@preact/signals';
import type { Attachment, Message, Session } from '../domain/types';
import type { Modal } from './store-types';
import type { BranchOperations } from './branch-operations';
import type { BranchProgress, BranchStep, NotesJob } from './branch-progress';
import type { WirePathNotesStatus } from '../api/generated/types';
import { uuid } from './store-utils';
import type { AppStoreServices } from './app-store-services';

export interface BranchStoreOptions {
  activeSession: ReadonlySignal<Session | null>;
  activeSessionId: ReadonlySignal<string>;
  draftActive: ReadonlySignal<boolean>;
  attachments: ReadonlySignal<Attachment[]>;
  visibleMessages: ReadonlySignal<Message[]>;
  prompt: Signal<string>;
  modal: Signal<Modal>;
  refreshSidebar: () => Promise<void>;
  publishSessionChange: () => void;
  findSession: (id: string) => Session | undefined;
  createSession: (value: Record<string, unknown>) => Session;
  prependSession: (session: Session) => void;
  selectSession: (session: Session) => Promise<void>;
  send: () => Promise<void>;
  loadSession: (id: string) => Promise<void>;
}

/** Owns branch tree presentation and lazy branch/fork creation commands. */
export class BranchStore {
  readonly tree = signal<Record<string, unknown> | null>(null);
  readonly pathCount = signal(0);
  readonly target = signal('');
  readonly prefill = signal('');
  /** Message a /thread command sends once its chosen context is in place. */
  readonly autoSend = signal('');
  /** Composer text of the /thread command that opened the dialog. */
  private commandPrompt = '';
  readonly busy = signal(false);
  readonly error = signal('');

  readonly notesJobs = signal<ReadonlyMap<string, NotesJob>>(new Map());
  readonly step = signal<BranchStep | null>(null);
  private readonly resuming = signal('');
  private progress?: BranchProgress;
  private operations?: BranchOperations;
  private operationsPromise: Promise<BranchOperations> | null = null;
  private disposed = false;
  private openEarly?: () => void;
  private modalEpoch = 0;
  private retryOperation: { signature: string; idempotencyKey: string } | null = null;

  retryModal?: () => void;

  constructor(
    private readonly services: AppStoreServices,
    private readonly options: BranchStoreOptions,
  ) {}

  private async loadProgress() {
    const module = await import('./branch-progress');
    const progress = (this.progress ??= new module.BranchProgress(
      this.notesJobs,
      this.services,
      this.options.activeSessionId,
      this.options.activeSession,
      this.tree,
      this.options.loadSession,
    ));
    if (this.disposed) progress.dispose();
    return { module, progress };
  }

  private loadOperations(): Promise<BranchOperations> {
    if (this.operations) return Promise.resolve(this.operations);
    if (!this.operationsPromise) {
      const promise = import('./branch-operations').then(({ BranchOperations }) => {
        const operations = (this.operations ??= new BranchOperations({
          services: this.services,
          options: this.options,
          target: this.target,
          prefill: this.prefill,
          autoSend: this.autoSend,
          busy: this.busy,
          error: this.error,
          step: this.step,
          isDisposed: () => this.disposed,
          getModalEpoch: () => this.modalEpoch,
          getCommandPrompt: () => this.commandPrompt,
          setCommandPrompt: (value) => {
            this.commandPrompt = value;
          },
          openContext: (messageId, prefill, autoSend) =>
            this.openContext(messageId, prefill, autoSend),
          branchFrom: (messageId, context, focus, autoSend, prefill) =>
            this.branchFrom(messageId, context, focus, autoSend, prefill),
          setOpenEarly: (fn) => {
            this.openEarly = fn;
          },
          setRetryModal: (fn) => {
            this.retryModal = fn;
          },
          loadProgress: () => this.loadProgress(),
        }));
        return operations;
      });
      this.operationsPromise = promise;
      void promise.catch(() => {
        if (this.operationsPromise === promise) this.operationsPromise = null;
      });
    }
    return this.operationsPromise;
  }

  pending(id: string): boolean {
    const job = this.notesJobs.value.get(id);
    return (!!job && !job.state.value.outcome) || (!!id && this.resuming.value === id);
  }

  async notesChanged(id: string, rev?: number): Promise<boolean> {
    if (this.disposed || this.options.activeSessionId.peek() !== id) return false;
    const { progress } = await this.loadProgress();
    return progress.onTranscriptChanged(id, rev);
  }

  dispose(): void {
    this.disposed = true;
    this.progress?.dispose();
  }

  async refresh(
    sessionId = this.options.activeSessionId.peek(),
    includeBranchPoints = false,
    reportError = false,
  ): Promise<Record<string, unknown> | null> {
    if (!sessionId) {
      this.tree.value = null;
      this.pathCount.value = 0;
      return null;
    }
    try {
      const tree = includeBranchPoints
        ? await this.services.endpoints.tree(sessionId, undefined, true)
        : await this.services.endpoints.tree(sessionId);
      if (this.options.activeSessionId.peek() !== sessionId) return null;

      this.tree.value = tree;
      this.pathCount.value = Math.max(1, Number(tree.path_count) || 1);
      const status = tree.path_notes as WirePathNotesStatus | undefined;
      if (status && status.state !== 'idle' && !this.pending(sessionId)) {
        this.resuming.value = sessionId;
        try {
          const { progress } = await this.loadProgress();
          progress.resume(sessionId, status);
        } finally {
          if (this.resuming.peek() === sessionId) this.resuming.value = '';
        }
      }
      return tree;
    } catch (error) {
      if (this.options.activeSessionId.peek() === sessionId) {
        if (reportError) this.services.toast(error, 'error');
        this.tree.value = null;
        this.pathCount.value = 0;
      }
      return null;
    }
  }

  async load(): Promise<void> {
    const sessionId = this.options.activeSessionId.peek();
    if (!sessionId) {
      this.tree.value = null;
      this.pathCount.value = 0;
      this.services.toast('Start a conversation before opening its paths.', 'error');
      return;
    }
    const tree = await this.refresh(sessionId, true, true);
    if (tree) this.options.modal.value = 'branch';
  }

  async command(kind: 'fork' | 'thread', message = ''): Promise<void> {
    const operations = await this.loadOperations();
    if (this.disposed) return;
    await operations.command(kind, message);
  }

  openContext(messageId: string, prefill = '', autoSend = ''): void {
    this.modalEpoch++;
    this.step.value = null;
    this.target.value = messageId;
    this.prefill.value = prefill;
    this.autoSend.value = autoSend;
    this.commandPrompt = '';
    this.error.value = '';
    this.options.modal.value = 'branch-context';
  }

  /** Creates the path chosen in the context dialog. A /thread command leaves
   *  the composer while the path is created and returns to it on failure. */
  async choose(context: 'clean' | 'notes' | 'focused', focus = ''): Promise<boolean> {
    const autoSend = this.autoSend.peek();
    const original = this.commandPrompt;
    const ownsPrompt = !!original && this.options.prompt.peek() === original;
    if (ownsPrompt) this.options.prompt.value = '';
    const created = await this.branchFrom(
      this.target.peek(),
      context,
      focus,
      autoSend,
      this.prefill.peek(),
    );
    if (!created && ownsPrompt && !this.options.prompt.value) this.options.prompt.value = original;
    return created;
  }

  openNow(skip = false): void {
    const step = this.step.peek();
    if (!step || step.opening != null) return;
    if (skip && step.job) {
      this.skipNotes(step.job);
      return;
    }
    step.action.early = skip ? 'skip' : 'open';
    this.step.value = { ...step };
    this.openEarly?.();
  }

  retryNotes(job: NotesJob): void {
    this.progress?.retry(job);
  }

  skipNotes(job: NotesJob): void {
    this.progress?.skip(job);
  }

  dismissNotes(job: NotesJob): void {
    this.progress?.dismiss(job);
  }

  async branchFrom(
    messageId: string,
    context: string,
    focus = '',
    autoSend = '',
    prefill = '',
  ): Promise<boolean> {
    if (this.busy.peek()) return false;
    const session = this.options.activeSession.value;
    if (!session) {
      this.services.toast('Select a conversation before creating a path.', 'error');
      return false;
    }
    const anchor = Number(messageId) || 0;
    const signature = `${session.id}\u0000${anchor}`;
    if (!this.retryOperation || this.retryOperation.signature !== signature)
      this.retryOperation = { signature, idempotencyKey: uuid() };
    const operation = this.retryOperation;
    const modalTarget = this.target.peek();
    const modalEpoch = this.modalEpoch;
    const ownsBranchModal =
      this.options.modal.peek() === 'branch-context' && modalTarget === messageId;
    const mode = context === 'notes' || context === 'focused' ? context : null;
    const initial: BranchStep | undefined =
      mode && ownsBranchModal
        ? { mode, source: session.number || 0, started: performance.now(), action: {} }
        : undefined;
    if (initial) this.step.value = initial;
    this.busy.value = true;
    this.error.value = '';
    try {
      const [operations, data] = await Promise.all([
        this.loadOperations(),
        this.services.endpoints.branch(session.id, {
          anchor_message_id: anchor,
          idempotency_key: operation.idempotencyKey,
        }),
      ]);
      if (this.disposed) return false;
      return await operations.finishBranch({
        session,
        anchor,
        data,
        clearRetry: () => {
          if (this.retryOperation === operation) this.retryOperation = null;
        },
        context,
        focus,
        autoSend,
        prefill,
        modalTarget,
        modalEpoch,
        ownsBranchModal,
        initial,
      });
    } catch (error) {
      const message =
        error instanceof Error ? error.message : 'Could not create conversation path.';
      if (
        ownsBranchModal &&
        this.modalEpoch === modalEpoch &&
        this.options.modal.peek() === 'branch-context' &&
        this.target.peek() === modalTarget
      )
        this.step.value = null;
      this.error.value = message;
      this.services.toast(message, 'error');
      return false;
    } finally {
      this.busy.value = false;
    }
  }
}
