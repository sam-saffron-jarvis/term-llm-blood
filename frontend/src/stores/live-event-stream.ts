import { LiveCallTools } from './live-call-tools';
import type { LiveCall, LivePhase, LiveTransport } from '../platform/live';
import { decodeSSE } from '../api/client';
import type { Endpoints } from '../api/endpoints';
import { delay } from './live-delay';
import { fulfillLiveAudioHandover } from './live-handover-runner';
import type {
  LiveCallHandle,
  LiveClientTools,
  LiveDelegation,
  LiveEventData,
  LiveSessionChange,
  LiveSessionLabel,
  LiveStore,
  LiveTurn,
} from './live-store';

export { LiveCallTools };

// Keep the endpoint adapters in the lazy call chunk, not the startup bundle.
export function createLiveCall(
  Call: typeof LiveCall,
  endpoints: Endpoints,
  transport: LiveTransport,
  tools: LiveCallTools | null,
): LiveCall {
  return new Call(
    (sdp, sessionId, audioTransport, audioHandover) => {
      const clientTools = tools?.startTools(sessionId);
      return audioHandover
        ? endpoints.liveStart(sdp, sessionId, audioTransport, clientTools, true)
        : endpoints.liveStart(sdp, sessionId, audioTransport, clientTools);
    },
    endpoints.liveStop,
    { transport, openPCMOutput: endpoints.liveAudioOutput, sendPCMInput: endpoints.liveAudioInput },
  );
}

function abortError(error: unknown): boolean {
  return error instanceof DOMException
    ? error.name === 'AbortError'
    : (error as { name?: string } | null)?.name === 'AbortError';
}

// Loaded with the call, before recording begins. Keep the replay cursor,
// deduplication and pending microphone uploads scoped to this one connection.
export async function followLiveEvents(params: {
  endpoints: Endpoints;
  liveId: string;
  call: LiveCallHandle;
  signal: AbortSignal;
  store: Pick<LiveStore, 'phase' | 'sessionId' | 'lastError' | 'delegation'>;
  tools: LiveCallTools | null;
  current: () => boolean;
  onEvent: (event: string, data: LiveEventData) => void;
  onEnd: () => Promise<void>;
}): Promise<void> {
  const { endpoints, liveId, call, signal, store, tools, current, onEvent, onEnd } = params;
  const { lastError } = store;
  const active = new Map<string, LiveDelegation>();
  const captures = new Map<string, AbortSignal>();
  const handledRequests = new Set<string>();
  const aborts = new Set<AbortController>();
  const cancelUploads = () => {
    for (const controller of aborts) controller.abort();
  };
  signal.addEventListener('abort', cancelUploads, { once: true });
  let cursor = 0;
  try {
    let retry = 250;
    while (current() && !signal.aborted) {
      try {
        const response = await endpoints.liveEvents(liveId, cursor, signal);
        if (!current()) {
          await response.body?.cancel();
          return;
        }
        if (!response.ok || !response.body) {
          const body = await response.text();
          if (response.status === 404 || response.status === 410) {
            await onEnd();
            return;
          }
          throw new Error(body || `Live event stream returned ${response.status}`);
        }
        if (lastError.peek() === 'Live updates disconnected. Reconnecting…') lastError.value = '';
        retry = 250;
        for await (const message of decodeSSE(response.body, signal)) {
          if (!current()) return;
          const sequence = Math.max(0, Number(message.id) || 0);
          if (sequence && sequence <= cursor) continue;
          if (sequence) cursor = sequence;
          let data: LiveEventData;
          try {
            data = JSON.parse(message.data || '{}') as LiveEventData;
          } catch {
            continue;
          }
          if (message.event === 'live.ended') {
            await onEnd();
            return;
          }
          if (message.event === 'live.frames_requested') {
            const { request_id, session_id, delegation_id, frame_target } = data;
            const video = call.video;
            if (
              !request_id ||
              !delegation_id ||
              !session_id ||
              session_id !== store.sessionId.peek() ||
              !frame_target ||
              frame_target !== video?.frameTarget
            )
              continue;
            const capture = captures.get(delegation_id);
            captures.delete(delegation_id);
            if (capture && !capture.aborted) {
              void video.sendFrames(capture, (frames) =>
                endpoints.liveFrames(
                  liveId,
                  { request_id, session_id, delegation_id, frames },
                  capture,
                ),
              );
            } else {
              void endpoints
                .liveFrames(liveId, { request_id, session_id, delegation_id, frames: [] }, signal)
                .catch(() => {});
            }
          } else if (message.event === 'live.audio_handover_requested') {
            void fulfillLiveAudioHandover({
              endpoints,
              liveId,
              data,
              isCurrent: current,
              takeAudio: (id, session) =>
                call.takeDelegationAudio?.(id, session) ?? Promise.resolve(null),
              handledRequests,
              aborts,
            });
          } else if (message.event === 'live.tool_calls_cancelled') {
            tools?.cancelRound(String(data.request_id || ''));
          } else if (message.event === 'live.tool_calls_requested') {
            tools?.runRound(data);
          } else {
            // Adopt a restored binding before pinning any microphone segment.
            onEvent(message.event, data);
            if (message.event === 'live.delegation') {
              updateDelegations(store, call, active, data);
              const id = data.delegation_id;
              if (id && data.state === 'queued' && call.video?.captureSignal)
                captures.set(id, call.video.captureSignal);
              if (id && !active.has(id)) captures.delete(id);
            }
          }
        }
      } catch (error) {
        if (!current() || signal.aborted || abortError(error)) return;
        call.video?.stop();
        lastError.value = 'Live updates disconnected. Reconnecting…';
      }
      if (!current() || signal.aborted) return;
      await delay(retry, signal);
      retry = Math.min(5_000, retry * 2);
    }
  } finally {
    signal.removeEventListener('abort', cancelUploads);
    cancelUploads();
  }
}

