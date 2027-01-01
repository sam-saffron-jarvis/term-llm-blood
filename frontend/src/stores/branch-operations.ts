import type { Signal } from '@preact/signals';
import type { Session } from '../domain/types';
import { errorMessage } from '../domain/text';
import type { AppStoreServices } from './app-store-services';
import type { BranchProgress, BranchStep } from './branch-progress';
import type { BranchStoreOptions } from './branch-store';

export interface BranchOperationHost {
  readonly services: AppStoreServices;
  readonly options: BranchStoreOptions;
  readonly target: Signal<string>;
  readonly prefill: Signal<string>;
  readonly autoSend: Signal<string>;
  readonly busy: Signal<boolean>;
  readonly error: Signal<string>;
  readonly step: Signal<BranchStep | null>;
  isDisposed(): boolean;
  getModalEpoch(): number;
  getCommandPrompt(): string;
  setCommandPrompt(value: string): void;
  openContext(messageId: string, prefill?: string, autoSend?: string): void;
  branchFrom(
    messageId: string,
    context: string,
    focus?: string,
    autoSend?: string,
    prefill?: string,
  ): Promise<boolean>;
  setOpenEarly(fn: (() => void) | undefined): void;
  setRetryModal(fn: (() => void) | undefined): void;
  loadProgress(): Promise<{
    module: typeof import('./branch-progress');
    progress: BranchProgress;
  }>;
}

/**
 * Deferred conversation-branching commands and path creation workflow.
 * Loaded only when the user actually runs /fork, /thread, or creates a path.
 */
export class BranchOperations {
  constructor(private readonly host: BranchOperationHost) {}

  async command(kind: 'fork' | 'thread', message = ''): Promise<void> {
    const { services, options, busy } = this.host;
    const session = options.activeSession.value;
    if (!session || options.draftActive.value) {
      services.toast('Start the conversation before creating a thread or fork.', 'error');
      return;
    }
    if (busy.peek()) {
      services.toast('A conversation path is already being created.', 'info');
      return;
    }
    if (options.attachments.value.length) {
      services.toast('Create the thread or fork before attaching files or images.', 'error');
      return;
    }
    if (kind === 'thread') {
      // A thread starts from anchor zero: the whole conversation is "later",
      // so it offers the same context choices as forking from a message.
      this.host.openContext('0', '', message.trim());
      this.host.setCommandPrompt(options.prompt.peek());
      return;
    }
    const anchor =
      [...options.visibleMessages.value].reverse().find((entry) => Number(entry.durableRowId) > 0)
        ?.durableRowId || 0;
    const original = options.prompt.value;
    options.prompt.value = '';
    const created = await this.host.branchFrom(String(anchor), 'clean', '', message.trim());
    if (!created && !options.prompt.value) options.prompt.value = original;
  }

  private async refreshCreatedPath(target: Session): Promise<Session> {
    const { services, options } = this.host;
    try {
      await options.refreshSidebar();
    } catch (error) {
      services.toast(
        `New path created, but the sidebar could not refresh: ${errorMessage(error)}`,
        'error',
      );
    }
    const current = options.findSession(target.id);
    if (!current) options.prependSession(target);
    options.publishSessionChange();
    return current || target;
  }

  private async openPath(
    target: Session,
    sourceID: string,
    prefill: string,
    autoSend: string,
  ): Promise<void> {
    const { services, options } = this.host;
    if (options.activeSessionId.peek() !== sourceID) return;
    try {
      await options.selectSession(target);
    } catch (error) {
      services.toast(
        `New path created, but it could not be opened: ${errorMessage(error)}`,
        'error',
      );
      return;
    }
    if (autoSend) {
      options.prompt.value = autoSend;
      try {
        await options.send();
      } catch (error) {
        services.toast(
          `New path created, but its first message could not be sent: ${errorMessage(error)}`,
          'error',
        );
      }
    } else if (prefill && options.activeSessionId.peek() === target.id)
      options.prompt.value = prefill;
  }

  async finishBranch(params: {
    session: Session;
    anchor: number;
    data: Record<string, unknown>;
    clearRetry: () => void;
    context: string;
    focus: string;
    autoSend: string;
    prefill: string;
    modalTarget: string;
    modalEpoch: number;
    ownsBranchModal: boolean;
    initial?: BranchStep;
  }): Promise<boolean> {
    const {
      session,
      anchor,
      data,
      clearRetry,
      context,
      focus,
      autoSend,
      prefill,
      modalTarget,
      modalEpoch,
      ownsBranchModal,
      initial,
    } = params;
    const { services, options, target: targetSignal, error: errorSignal, step } = this.host;
    const ownsModal = () =>
      ownsBranchModal &&
      this.host.getModalEpoch() === modalEpoch &&
      options.modal.value === 'branch-context' &&
      targetSignal.value === modalTarget;
    const finishBranchModal = () => {
      if (ownsModal()) {
        targetSignal.value = '';
        this.host.prefill.value = '';
        this.host.autoSend.value = '';
        step.value = null;
        options.modal.value = '';
      }
    };
    const mode = context === 'notes' || context === 'focused' ? context : null;
    let createdID = '';
    try {
      const child =
        data.session && typeof data.session === 'object'
          ? (data.session as Record<string, unknown>)
          : data;
      const id = String(child.id || data.session_id || '').trim();
      if (!id) throw new Error('Branch response did not identify the new conversation path.');

      createdID = id;
      clearRetry();
      let target = options.findSession(id);
      if (!target) {
        target = options.createSession({ ...child, id });
        options.prependSession(target);
      }
      if (mode) {
        const created = target;
        const open = () =>
          this.openPath(options.findSession(id) || created, session.id, prefill, autoSend);
        void this.refreshCreatedPath(target);
        if (!this.host.isDisposed()) {
          const { module, progress } = await this.host.loadProgress();
          if (this.host.isDisposed()) return true;
          await module.trackNotes(
            progress,
            id,
            target.number || 0,
            mode,
            focus,
            {
              sourceId: session.id,
              anchor,
            },
            open,
            initial && {
              initial,
              step,
              owns: ownsModal,
              close: finishBranchModal,
              waitForAction: (fn) => {
                this.host.setOpenEarly(fn);
              },
              bindRetry: (fn) => {
                this.host.setRetryModal(fn);
              },
            },
          );
        }
      } else {
        target = await this.refreshCreatedPath(target);
        await this.openPath(target, session.id, prefill, autoSend);
        finishBranchModal();
      }
      return true;
    } catch (error) {
      const detail = errorMessage(error);
      if (createdID) {
        services.toast(
          `New path created, but the browser could not finish opening it: ${detail}`,
          'error',
        );
        finishBranchModal();
        return true;
      }
      const message = detail || 'Could not create conversation path.';
      if (ownsModal()) step.value = null;
      errorSignal.value = message;
      services.toast(message, 'error');
      return false;
    }
  }
}
