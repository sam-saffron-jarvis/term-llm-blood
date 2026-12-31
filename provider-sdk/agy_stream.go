package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"unicode/utf8"

	"github.com/term-llm/term-llm/internal/llm/core"
)

var errInvalidAgyStream = errors.New("invalid provider stream")

type agyStreamState uint8

const (
	agyStreamReading agyStreamState = iota
	agyStreamEmitDone
	agyStreamEmitEOF
)

// writeAgyStream adapts an agyacp single-request stream onto writeStream.
// When agyacp/bridge.go delivers a valid registered inline tool proposal,
// the adapter yields that first proposal as one normal Chat Completions tool
// call with a valid unique ID for Blood and closes the adapted stream cleanly
// without ever writing to or closing ToolResponse. The caller owns cancelling
// the provider turn context and closing the underlying stream/provider on return.
func writeAgyStream(ctx context.Context, out io.Writer, stream core.Stream, req core.Request) error {
	if ctx == nil || out == nil || stream == nil {
		return errInvalidAgyStream
	}
	adapter, err := newAgyStreamAdapter(ctx, stream, req)
	if err != nil {
		return err
	}
	return writeStream(ctx, out, adapter, false)
}

type agyStreamAdapter struct {
	ctx        context.Context
	stream     core.Stream
	registered map[string]bool
	toolChoice core.ToolChoice
	usedIDs    map[string]bool
	state      agyStreamState
	sawDone    bool
	yielded    bool
	toolCtx    context.Context
	newID      func() string
}

func newAgyStreamAdapter(ctx context.Context, stream core.Stream, req core.Request) (*agyStreamAdapter, error) {
	registered := make(map[string]bool, len(req.Tools))
	for _, spec := range req.Tools {
		if !agyValidIdentifier(spec.Name) || spec.Name == "read_spill" || registered[spec.Name] {
			return nil, errInvalidAgyStream
		}
		registered[spec.Name] = true
	}

	switch req.ToolChoice.Mode {
	case "", core.ToolChoiceAuto, core.ToolChoiceNone:
	case core.ToolChoiceRequired:
		if len(registered) == 0 {
			return nil, errInvalidAgyStream
		}
	case core.ToolChoiceName:
		if !registered[req.ToolChoice.Name] {
			return nil, errInvalidAgyStream
		}
	default:
		return nil, errInvalidAgyStream
	}

	usedIDs := make(map[string]bool)
	for _, msg := range req.Messages {
		for _, part := range msg.Parts {
			if part.ToolCall != nil && part.ToolCall.ID != "" {
				usedIDs[part.ToolCall.ID] = true
			}
			if part.ToolResult != nil && part.ToolResult.ID != "" {
				usedIDs[part.ToolResult.ID] = true
			}
		}
	}

	return &agyStreamAdapter{
		ctx:        ctx,
		stream:     stream,
		registered: registered,
		toolChoice: req.ToolChoice,
		usedIDs:    usedIDs,
		newID:      core.NewSyntheticToolCallID,
	}, nil
}

// Close satisfies core.Stream without closing the underlying provider stream;
// the caller owns turn cancellation and stream/provider cleanup after return.
func (a *agyStreamAdapter) Close() error { return nil }

func (a *agyStreamAdapter) Recv() (core.Event, error) {
	if err := a.ctx.Err(); err != nil {
		return core.Event{}, err
	}

	switch a.state {
	case agyStreamEmitDone:
		if a.toolCtx != nil && a.toolCtx.Err() != nil {
			return core.Event{}, a.toolCtx.Err()
		}
		a.state = agyStreamEmitEOF
		return core.Event{
			Type:              core.EventDone,
			TerminationReason: "tool_calls",
		}, nil
	case agyStreamEmitEOF:
		if a.toolCtx != nil && a.toolCtx.Err() != nil {
			return core.Event{}, a.toolCtx.Err()
		}
		return core.Event{}, io.EOF
	}

	e, err := a.stream.Recv()
	if ctxErr := a.ctx.Err(); ctxErr != nil {
		return core.Event{}, ctxErr
	}
	if e.Type == core.EventError || e.Err != nil {
		return e, err
	}
	if err != nil {
		return e, err
	}
	if a.sawDone {
		return core.Event{}, errInvalidAgyStream
	}

	switch e.Type {
	case core.EventToolCall:
		return a.adaptToolCall(e)
	case core.EventToolActivity:
		if err := validateAgyToolActivity(e); err != nil {
			return core.Event{}, err
		}
		return e, nil
	case core.EventToolExecStart, core.EventToolExecEnd:
		return core.Event{}, errInvalidAgyStream
	case core.EventDone:
		if e.Tool != nil || e.ToolResponse != nil {
			return core.Event{}, errInvalidAgyStream
		}
		if err := a.validateTextOnlyDone(e); err != nil {
			return core.Event{}, err
		}
		a.sawDone = true
		return e, nil
	default:
		if e.Tool != nil || e.ToolResponse != nil {
			return core.Event{}, errInvalidAgyStream
		}
		return e, nil
	}
}