// Keep pending work and the corresponding microphone pins scoped to this call.
// Finishing a steering request must not hide its still-running parent.
function updateDelegations(
  store: Pick<LiveStore, 'phase' | 'sessionId' | 'lastError' | 'delegation'>,
  call: LiveCallHandle,
  active: Map<string, LiveDelegation>,
  data: LiveEventData,
) {
  const { delegation_id: delegationId, state, text } = data;
  if (!delegationId || !state) return;
  if (state === 'queued')
    call.pinDelegationAudio?.(delegationId, String(data.session_id || store.sessionId.peek()));
  if (state === 'queued' || state === 'running') {
    const entry = { delegationId, state, ...(text ? { text } : {}) };
    active.set(delegationId, entry);
    store.delegation.value = entry;
    store.phase.value = 'working';
    return;
  }
  call.releaseDelegationAudio?.(delegationId);
  active.delete(delegationId);
  // A refusal is guidance to the voice model, not an error for the panel.
  const failure = state === 'failed' ? text : undefined;
  if (failure) store.lastError.value = failure;
  const current = store.delegation.peek();
  if (current && current.delegationId !== delegationId) return;
  const remaining = [...active.values()].at(-1);
  store.delegation.value = remaining ?? {
    delegationId,
    state,
    ...(failure ? { text: failure } : {}),
  };
  store.phase.value = remaining ? 'working' : 'listening';
}

const RECENT_TURN_LIMIT = 20;

export interface LiveSessionHost {
  readonly store: LiveStore;
  readonly endpoints: Endpoints;
  readonly clientTools?: LiveClientTools;
  readonly onSessionChanged: (change: LiveSessionChange) => void;
  readonly resolveSessionLabel: (sessionId: string) => LiveSessionLabel | null;
  readonly onModelChanged?: (
    id: string,
    provider: string,
    model: string,
    effort: string,
    mode: string,
  ) => void;
  getTransport(): LiveTransport;
  getCall(): LiveCallHandle | null;
  attachCall(call: LiveCallHandle): LiveCallHandle;
  setStreamAbort(controller: AbortController | null): void;
  invalidateStream(): number;
  current(generation: number, liveId?: string): boolean;
  clearCall(): void;
}

