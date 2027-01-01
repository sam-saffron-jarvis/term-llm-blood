import { computed, signal, type ReadonlySignal, type Signal } from '@preact/signals';
import type { Endpoints } from '../api/endpoints';
import type { VoiceHandoverClip } from '../domain/voice-handover';
import type { LivePhase, LiveSnapshot, LiveStartResponse, LiveTransport } from '../platform/live';
import type { LiveVideo } from '../platform/live-video';
import { liveCapability } from '../platform/voice';
import type { LiveSessionController } from './live-event-stream';
import type { ClientToolBridge } from './webmcp-store';

export interface LiveTurn {
  interrupted?: boolean;
  role: 'user' | 'assistant';
  text: string;
}

// The lifecycle a delegation reaches. `refused` is terminal like `done`: the host
// declined the request's form or routing and corrected the voice model, which is
// the only audience for that guidance. Nothing failed and nothing ran, so a
// refusal must never become a user-facing error.
export type LiveDelegationState = 'queued' | 'running' | 'done' | 'refused' | 'failed';

export interface LiveDelegation {
  delegationId: string;
  state: LiveDelegationState;
  text?: string;
}

export interface LiveCallHandle {
  readonly snapshot: LiveSnapshot;
  subscribe(listener: (snapshot: LiveSnapshot) => void): () => void;
  readonly video?: LiveVideo;
  start(sessionId: string, video?: boolean): Promise<LiveStartResponse | null>;
  stop(): Promise<void>;
  dispose(): void;
  pinDelegationAudio?(delegationId: string, sessionId: string): void;
  takeDelegationAudio?(delegationId: string, sessionId: string): Promise<VoiceHandoverClip | null>;
  releaseDelegationAudio?(delegationId: string): void;
  clearHandoverSession?(sessionId: string): void;
  clearHandoverForTypedInput?(): void;
  noteAssistantSpeechStart?(): void;
  noteAssistantTurnComplete?(): void;
}

export interface LiveEventData {
  role?: 'user' | 'assistant';
  text?: string;
  final?: boolean;
  interim?: boolean;
  delegation_id?: string;
  state?: LiveDelegationState;
  message?: string;
  session_id?: string;
  session_number?: number;
  provider?: string;
  model?: string;
  effort?: string;
  reasoning_mode?: string;
  title?: string;
  request_id?: string;
  frame_target?: string;
  deadline_ms?: number;
  calls?: unknown;
}

/**
 * The page's own tools (WebMCP), which a call offers its delegated turns and
 * runs for them. `definitions` must be reactive: the call re-declares the tools
 * whenever what it returns changes.
 */
export type LiveClientTools = Pick<ClientToolBridge, 'definitions' | 'run'>;

/** The chat session a live call drives after the server moved its binding. */
export interface LiveSessionChange {
  sessionId: string;
  sessionNumber: number;
  title: string;
}

/**
 * How this page is admitted. `linkedDevices` is the top-level web-v1 peer
 * profile, which is host-executed only unless the host explicitly advertised
 * `linked_devices.device_tools` (`deviceTools`): without that flag it can never
 * declare page tools or run device tool rounds, whatever else is advertised.
 */
export interface LiveCapabilityOptions {
  linkedDevices?: boolean;
  deviceTools?: boolean;
}

/**
 * Whether the host lets the authenticated page run delegated turns itself.
 *
 * The server advertises `delegation_modes` with the live capability. A web-v1
 * linked device is host-executed only by default: the host keeps `"server"` and
 * omits `"client"`, and it rejects page-tool declarations, tool-round results,
 * and device tools. That restriction is also forced by the caller's
 * linked-device profile, so an omitted or over-broad mode list cannot re-enable
 * device authority. A linked device gains client delegation only with both the
 * explicit `device_tools` grant and an advertised `"client"` mode; an omitted
 * list does not count. Ordinary mode allows client delegation unless the
 * advertised modes exclude it.
 */
function clientDelegationOffered(
  capability: Record<string, unknown> | undefined,
  options: LiveCapabilityOptions,
): boolean {
  const modes = capability?.delegation_modes;
  if (options.linkedDevices) {
    return (
      options.deviceTools === true &&
      Array.isArray(modes) &&
      modes.some((mode) => mode === 'client')
    );
  }
  if (!Array.isArray(modes)) return true;
  return modes.some((mode) => mode === 'client');
}

/** How the app names a session the call was found bound to. */
export interface LiveSessionLabel {
  sessionNumber: number;
  title: string;
}