func (a *agyStreamAdapter) adaptToolCall(e core.Event) (core.Event, error) {
	if a.yielded {
		return core.Event{}, errInvalidAgyStream
	}
	if e.ToolContext != nil && e.ToolContext.Err() != nil {
		return core.Event{}, e.ToolContext.Err()
	}

	t := e.Tool
	if e.ToolInline || e.ToolResponse == nil || t == nil || t.InvalidArguments != nil ||
		t.Namespace != "" || t.ChildName != "" {
		return core.Event{}, errInvalidAgyStream
	}
	if !agyValidString(t.ID) || !agyValidString(e.ToolCallID) {
		return core.Event{}, errInvalidAgyStream
	}
	if e.ToolCallID != "" && t.ID != "" && e.ToolCallID != t.ID {
		return core.Event{}, errInvalidAgyStream
	}

	name := t.Name
	if !agyValidIdentifier(name) || (e.ToolName != "" && e.ToolName != name) {
		return core.Event{}, errInvalidAgyStream
	}
	if !a.allowsTool(name) {
		return core.Event{}, errInvalidAgyStream
	}

	args, ok := normalizeAgyToolArgs(t.Arguments)
	if !ok {
		return core.Event{}, errInvalidAgyStream
	}

	id := a.nextToolCallID()
	a.yielded = true
	a.toolCtx = e.ToolContext
	a.state = agyStreamEmitDone
	// Never write to or close e.ToolResponse: leave agyacp/bridge.go blocked
	// until the caller cancels the turn context and closes the stream/provider.
	return core.Event{
		Type:       core.EventToolCall,
		ToolCallID: id,
		ToolName:   name,
		Tool: &core.ToolCall{
			ID:        id,
			Name:      name,
			Arguments: args,
		},
	}, nil
}

func (a *agyStreamAdapter) allowsTool(name string) bool {
	if name == "read_spill" || !a.registered[name] {
		return false
	}
	switch a.toolChoice.Mode {
	case "", core.ToolChoiceAuto, core.ToolChoiceRequired:
		return true
	case core.ToolChoiceName:
		return name == a.toolChoice.Name
	case core.ToolChoiceNone:
		return false
	default:
		return false
	}
}

func (a *agyStreamAdapter) validateTextOnlyDone(e core.Event) error {
	if a.yielded {
		return nil
	}
	if a.toolChoice.Mode != core.ToolChoiceRequired && a.toolChoice.Mode != core.ToolChoiceName {
		return nil
	}
	reason := normalizeAgyTerminationReason(e.TerminationReason)
	switch reason {
	case "length", "model_length", "max_length", "max_tokens", "max_output_tokens", "max_completion_tokens",
		"incomplete", "truncated", "pause_turn",
		"failed", "error", "cancelled", "canceled", "malformed_function_call", "unexpected_tool_call",
		"tool_calls", "tool_use", "function_call",
		"content_filter", "refusal", "safety", "recitation", "blocklist", "prohibited_content", "spii":
		return nil
	default:
		return errInvalidAgyStream
	}
}

func (a *agyStreamAdapter) nextToolCallID() string {
	gen := a.newID
	if gen == nil {
		gen = core.NewSyntheticToolCallID
	}
	for {
		id := gen()
		if agyValidIdentifier(id) && !a.usedIDs[id] {
			a.usedIDs[id] = true
			return id
		}
	}
}

func validateAgyToolActivity(e core.Event) error {
	if e.Tool != nil || e.ToolResponse != nil || e.ToolActivity == nil {
		return errInvalidAgyStream
	}
	status := strings.ToLower(strings.TrimSpace(e.ToolActivity.Status))
	if e.ToolActivity.Name == "read_spill" {
		switch status {
		case core.ToolActivityCompleted, core.ToolActivityFailed, "cancelled", "canceled":
			return nil
		default:
			return errInvalidAgyStream
		}
	}
	switch status {
	case core.ToolActivityFailed, "cancelled", "canceled":
		return nil
	default:
		return errInvalidAgyStream
	}
}

func normalizeAgyToolArgs(raw json.RawMessage) (json.RawMessage, bool) {
	if !utf8.Valid(raw) || bytes.IndexByte(raw, 0) != -1 {
		return nil, false
	}
	trimmed := bytes.TrimSpace(raw)
	if len(trimmed) == 0 || bytes.Equal(trimmed, []byte("null")) {
		return json.RawMessage(`{}`), true
	}
	if trimmed[0] != '{' || !json.Valid(trimmed) {
		return nil, false
	}
	return append(json.RawMessage(nil), trimmed...), true
}

func normalizeAgyTerminationReason(raw string) string {
	reason := strings.ToLower(strings.TrimSpace(raw))
	reason = strings.NewReplacer("-", "_", " ", "_").Replace(reason)
	reason = strings.TrimPrefix(strings.TrimPrefix(reason, "response."), "finish_reason_")
	return reason
}

func agyValidString(s string) bool {
	return utf8.ValidString(s) && strings.IndexByte(s, 0) == -1
}

func agyValidIdentifier(s string) bool {
	return sdkRequestIdentifier(s) && utf8.ValidString(s)
}