/**
 * Deferred live-voice session runtime: owns call start/text/event reduction,
 * turn ordering, and WebMCP delegation tools once a call actually starts.
 */
export class LiveSessionController {
  private turnSequence = 0;
  private readonly turnOrder = new WeakMap<LiveTurn, number>();
  private partialOrder: Partial<Record<LiveTurn['role'], number>> = {};
  private tools: LiveCallTools | null = null;

  constructor(private readonly host: LiveSessionHost) {}

  resetTurns(): void {
    this.turnSequence = 0;
    this.partialOrder = {};
  }

  resetTools(): void {
    this.tools?.reset();
  }

  abandonTools(): void {
    this.tools?.abandon();
  }

  dispose(): void {
    this.tools?.dispose();
  }

  // Finalization is not chronological: Gemini may finalize the user's prompt
  // after an interrupted assistant answer. Keep each turn's first-seen slot.
  transcriptTurns(): LiveTurn[] {
    const { store } = this.host;
    const turns = store.recentTurns.value.map((turn, index) => ({
      turn,
      order: this.turnOrder.get(turn) ?? index - RECENT_TURN_LIMIT,
    }));
    for (const role of ['user', 'assistant'] as const) {
      const text = (role === 'user' ? store.partialUser : store.partialAssistant).value;
      if (text)
        turns.push({
          turn: { role, text },
          order: this.partialOrder[role] ?? Number.MAX_SAFE_INTEGER,
        });
    }
    return turns.sort((a, b) => a.order - b.order).map(({ turn }) => turn);
  }

  private retainTurn(turn: LiveTurn): void {
    const { store } = this.host;
    this.turnOrder.set(turn, this.partialOrder[turn.role] ?? ++this.turnSequence);
    store.recentTurns.value = [...store.recentTurns.peek(), turn]
      .sort((a, b) => this.turnOrder.get(a)! - this.turnOrder.get(b)!)
      .slice(-RECENT_TURN_LIMIT);
  }

  async begin(
    generation: number,
    sessionId: string,
    audioOnly: boolean,
    Call: typeof LiveCall,
  ): Promise<boolean> {
    const { store, endpoints } = this.host;
    let call: LiveCallHandle;
    try {
      if (this.host.clientTools)
        this.tools ??= new LiveCallTools(
          endpoints,
          this.host.clientTools,
          store.liveId,
          store.sessionId,
          store.clientToolsAllowed,
        );
      call =
        this.host.getCall() ??
        this.host.attachCall(createLiveCall(Call, endpoints, this.host.getTransport(), this.tools));
    } catch (error) {
      if (!this.host.current(generation)) return false;
      store.lastError.value =
        error instanceof Error ? error.message : 'Live voice could not be loaded.';
      store.phase.value = 'failed' as LivePhase;
      return false;
    }
    if (!this.host.current(generation)) return false;
    const started =
      store.videoEnabled.peek() && !audioOnly
        ? await call.start(sessionId, true)
        : await call.start(sessionId);
    if (!this.host.current(generation) || !started) return false;
    store.liveId.value = started.live_id;
    store.sessionId.value = started.session_id;
    const controller = new AbortController();
    this.host.setStreamAbort(controller);
    void followLiveEvents({
      endpoints,
      liveId: started.live_id,
      call,
      signal: controller.signal,
      store,
      tools: this.tools,
      current: () => this.host.current(generation, started.live_id),
      onEvent: (event, data) => this.applyEvent(event, data),
      onEnd: () => this.endFromServer(generation),
    });
    return true;
  }

