package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"math"
	"strings"
	"unicode/utf8"

	"github.com/term-llm/term-llm/internal/llm/core"
)

// writeStream exposes only Chat Completions data, never provider diagnostics.
// The caller owns stream lifetime and passes ctx to the provider that created it.
func writeStream(ctx context.Context, w io.Writer, stream core.Stream, textOnly bool) error {
	type fields = map[string]any
	type choice struct {
		Index  int     `json:"index"`
		Delta  fields  `json:"delta"`
		Finish *string `json:"finish_reason"`
	}
	invalid := errors.New("invalid provider stream")
	truncated := errors.New("incomplete provider stream")
	failed := errors.New("provider stream failed")
	if stream == nil || w == nil {
		return invalid
	}

	write := func(frame []byte) error {
		if err := ctx.Err(); err != nil {
			return err
		}
		if n, err := w.Write(frame); err != nil || n != len(frame) {
			return errors.New("could not write provider stream")
		}
		switch f := w.(type) {
		case interface{ Flush() error }:
			if f.Flush() != nil {
				return errors.New("could not flush provider stream")
			}
		case interface{ Flush() }:
			f.Flush()
		}
		return nil
	}
	first := true
	chunk := func(delta fields, finish *string, usage fields) error {
		if first {
			delta["role"] = "assistant"
			first = false
		}
		body := fields{"object": "chat.completion.chunk", "choices": []choice{{Delta: delta, Finish: finish}}}
		if usage != nil {
			body["usage"] = usage
		}
		data, err := json.Marshal(body)
		if err != nil {
			return invalid
		}
		frame := append([]byte("data: "), data...)
		return write(append(frame, '\n', '\n'))
	}
	validString := func(s string) bool {
		return utf8.ValidString(s) && strings.IndexByte(s, 0) == -1
	}

	var finish string
	// Do not release calls, usage or a finish marker until the provider closes
	// cleanly after Done. In particular, a failed turn cannot forward a call.
	var calls []fields
	seen := make(map[string]bool)
	var callBytes int
	const maxCallBytes = 4 << 20
	const maxCalls = 1024
	var haveUsage bool
	var prompt, output, cached, cacheWrite, reasoning, total int
	add := func(dst *int, n int) bool {
		if n < 0 || n > math.MaxInt-*dst {
			return false
		}
		*dst += n
		return true
	}

	for {
		if err := ctx.Err(); err != nil {
			return err
		}
		e, err := stream.Recv()
		if ctx.Err() != nil {
			return ctx.Err()
		}
		if textOnly && (e.Type == core.EventToolCall || e.Type == core.EventToolActivity || e.Type == core.EventToolExecStart || e.Type == core.EventToolExecEnd || e.Tool != nil || e.ToolResponse != nil) {
			return invalid
		}
		if e.Type == core.EventError || e.Err != nil {
			return failed
		}
		if err == io.EOF {
			if finish == "" {
				return truncated
			}
			break
		}
		if err != nil {
			return failed
		}
		if finish != "" {
			return invalid
		}
		switch e.Type {
		case core.EventTextDelta, core.EventReasoningDelta:
			key := "content"
			if e.Type == core.EventReasoningDelta {
				if core.NormalizeReasoningKind(e.ReasoningKind) == core.ReasoningKindEncrypted {
					continue
				}
				key = "reasoning_content"
			}
			if !validString(e.Text) {
				return invalid
			}
			if e.Text != "" {
				if err := chunk(fields{key: e.Text}, nil, nil); err != nil {
					return err
				}
			}
		case core.EventToolCall:
			t := e.Tool
			if e.ToolInline || e.ToolResponse != nil || t == nil || t.InvalidArguments != nil ||
				strings.TrimSpace(t.ID) == "" || strings.TrimSpace(t.Name) == "" ||
				!validString(t.ID) || !validString(t.Name) || seen[t.ID] || len(calls) >= maxCalls {
				return invalid
			}
			for _, size := range []int{len(t.ID), len(t.Name), len(t.Arguments)} {
				if size > maxCallBytes-callBytes {
					return invalid
				}
				callBytes += size
			}
			args := bytes.TrimSpace(t.Arguments)
			if len(args) == 0 || args[0] != '{' || !utf8.Valid(t.Arguments) || !json.Valid(t.Arguments) {
				return invalid
			}
			seen[t.ID] = true
			calls = append(calls, fields{"index": len(calls), "id": t.ID, "type": "function",
				"function": fields{"name": t.Name, "arguments": string(t.Arguments)}})
		case core.EventUsage:
			u := e.Use
			if u == nil || !add(&prompt, u.InputTokens) || !add(&prompt, u.CachedInputTokens) ||
				!add(&prompt, u.CacheWriteTokens) || !add(&cached, u.CachedInputTokens) ||
				!add(&cacheWrite, u.CacheWriteTokens) || !add(&output, u.OutputTokens) ||
				!add(&reasoning, u.ReasoningTokens) {
				return invalid
			}
			total = prompt
			if !add(&total, output) {
				return invalid
			}
			haveUsage = true
		case core.EventDone:
			reason := strings.ToLower(strings.TrimSpace(e.TerminationReason))
			reason = strings.NewReplacer("-", "_", " ", "_").Replace(reason)
			reason = strings.TrimPrefix(strings.TrimPrefix(reason, "response."), "finish_reason_")
			switch reason {
			case "length", "model_length", "max_length", "max_tokens", "max_output_tokens", "max_completion_tokens", "incomplete", "truncated", "pause_turn":
				return truncated
			case "failed", "error", "cancelled", "canceled", "malformed_function_call", "unexpected_tool_call":
				return failed
			case "tool_calls", "tool_use", "function_call":
				if len(calls) == 0 {
					return invalid
				}
				finish = "tool_calls"
			case "content_filter", "refusal", "safety", "recitation", "blocklist", "prohibited_content", "spii":
				if len(calls) != 0 {
					return invalid
				}
				finish = "content_filter"
			default:
				finish = "stop"
				if len(calls) != 0 {
					finish = "tool_calls"
				}
			}
		case core.EventHeartbeat, core.EventRetry, core.EventPhase, core.EventContextUsage,
			core.EventUsageCheckpoint, core.EventCacheKeepalive, core.EventCompaction, core.EventCompactionStatus,
			core.EventToolActivity, core.EventToolExecStart, core.EventToolExecEnd, core.EventProviderReplay,
			core.EventModelSwitch, core.EventSteering, core.EventSwarmInstructions, core.EventImageGenerated:
			// Metadata has no Chat Completions delta and may contain private data.
		default:
			// Discard/replay and synchronous discovery cannot be represented safely.
			return invalid
		}
	}

	delta := fields{}
	if len(calls) != 0 {
		delta["tool_calls"] = calls
	}
	var usage fields
	if haveUsage {
		usage = fields{"prompt_tokens": prompt, "completion_tokens": output, "total_tokens": total}
		if cached != 0 || cacheWrite != 0 {
			usage["prompt_tokens_details"] = fields{"cached_tokens": cached, "cache_write_tokens": cacheWrite}
		}
		if reasoning != 0 {
			usage["completion_tokens_details"] = fields{"reasoning_tokens": reasoning}
		}
	}
	if err := chunk(delta, &finish, usage); err != nil {
		return err
	}
	return write([]byte("data: [DONE]\n\n"))
}