export class LiveStore {
  readonly enabled = signal(false);
  readonly video = signal<LiveVideo | undefined>(undefined);
  readonly videoEnabled = signal(false);
  /**
   * Whether the host allows this page to declare page tools and run delegated
   * tool rounds. Host-executed (`"server"`) calls must never touch either path.
   */
  readonly clientToolsAllowed = signal(true);
  readonly phase: Signal<LivePhase> = signal('idle');
  readonly capability = signal(this.callCapability());
  readonly partialUser = signal('');
  readonly partialAssistant = signal('');
  readonly recentTurns = signal<LiveTurn[]>([]);
  readonly delegation = signal<LiveDelegation | null>(null);
  readonly lastError = signal('');
  readonly liveId = signal('');
  // The binding is owned by the store, not by the media layer: `start` seeds it
  // and `live.session_changed` moves it. Number and title stay empty until the
  // server reports them, which is why they are separate signals.
  readonly sessionId = signal('');
  readonly sessionNumber = signal(0);
  readonly sessionTitle = signal('');
  readonly active: ReadonlySignal<boolean> = computed(
    () =>
      Boolean(this.liveId.value) ||
      ['requesting-permission', 'connecting'].includes(this.phase.value),
  );
  readonly working: ReadonlySignal<boolean> = computed(() => {
    const state = this.delegation.value?.state;
    return state === 'queued' || state === 'running';
  });

  get transcriptTurns(): LiveTurn[] {
    if (this.controller) return this.controller.transcriptTurns();
    const turns = [...this.recentTurns.value];
    if (this.partialUser.value) turns.push({ role: 'user', text: this.partialUser.value });
    if (this.partialAssistant.value)
      turns.push({ role: 'assistant', text: this.partialAssistant.value });
    return turns;
  }

  private call: LiveCallHandle | null = null;
  private transport: LiveTransport = 'webrtc';
  private unsubscribeCall: () => void = () => {};
  private generation = 0;
  private streamAbort: AbortController | null = null;
  private disposed = false;
  private controller: LiveSessionController | null = null;

  constructor(
    private readonly endpoints: Endpoints,
    private readonly ensureSession: () => string | Promise<string>,
    call?: LiveCallHandle,
    // LiveStore owns live state; navigation is not its job. The app decides
    // where a moved call should take the UI — and only `live.session_changed`,
    // the authoritative binding statement, is allowed to ask it to move.
    private readonly onSessionChanged: (change: LiveSessionChange) => void = () => {},
    // Binding hints carry no title, so the app names them from what it knows.
    private readonly resolveSessionLabel: (sessionId: string) => LiveSessionLabel | null = () =>
      null,
    // Voice delegations are host turns, so the page's tools reach them only
    // through the call: declared with it, and run here when a turn stops on one.
    private readonly clientTools?: LiveClientTools,
    private readonly onModelChanged?: (
      id: string,
      provider: string,
      model: string,
      effort: string,
      mode: string,
    ) => void,
  ) {
    if (call) this.attachCall(call);
  }

  private callCapability(): LiveSnapshot['capability'] {
    return liveCapability(this.transport);
  }

  private attachCall(call: LiveCallHandle): LiveCallHandle {
    this.call = call;
    this.capability.value = call.snapshot.capability;
    this.unsubscribeCall = call.subscribe((snapshot) => this.applyCallSnapshot(snapshot));
    return call;
  }

  applyCapability(value: unknown, options: LiveCapabilityOptions = {}): void {
    const capability =
      value && typeof value === 'object' ? (value as Record<string, unknown>) : undefined;
    const nextTransport: LiveTransport =
      capability?.transport === 'http_pcm'
        ? 'http_pcm'
        : capability?.transport === 'websocket_pcm'
          ? 'websocket_pcm'
          : 'webrtc';
    if (nextTransport !== this.transport && this.call && !this.active.peek()) {
      this.unsubscribeCall();
      this.call.dispose();
      this.call = null;
      this.unsubscribeCall = () => {};
    }
    this.transport = nextTransport;
    if (!this.call) this.capability.value = this.callCapability();
    this.clientToolsAllowed.value = clientDelegationOffered(capability, options);
    if (!this.clientToolsAllowed.peek()) {
      // The server owns this call's delegations, so a declaration queued for
      // the previous capability must never reach it, and device work already
      // running for a round stops now.
      this.controller?.resetTools();
    }
    this.videoEnabled.value =
      capability?.video === true && nextTransport === 'webrtc' && capability.provider === 'openai';
    if (
      !this.videoEnabled.peek() &&
      !(capability?.provider === 'chatgpt' && this.call?.video?.frameTarget)
    ) {
      this.call?.video?.stop();
      this.video.value = undefined;
    }
    this.enabled.value = capability?.enabled === true;
    if (!this.enabled.peek() && this.active.peek()) void this.stop();
  }