  applyEvent(event: string, data: LiveEventData): void {
    const { store } = this.host;
    const call = this.host.getCall();
    if (event === 'live.started') {
      if (store.videoEnabled.peek() || call?.video?.frameTarget) store.video.value = call?.video;
      this.adoptBindingHint(data.session_id);
      store.phase.value = 'listening';
      return;
    }
    // The authoritative binding statement, and the only event that carries the
    // label the panel shows. The app follows it; nothing else moves the call.
    if (event === 'live.session_changed') {
      const sessionId = String(data.session_id || '');
      if (!sessionId) return;
      const previousSessionId = store.sessionId.peek();
      if (previousSessionId && previousSessionId !== sessionId) {
        store.releaseView();
        call?.clearHandoverSession?.(previousSessionId);
      }
      const sessionNumber = Number(data.session_number) || 0;
      const title = String(data.title || '');
      store.sessionId.value = sessionId;
      store.sessionNumber.value = sessionNumber;
      store.sessionTitle.value = title;
      this.host.onSessionChanged({ sessionId, sessionNumber, title });
      return;
    }
    if (event === 'live.model_changed') {
      const { session_id: id, provider, model, effort } = data;
      if (id && id === store.sessionId.peek() && provider && model) {
        if (store.video.peek()?.frameTarget) store.releaseView();
        this.host.onModelChanged?.(id, provider, model, effort || '', data.reasoning_mode || '');
      }
      return;
    }
    if (event === 'live.transcript') {
      if (data.role !== 'user' && data.role !== 'assistant') return;
      const text = String(data.text || '');
      // User previews must not erase assistant text: an interruption archives
      // that text separately, and its event can arrive after the user preview.
      const target = data.role === 'user' ? store.partialUser : store.partialAssistant;
      const previous = store.recentTurns.peek().at(-1);
      if (text && this.partialOrder[data.role] === undefined)
        this.partialOrder[data.role] = ++this.turnSequence;
      // Some providers finalize the same partial after the interruption event.
      // Keep its interrupted marker instead of appending an identical turn.
      const repeatedInterrupted =
        data.role === 'assistant' &&
        !target.peek() &&
        previous?.interrupted &&
        previous.text === text;
      target.value = data.final ? '' : text;
      if (data.final && text.trim() && !repeatedInterrupted)
        this.retainTurn({ role: data.role, text });
      if (data.final || !text) delete this.partialOrder[data.role];
      if (data.role === 'assistant') {
        if (data.final) call?.noteAssistantTurnComplete?.();
        else if (!data.final && text.trim()) call?.noteAssistantSpeechStart?.();
      }
      if (!store.working.peek())
        store.phase.value = data.role === 'assistant' && !data.final ? 'speaking' : 'listening';
      return;
    }
    if (event === 'live.interrupted') {
      const text = store.partialAssistant.peek();
      if (text.trim()) this.retainTurn({ role: 'assistant', text, interrupted: true });
      delete this.partialOrder.assistant;
      store.partialAssistant.value = '';
      if (!store.working.peek()) store.phase.value = 'listening';
      return;
    }
    if (event === 'live.delegation') this.adoptBindingHint(data.session_id);
    if (event === 'live.error') {
      store.lastError.value = String(data.message || 'Live voice reported an error.');
      store.phase.value = 'failed';
    }
  }

  /**
   * Binding recovery only, and strictly local: it may move `sessionId` and
   * re-label it, but it must never call `onSessionChanged` and so never
   * navigate.
   */
  private adoptBindingHint(sessionId: unknown): void {
    const { store } = this.host;
    const next = String(sessionId || '');
    const previous = store.sessionId.peek();
    if (!next || next === previous) return;
    if (previous) {
      store.releaseView();
      this.host.getCall()?.clearHandoverSession?.(previous);
    }
    store.sessionId.value = next;
    const label = this.host.resolveSessionLabel(next);
    store.sessionNumber.value = label?.sessionNumber || 0;
    store.sessionTitle.value = label?.title || '';
  }

  private async endFromServer(generation: number): Promise<void> {
    if (!this.host.current(generation)) return;
    this.host.invalidateStream();
    this.tools?.abandon();
    try {
      await this.host.getCall()?.stop();
    } catch {
      // The server has already declared the session terminal; local cleanup is sufficient.
    }
    this.host.clearCall();
  }
}