  async start(audioOnly = false): Promise<boolean> {
    if (this.disposed || !this.enabled.peek()) {
      this.lastError.value = 'Live voice is unavailable on this server.';
      return false;
    }
    if (!this.capability.peek().supported) {
      this.lastError.value = this.capability.peek().reason;
      this.phase.value = 'failed';
      return false;
    }
    if (this.active.peek()) return true;

    const generation = this.invalidateStream();
    this.partialUser.value = '';
    this.partialAssistant.value = '';
    this.recentTurns.value = [];
    this.controller?.resetTurns();
    this.delegation.value = null;
    // A new call starts with no page tools unless its start request declares them.
    this.controller?.resetTools();
    this.lastError.value = '';
    this.sessionNumber.value = 0;
    this.sessionTitle.value = '';
    let sessionId: string;
    let media: typeof import('../platform/live');
    let stream: typeof import('./live-event-stream');
    try {
      // A new-chat draft has no durable session yet. Materialize it with the
      // selected project/model before a voice delegation tries to run there.
      sessionId = await this.ensureSession();
      if (!this.current(generation)) return false;
      if (!sessionId) throw new Error('A chat session is required for live voice.');
      // Load the media and event handlers together only when starting a call.
      [media, stream] = await Promise.all([
        import('../platform/live'),
        import('./live-event-stream'),
      ]);
      if (!this.current(generation)) return false;
    } catch (error) {
      if (!this.current(generation)) return false;
      this.lastError.value =
        error instanceof Error ? error.message : 'Live voice could not be loaded.';
      this.phase.value = 'failed';
      return false;
    }
    const controller = this.bindController(stream.LiveSessionController);
    return controller.begin(generation, sessionId, audioOnly, media.LiveCall);
  }

  /** Attaches the deferred runtime controller once its lazy chunk has loaded. */
  bindController(Controller: typeof LiveSessionController): LiveSessionController {
    return (this.controller ??= new Controller({
      store: this,
      endpoints: this.endpoints,
      clientTools: this.clientTools,
      onSessionChanged: this.onSessionChanged,
      resolveSessionLabel: this.resolveSessionLabel,
      onModelChanged: this.onModelChanged,
      getTransport: () => this.transport,
      getCall: () => this.call,
      attachCall: (call) => this.attachCall(call),
      setStreamAbort: (abort) => {
        this.streamAbort = abort;
      },
      invalidateStream: () => this.invalidateStream(),
      current: (gen, liveId) => this.current(gen, liveId),
      clearCall: () => this.clearCall(),
    }));
  }

  async stop(): Promise<void> {
    if (this.disposed) return;
    this.invalidateStream();
    this.controller?.abandonTools();
    try {
      await this.call?.stop();
    } catch (error) {
      this.lastError.value =
        error instanceof Error ? error.message : 'The live voice session could not be closed.';
    } finally {
      this.clearCall();
    }
  }

  async sendText(text: string): Promise<boolean> {
    const liveId = this.liveId.peek();
    const clean = text.trim();
    if (!liveId || !clean) return false;
    // Typed input must never inherit an earlier spoken mic clip.
    this.call?.clearHandoverForTypedInput?.();
    try {
      await this.endpoints.liveText(liveId, clean);
      return true;
    } catch (error) {
      this.lastError.value =
        error instanceof Error ? error.message : 'The live session did not receive the message.';
      return false;
    }
  }

  private applyCallSnapshot(snapshot: LiveSnapshot): void {
    if (this.disposed) return;
    this.capability.value = snapshot.capability;
    this.liveId.value = snapshot.liveId;
    if (!snapshot.liveId) this.video.value = undefined;
    // The media layer only knows the session it was started with, so mirroring
    // it here would revert a server-side switch on the next phase change.
    // `start` seeds the binding and `live.session_changed` moves it from then on.
    if (
      ['idle', 'requesting-permission', 'connecting', 'listening', 'failed', 'ended'].includes(
        snapshot.phase,
      )
    )
      this.phase.value = snapshot.phase;
    if (snapshot.error) this.lastError.value = snapshot.error;
  }

  releaseView(): void {
    const video = this.video.peek();
    video?.stop();
    if (video?.frameTarget) this.video.value = undefined;
  }

  private clearCall(): void {
    this.liveId.value = '';
    this.sessionId.value = '';
    this.sessionNumber.value = 0;
    this.sessionTitle.value = '';
    this.phase.value = 'ended';
    this.delegation.value = null;
    this.controller?.abandonTools();
    this.partialUser.value = '';
    this.partialAssistant.value = '';
  }

  private invalidateStream(): number {
    this.generation += 1;
    this.streamAbort?.abort();
    this.streamAbort = null;
    return this.generation;
  }

  private current(generation: number, liveId = this.liveId.peek()): boolean {
    return !this.disposed && generation === this.generation && liveId === this.liveId.peek();
  }

  dispose(): void {
    if (this.disposed) return;
    this.invalidateStream();
    this.disposed = true;
    this.controller?.dispose();
    this.unsubscribeCall();
    this.call?.dispose();
    this.video.value = undefined;
    this.liveId.value = '';
    this.sessionId.value = '';
    this.sessionNumber.value = 0;
    this.sessionTitle.value = '';
    this.phase.value = 'ended';
  }
}
