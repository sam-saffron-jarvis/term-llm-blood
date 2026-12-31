package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"strings"
	"sync/atomic"
	"testing"
	"time"

	"github.com/term-llm/term-llm/internal/llm/core"
)

type agyTestStream struct {
	events   []core.Event
	recvErr  error
	recvs    int
	closed   bool
	onRecv   func(index int) (core.Event, error, bool)
	blockEOF chan struct{}
}

func (s *agyTestStream) Close() error {
	s.closed = true
	return nil
}

func (s *agyTestStream) Recv() (core.Event, error) {
	idx := s.recvs
	s.recvs++
	if s.onRecv != nil {
		if ev, err, handled := s.onRecv(idx); handled {
			return ev, err
		}
	}
	if len(s.events) == 0 {
		if s.blockEOF != nil {
			<-s.blockEOF
		}
		if s.recvErr != nil {
			return core.Event{}, s.recvErr
		}
		return core.Event{}, io.EOF
	}
	ev := s.events[0]
	s.events = s.events[1:]
	return ev, nil
}

type sseChunk struct {
	Object  string `json:"object"`
	Choices []struct {
		Index        int     `json:"index"`
		FinishReason *string `json:"finish_reason"`
		Delta        struct {
			Role             string `json:"role"`
			Content          string `json:"content"`
			ReasoningContent string `json:"reasoning_content"`
			ToolCalls        []struct {
				Index    int    `json:"index"`
				ID       string `json:"id"`
				Type     string `json:"type"`
				Function struct {
					Name      string `json:"name"`
					Arguments string `json:"arguments"`
				} `json:"function"`
			} `json:"tool_calls"`
		} `json:"delta"`
	} `json:"choices"`
	Usage map[string]any `json:"usage"`
}

func parseSSEFrames(t *testing.T, raw string) ([]sseChunk, bool) {
	t.Helper()
	var chunks []sseChunk
	done := false
	for _, part := range strings.Split(raw, "\n\n") {
		if part == "" {
			continue
		}
		if !strings.HasPrefix(part, "data: ") {
			t.Fatalf("unexpected SSE frame %q", part)
		}
		payload := strings.TrimPrefix(part, "data: ")
		if payload == "[DONE]" {
			if done {
				t.Fatalf("duplicate [DONE] marker in %q", raw)
			}
			done = true
			continue
		}
		if done {
			t.Fatalf("frame after [DONE]: %q", payload)
		}
		var c sseChunk
		if err := json.Unmarshal([]byte(payload), &c); err != nil {
			t.Fatalf("invalid SSE JSON %q: %v", payload, err)
		}
		chunks = append(chunks, c)
	}
	return chunks, done
}

func assertResponseUntouched(t *testing.T, ch chan core.ToolExecutionResponse) {
	t.Helper()
	select {
	case resp, ok := <-ch:
		if !ok {
			t.Fatal("ToolResponse channel was closed (would trigger fake tool success in agyacp/bridge.go)")
		}
		t.Fatalf("unexpected write to ToolResponse channel: %+v", resp)
	default:
	}
}

func agyToolsRequest(names ...string) core.Request {
	tools := make([]core.ToolSpec, 0, len(names))
	for _, name := range names {
		tools = append(tools, core.ToolSpec{
			Name:   name,
			Schema: map[string]any{"type": "object"},
		})
	}
	return core.Request{
		Model:      "gemini-4-neon-high",
		Tools:      tools,
		ToolChoice: core.ToolChoice{Mode: core.ToolChoiceAuto},
	}
}

func TestWriteAgyStreamNormalTextReasoningUsageAndMetadata(t *testing.T) {
	s := &agyTestStream{
		events: []core.Event{
			{Type: core.EventPhase, Text: "starting"},
			{Type: core.EventContextUsage, Context: &core.ContextUsage{UsedTokens: 120, Window: 1048576}},
			{Type: core.EventHeartbeat},
			{Type: core.EventReasoningDelta, Text: "encrypted-opaque", ReasoningKind: core.ReasoningKindEncrypted},
			{Type: core.EventReasoningDelta, Text: "thinking...", ReasoningKind: core.ReasoningKindRaw},
			{Type: core.EventTextDelta, Text: "hello "},
			{Type: core.EventTextDelta, Text: "world"},
			{Type: core.EventUsage, Use: &core.Usage{InputTokens: 100, CachedInputTokens: 25, OutputTokens: 15, ReasoningTokens: 5}},
			{Type: core.EventDone, TerminationReason: "end_turn", HasFinalAnswer: true},
		},
	}
	var out bytes.Buffer
	if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err != nil {
		t.Fatalf("writeAgyStream failed: %v", err)
	}
	if s.closed {
		t.Fatal("writeAgyStream must not close stream; lifecycle owns cleanup")
	}

	chunks, done := parseSSEFrames(t, out.String())
	if !done {
		t.Fatal("missing [DONE]")
	}
	if len(chunks) != 4 {
		t.Fatalf("got %d chunks, want 4: %s", len(chunks), out.String())
	}
	if chunks[0].Choices[0].Delta.Role != "assistant" || chunks[0].Choices[0].Delta.ReasoningContent != "thinking..." {
		t.Fatalf("chunk 0 = %+v", chunks[0])
	}
	if chunks[1].Choices[0].Delta.Content != "hello " || chunks[2].Choices[0].Delta.Content != "world" {
		t.Fatalf("text chunks = %+v, %+v", chunks[1], chunks[2])
	}
	final := chunks[3]
	if final.Choices[0].FinishReason == nil || *final.Choices[0].FinishReason != "stop" {
		t.Fatalf("finish_reason = %v, want stop", final.Choices[0].FinishReason)
	}
	if final.Usage["prompt_tokens"] != float64(125) || final.Usage["completion_tokens"] != float64(15) || final.Usage["total_tokens"] != float64(140) {
		t.Fatalf("unexpected usage: %+v", final.Usage)
	}
	if strings.Contains(out.String(), "encrypted-opaque") || strings.Contains(out.String(), "starting") {
		t.Fatalf("private metadata leaked into SSE: %s", out.String())
	}
}

func TestWriteAgyStreamYieldsFirstValidatedInlineProposalOnly(t *testing.T) {
	resp1 := make(chan core.ToolExecutionResponse, 1)
	resp2 := make(chan core.ToolExecutionResponse, 1)
	toolCtx, cancelTool := context.WithCancel(context.Background())
	defer cancelTool()

	s := &agyTestStream{
		events: []core.Event{
			{Type: core.EventReasoningDelta, Text: "need file", ReasoningKind: core.ReasoningKindRaw},
			{Type: core.EventTextDelta, Text: "Checking file."},
			{
				Type:         core.EventToolCall,
				ToolCallID:   "acp-1",
				ToolName:     "read_file",
				Tool:         &core.ToolCall{ID: "acp-1", Name: "read_file", Arguments: json.RawMessage(` {"path":"main.go"} `)},
				ToolResponse: resp1,
				ToolContext:  toolCtx,
			},
			// Second queued proposal must NEVER be read or yielded.
			{
				Type:         core.EventToolCall,
				ToolCallID:   "acp-2",
				ToolName:     "write_file",
				Tool:         &core.ToolCall{ID: "acp-2", Name: "write_file", Arguments: json.RawMessage(`{"path":"x"}`)},
				ToolResponse: resp2,
				ToolContext:  toolCtx,
			},
		},
	}

	var out bytes.Buffer
	err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file", "write_file"))
	if err != nil {
		t.Fatalf("writeAgyStream failed: %v", err)
	}
	if s.closed {
		t.Fatal("writeAgyStream must not close underlying stream")
	}
	if s.recvs != 3 {
		t.Fatalf("underlying Recv called %d times, want 3 (must stop immediately after first proposal)", s.recvs)
	}
	assertResponseUntouched(t, resp1)
	assertResponseUntouched(t, resp2)

	chunks, done := parseSSEFrames(t, out.String())
	if !done {
		t.Fatal("missing [DONE]")
	}
	if len(chunks) != 3 {
		t.Fatalf("got %d chunks, want 3: %s", len(chunks), out.String())
	}
	if chunks[0].Choices[0].Delta.Role != "assistant" || chunks[0].Choices[0].Delta.ReasoningContent != "need file" {
		t.Fatalf("chunk 0 = %+v", chunks[0])
	}
	if chunks[1].Choices[0].Delta.Content != "Checking file." {
		t.Fatalf("chunk 1 = %+v", chunks[1])
	}
	final := chunks[2]
	if final.Choices[0].FinishReason == nil || *final.Choices[0].FinishReason != "tool_calls" {
		t.Fatalf("finish_reason = %v, want tool_calls", final.Choices[0].FinishReason)
	}
	calls := final.Choices[0].Delta.ToolCalls
	if len(calls) != 1 {
		t.Fatalf("got %d tool_calls, want 1", len(calls))
	}
	if calls[0].Index != 0 || calls[0].Type != "function" || calls[0].Function.Name != "read_file" ||
		calls[0].Function.Arguments != `{"path":"main.go"}` || !sdkRequestIdentifier(calls[0].ID) {
		t.Fatalf("unexpected tool call: %+v", calls[0])
	}
}

func TestWriteAgyStreamToolCallWithoutPrecedingTextSetsAssistantRole(t *testing.T) {
	resp := make(chan core.ToolExecutionResponse, 1)
	s := &agyTestStream{
		events: []core.Event{{
			Type:         core.EventToolCall,
			ToolCallID:   "acp-0",
			ToolName:     "read_file",
			Tool:         &core.ToolCall{ID: "acp-0", Name: "read_file", Arguments: json.RawMessage(`{"path":"a.go"}`)},
			ToolResponse: resp,
		}},
		// Verify we never read past the first proposal even if stream would block forever.
		blockEOF: make(chan struct{}),
	}
	var out bytes.Buffer
	if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err != nil {
		t.Fatalf("writeAgyStream failed: %v", err)
	}
	assertResponseUntouched(t, resp)

	chunks, done := parseSSEFrames(t, out.String())
	if !done || len(chunks) != 1 {
		t.Fatalf("chunks=%d done=%v raw=%s", len(chunks), done, out.String())
	}
	if chunks[0].Choices[0].Delta.Role != "assistant" {
		t.Fatalf("missing assistant role on single tool_call chunk: %+v", chunks[0])
	}
	if len(chunks[0].Choices[0].Delta.ToolCalls) != 1 {
		t.Fatalf("missing tool call: %+v", chunks[0])
	}
}

func TestWriteAgyStreamNormalizesEmptyAndNullArgsRejectsMalformed(t *testing.T) {
	for _, tc := range []struct {
		name string
		raw  json.RawMessage
		want string
	}{
		{"nil", nil, `{}`},
		{"empty", json.RawMessage(``), `{}`},
		{"whitespace", json.RawMessage(" \n\t "), `{}`},
		{"null", json.RawMessage(`null`), `{}`},
		{"padded-null", json.RawMessage(" null "), `{}`},
		{"empty-object", json.RawMessage(`{}`), `{}`},
		{"object", json.RawMessage(` {"a":1} `), `{"a":1}`},
	} {
		t.Run("valid_"+tc.name, func(t *testing.T) {
			resp := make(chan core.ToolExecutionResponse, 1)
			s := &agyTestStream{
				events: []core.Event{{
					Type:         core.EventToolCall,
					ToolCallID:   "acp-1",
					ToolName:     "status",
					Tool:         &core.ToolCall{ID: "acp-1", Name: "status", Arguments: tc.raw},
					ToolResponse: resp,
				}},
			}
			var out bytes.Buffer
			if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("status")); err != nil {
				t.Fatalf("writeAgyStream(%s) failed: %v", tc.name, err)
			}
			assertResponseUntouched(t, resp)
			chunks, done := parseSSEFrames(t, out.String())
			if !done || len(chunks) != 1 || len(chunks[0].Choices[0].Delta.ToolCalls) != 1 {
				t.Fatalf("unexpected SSE: %s", out.String())
			}
			got := chunks[0].Choices[0].Delta.ToolCalls[0].Function.Arguments
			if got != tc.want {
				t.Fatalf("arguments = %q, want %q", got, tc.want)
			}
		})
	}

	for _, tc := range []struct {
		name string
		call *core.ToolCall
	}{
		{"array", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`[]`)}},
		{"string", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`"ok"`)}},
		{"number", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`42`)}},
		{"bool", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`true`)}},
		{"truncated", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`{"a":`)}},
		{"trailing", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`{}{}`)}},
		{"invalid-utf8", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage("{\"a\":\"\xff\"}")}},
		{"nul-byte", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage("{\"a\":\"\x00\"}")}},
		{"invalid-args-diag", &core.ToolCall{ID: "1", Name: "status", Arguments: json.RawMessage(`{}`), InvalidArguments: &core.InvalidToolArguments{ParseError: "bad"}}},
	} {
		t.Run("reject_"+tc.name, func(t *testing.T) {
			resp := make(chan core.ToolExecutionResponse, 1)
			s := &agyTestStream{
				events: []core.Event{{
					Type:         core.EventToolCall,
					ToolCallID:   tc.call.ID,
					ToolName:     tc.call.Name,
					Tool:         tc.call,
					ToolResponse: resp,
				}},
			}
			var out bytes.Buffer
			if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("status")); err == nil {
				t.Fatalf("expected rejection for %s, got output: %s", tc.name, out.String())
			}
			assertResponseUntouched(t, resp)
			if strings.Contains(out.String(), "[DONE]") || strings.Contains(out.String(), "tool_calls") {
				t.Fatalf("rejected call leaked into SSE: %s", out.String())
			}
		})
	}
}

func TestWriteAgyStreamUniqueIDsAcrossTurnsAndReplayRoundTrip(t *testing.T) {
	// Turn 1: fresh isolated ACP emits toolCallId "call-1".
	resp1 := make(chan core.ToolExecutionResponse, 1)
	s1 := &agyTestStream{
		events: []core.Event{{
			Type:         core.EventToolCall,
			ToolCallID:   "call-1",
			ToolName:     "read_file",
			Tool:         &core.ToolCall{ID: "call-1", Name: "read_file", Arguments: json.RawMessage(`{"path":"a.go"}`)},
			ToolResponse: resp1,
		}},
	}
	var out1 bytes.Buffer
	if err := writeAgyStream(context.Background(), &out1, s1, agyToolsRequest("read_file")); err != nil {
		t.Fatalf("turn 1 failed: %v", err)
	}
	chunks1, done1 := parseSSEFrames(t, out1.String())
	if !done1 || len(chunks1) != 1 || len(chunks1[0].Choices[0].Delta.ToolCalls) != 1 {
		t.Fatalf("turn 1 unexpected SSE: %s", out1.String())
	}
	call1 := chunks1[0].Choices[0].Delta.ToolCalls[0]

	// Blood replays turn 1 assistant call + tool receipt via makeRequest.
	body2, err := json.Marshal(map[string]any{
		"model": "gemini-4-neon-high",
		"tools": []map[string]any{{
			"type": "function",
			"function": map[string]any{
				"name":       "read_file",
				"parameters": map[string]any{"type": "object"},
			},
		}},
		"messages": []map[string]any{
			{"role": "user", "content": "read a.go then b.go"},
			{
				"role":    "assistant",
				"content": nil,
				"tool_calls": []map[string]any{{
					"id":   call1.ID,
					"type": "function",
					"function": map[string]any{
						"name":      call1.Function.Name,
						"arguments": call1.Function.Arguments,
					},
				}},
			},
			{"role": "tool", "tool_call_id": call1.ID, "name": "read_file", "content": "package a"},
		},
	})
	if err != nil {
		t.Fatal(err)
	}
	req2, err := makeRequest(body2)
	if err != nil {
		t.Fatalf("makeRequest rejected replayed turn 1 tool call ID %q: %v", call1.ID, err)
	}

	// Turn 2: fresh isolated ACP AGAIN reuses toolCallId "call-1".
	resp2 := make(chan core.ToolExecutionResponse, 1)
	s2 := &agyTestStream{
		events: []core.Event{{
			Type:         core.EventToolCall,
			ToolCallID:   "call-1",
			ToolName:     "read_file",
			Tool:         &core.ToolCall{ID: "call-1", Name: "read_file", Arguments: json.RawMessage(`{"path":"b.go"}`)},
			ToolResponse: resp2,
		}},
	}
	var out2 bytes.Buffer
	if err := writeAgyStream(context.Background(), &out2, s2, req2); err != nil {
		t.Fatalf("turn 2 failed: %v", err)
	}
	chunks2, done2 := parseSSEFrames(t, out2.String())
	if !done2 || len(chunks2) != 1 || len(chunks2[0].Choices[0].Delta.ToolCalls) != 1 {
		t.Fatalf("turn 2 unexpected SSE: %s", out2.String())
	}
	call2 := chunks2[0].Choices[0].Delta.ToolCalls[0]
	if call2.ID == call1.ID || !sdkRequestIdentifier(call2.ID) {
		t.Fatalf("turn 2 ID collided or invalid: turn1=%q turn2=%q", call1.ID, call2.ID)
	}
}

func TestAgyStreamAdapterSkipsHistoricalIDCollisionAndBlankID(t *testing.T) {
	req := agyToolsRequest("read_file")
	req.Messages = []core.Message{
		{
			Role: core.RoleAssistant,
			Parts: []core.Part{{
				Type:     core.PartToolCall,
				ToolCall: &core.ToolCall{ID: "call_existing", Name: "read_file", Arguments: json.RawMessage(`{}`)},
			}},
		},
		core.ToolResultMessage("call_existing", "read_file", "ok", nil),
	}
	resp := make(chan core.ToolExecutionResponse, 1)
	s := &agyTestStream{
		events: []core.Event{{
			Type:         core.EventToolCall,
			Tool:         &core.ToolCall{ID: "", Name: "read_file", Arguments: json.RawMessage(`{}`)},
			ToolResponse: resp,
		}},
	}
	adapter, err := newAgyStreamAdapter(context.Background(), s, req)
	if err != nil {
		t.Fatal(err)
	}
	seq := []string{"call_existing", " invalid ", "call_fresh_unique"}
	idx := 0
	adapter.newID = func() string {
		id := seq[idx]
		idx++
		return id
	}

	var out bytes.Buffer
	if err := writeStream(context.Background(), &out, adapter, false); err != nil {
		t.Fatalf("writeStream failed: %v", err)
	}
	chunks, done := parseSSEFrames(t, out.String())
	if !done || len(chunks) != 1 || chunks[0].Choices[0].Delta.ToolCalls[0].ID != "call_fresh_unique" {
		t.Fatalf("unexpected output: %s", out.String())
	}
}

func TestWriteAgyStreamValidationAndToolChoiceEnforcement(t *testing.T) {
	t.Run("reject_unregistered_tool", func(t *testing.T) {
		resp := make(chan core.ToolExecutionResponse, 1)
		s := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "shell",
			Tool: &core.ToolCall{ID: "1", Name: "shell", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}}
		var out bytes.Buffer
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err == nil {
			t.Fatal("expected error for unregistered tool")
		}
		assertResponseUntouched(t, resp)
	})

	t.Run("reject_read_spill_tool_call_and_registration", func(t *testing.T) {
		resp := make(chan core.ToolExecutionResponse, 1)
		s := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_spill",
			Tool: &core.ToolCall{ID: "1", Name: "read_spill", Arguments: json.RawMessage(`{"id":"a","offset":0}`)}, ToolResponse: resp,
		}}}
		var out bytes.Buffer
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err == nil {
			t.Fatal("expected error for read_spill tool call")
		}
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_spill")); err == nil {
			t.Fatal("expected error when read_spill is in req.Tools")
		}
		assertResponseUntouched(t, resp)
	})

	t.Run("tool_choice_none_forbids_calls_allows_text", func(t *testing.T) {
		req := agyToolsRequest("read_file")
		req.ToolChoice = core.ToolChoice{Mode: core.ToolChoiceNone}

		resp := make(chan core.ToolExecutionResponse, 1)
		sCall := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}}
		if err := writeAgyStream(context.Background(), io.Discard, sCall, req); err == nil {
			t.Fatal("expected error when tool_choice is none")
		}
		assertResponseUntouched(t, resp)

		sText := &agyTestStream{events: []core.Event{
			{Type: core.EventTextDelta, Text: "answer"},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}}
		if err := writeAgyStream(context.Background(), io.Discard, sText, req); err != nil {
			t.Fatalf("text-only turn should succeed with tool_choice=none: %v", err)
		}
	})

	t.Run("tool_choice_name_enforces_exact_tool_and_rejects_text_only", func(t *testing.T) {
		req := agyToolsRequest("read_file", "grep")
		req.ToolChoice = core.ToolChoice{Mode: core.ToolChoiceName, Name: "grep"}

		// Wrong tool rejected
		respWrong := make(chan core.ToolExecutionResponse, 1)
		sWrong := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: respWrong,
		}}}
		if err := writeAgyStream(context.Background(), io.Discard, sWrong, req); err == nil {
			t.Fatal("expected error for wrong tool under tool_choice=name")
		}
		assertResponseUntouched(t, respWrong)

		// Text-only end_turn rejected
		sText := &agyTestStream{events: []core.Event{
			{Type: core.EventTextDelta, Text: "no tool"},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}}
		if err := writeAgyStream(context.Background(), io.Discard, sText, req); err == nil {
			t.Fatal("expected error for text-only end_turn under tool_choice=name")
		}

		// Safety refusal allowed as content_filter
		sRefusal := &agyTestStream{events: []core.Event{
			{Type: core.EventTextDelta, Text: "cannot comply"},
			{Type: core.EventDone, TerminationReason: "refusal"},
		}}
		var refusalOut bytes.Buffer
		if err := writeAgyStream(context.Background(), &refusalOut, sRefusal, req); err != nil {
			t.Fatalf("safety refusal should produce content_filter: %v", err)
		}
		chunks, done := parseSSEFrames(t, refusalOut.String())
		if !done || chunks[len(chunks)-1].Choices[0].FinishReason == nil || *chunks[len(chunks)-1].Choices[0].FinishReason != "content_filter" {
			t.Fatalf("unexpected refusal output: %s", refusalOut.String())
		}

		// Matching tool succeeds
		respOK := make(chan core.ToolExecutionResponse, 1)
		sOK := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "grep",
			Tool: &core.ToolCall{ID: "1", Name: "grep", Arguments: json.RawMessage(`{"pattern":"foo"}`)}, ToolResponse: respOK,
		}}}
		if err := writeAgyStream(context.Background(), io.Discard, sOK, req); err != nil {
			t.Fatalf("matching named tool failed: %v", err)
		}
		assertResponseUntouched(t, respOK)
	})

	t.Run("tool_choice_required_rejects_text_only_accepts_registered_tool", func(t *testing.T) {
		req := agyToolsRequest("read_file")
		req.ToolChoice = core.ToolChoice{Mode: core.ToolChoiceRequired}

		sText := &agyTestStream{events: []core.Event{
			{Type: core.EventTextDelta, Text: "plain text"},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}}
		if err := writeAgyStream(context.Background(), io.Discard, sText, req); err == nil {
			t.Fatal("expected error for text-only end_turn under tool_choice=required")
		}

		resp := make(chan core.ToolExecutionResponse, 1)
		sCall := &agyTestStream{events: []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}}
		if err := writeAgyStream(context.Background(), io.Discard, sCall, req); err != nil {
			t.Fatalf("registered tool under tool_choice=required failed: %v", err)
		}
		assertResponseUntouched(t, resp)
	})

	t.Run("reject_invalid_request_configs", func(t *testing.T) {
		s := &agyTestStream{}
		for _, req := range []core.Request{
			{ToolChoice: core.ToolChoice{Mode: core.ToolChoiceRequired}},
			{Tools: []core.ToolSpec{{Name: "a"}}, ToolChoice: core.ToolChoice{Mode: core.ToolChoiceName, Name: "b"}},
			{Tools: []core.ToolSpec{{Name: "a"}, {Name: "a"}}},
			{ToolChoice: core.ToolChoice{Mode: core.ToolChoiceMode("bogus")}},
		} {
			if err := writeAgyStream(context.Background(), io.Discard, s, req); err == nil {
				t.Fatalf("expected invalid request error for %+v", req)
			}
		}
	})
}

func TestWriteAgyStreamRejectsMalformedProposalShapesAndExecEvents(t *testing.T) {
	req := agyToolsRequest("read_file")
	resp := make(chan core.ToolExecutionResponse, 1)
	cases := []struct {
		name   string
		events []core.Event
	}{
		{"missing_tool_response", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)},
		}}},
		{"tool_inline_set", []core.Event{{
			Type: core.EventToolCall, ToolInline: true, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}},
		{"nil_tool", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file", ToolResponse: resp,
		}}},
		{"mismatched_tool_name", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "other",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}},
		{"mismatched_call_id", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "2", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}},
		{"nul_in_id", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "a\x00b", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "a\x00b", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}},
		{"native_namespace", []core.Event{{
			Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
			Tool: &core.ToolCall{ID: "1", Name: "read_file", Namespace: "native", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
		}}},
		{"tool_exec_start", []core.Event{
			{Type: core.EventToolExecStart, ToolName: "read_file"},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}},
		{"tool_exec_end", []core.Event{
			{Type: core.EventToolExecEnd, ToolName: "read_file", ToolSuccess: true},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}},
		{"text_delta_carrying_tool", []core.Event{
			{Type: core.EventTextDelta, Text: "hi", Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		}},
		{"tool_call_after_done", []core.Event{
			{Type: core.EventDone, TerminationReason: "end_turn"},
			{
				Type: core.EventToolCall, ToolCallID: "1", ToolName: "read_file",
				Tool: &core.ToolCall{ID: "1", Name: "read_file", Arguments: json.RawMessage(`{}`)}, ToolResponse: resp,
			},
		}},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			s := &agyTestStream{events: tc.events}
			var out bytes.Buffer
			if err := writeAgyStream(context.Background(), &out, s, req); err == nil {
				t.Fatalf("expected error for %s, got output: %s", tc.name, out.String())
			}
			assertResponseUntouched(t, resp)
			if strings.Contains(out.String(), "[DONE]") || strings.Contains(out.String(), "tool_calls") {
				t.Fatalf("%s leaked terminal/tool frame: %s", tc.name, out.String())
			}
		})
	}
}

func TestWriteAgyStreamNativeToolActivitiesNeverForwardedAndFailClosedOnCompletion(t *testing.T) {
	// read_spill (completed/failed) and denied native activities (cancelled/failed)
	// are ignored and never forwarded as actual tool calls.
	sAllowed := &agyTestStream{
		events: []core.Event{
			{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "sp1", Name: "read_spill", Status: core.ToolActivityCompleted}},
			{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "sp2", Name: "read_spill", Status: core.ToolActivityFailed}},
			{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "n1", Name: "bash", Status: "cancelled"}},
			{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "n2", Name: "manage_task", Status: core.ToolActivityFailed}},
			{Type: core.EventTextDelta, Text: "done"},
			{Type: core.EventDone, TerminationReason: "end_turn"},
		},
	}
	var out bytes.Buffer
	if err := writeAgyStream(context.Background(), &out, sAllowed, agyToolsRequest("read_file")); err != nil {
		t.Fatalf("expected allowed display-only activities to succeed: %v", err)
	}
	if strings.Contains(out.String(), "read_spill") || strings.Contains(out.String(), "bash") ||
		strings.Contains(out.String(), "manage_task") || strings.Contains(out.String(), "tool_calls") {
		t.Fatalf("tool activity leaked into SSE: %s", out.String())
	}

	// Non-read_spill completed/in_progress/malformed native activity MUST fail closed.
	for _, tc := range []struct {
		name string
		ev   core.Event
	}{
		{"native_completed", core.Event{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "n3", Name: "bash", Status: core.ToolActivityCompleted}}},
		{"manage_task_completed", core.Event{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "n4", Name: "manage_task", Status: core.ToolActivityCompleted}}},
		{"native_in_progress", core.Event{Type: core.EventToolActivity, ToolActivity: &core.ToolActivity{ID: "n5", Name: "read_file", Status: "in_progress"}}},
		{"nil_activity", core.Event{Type: core.EventToolActivity}},
		{"activity_with_tool", core.Event{
			Type:         core.EventToolActivity,
			ToolActivity: &core.ToolActivity{ID: "n6", Name: "bash", Status: "cancelled"},
			Tool:         &core.ToolCall{ID: "n6", Name: "read_file", Arguments: json.RawMessage(`{}`)},
		}},
	} {
		t.Run(tc.name, func(t *testing.T) {
			s := &agyTestStream{events: []core.Event{tc.ev, {Type: core.EventDone, TerminationReason: "end_turn"}}}
			var buf bytes.Buffer
			if err := writeAgyStream(context.Background(), &buf, s, agyToolsRequest("read_file")); err == nil {
				t.Fatalf("expected fail-closed error for %s, got: %s", tc.name, buf.String())
			}
		})
	}
}

func TestWriteAgyStreamCancellationAndErrors(t *testing.T) {
	t.Run("turn_ctx_already_cancelled", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		cancel()
		s := &agyTestStream{events: []core.Event{{Type: core.EventTextDelta, Text: "hi"}, {Type: core.EventDone}}}
		err := writeAgyStream(ctx, io.Discard, s, core.Request{})
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("err = %v, want context.Canceled", err)
		}
		if s.recvs != 0 {
			t.Fatalf("Recv called %d times on cancelled ctx", s.recvs)
		}
	})

	t.Run("turn_ctx_cancelled_mid_stream", func(t *testing.T) {
		ctx, cancel := context.WithCancel(context.Background())
		s := &agyTestStream{
			onRecv: func(idx int) (core.Event, error, bool) {
				if idx == 0 {
					return core.Event{Type: core.EventTextDelta, Text: "partial"}, nil, true
				}
				cancel()
				return core.Event{}, context.Canceled, true
			},
		}
		var out bytes.Buffer
		err := writeAgyStream(ctx, &out, s, core.Request{})
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("err = %v, want context.Canceled", err)
		}
		if strings.Contains(out.String(), "[DONE]") {
			t.Fatalf("cancelled turn emitted [DONE]: %s", out.String())
		}
	})

	t.Run("proposal_tool_context_already_cancelled", func(t *testing.T) {
		toolCtx, cancel := context.WithCancel(context.Background())
		cancel()
		resp := make(chan core.ToolExecutionResponse, 1)
		s := &agyTestStream{events: []core.Event{{
			Type:         core.EventToolCall,
			ToolCallID:   "acp-1",
			ToolName:     "read_file",
			Tool:         &core.ToolCall{ID: "acp-1", Name: "read_file", Arguments: json.RawMessage(`{}`)},
			ToolResponse: resp,
			ToolContext:  toolCtx,
		}}}
		var out bytes.Buffer
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err == nil {
			t.Fatal("expected error for cancelled proposal ToolContext")
		}
		assertResponseUntouched(t, resp)
		if strings.Contains(out.String(), "[DONE]") || strings.Contains(out.String(), "tool_calls") {
			t.Fatalf("cancelled proposal leaked into SSE: %s", out.String())
		}
	})

	t.Run("event_error_and_cancelled_done_and_truncated", func(t *testing.T) {
		for _, tc := range []struct {
			name   string
			events []core.Event
			err    error
		}{
			{"event_error", []core.Event{{Type: core.EventError, Err: errors.New("boom")}}, nil},
			{"recv_error", nil, errors.New("transport broken")},
			{"done_cancelled", []core.Event{{Type: core.EventDone, TerminationReason: "cancelled"}}, nil},
			{"done_max_tokens", []core.Event{{Type: core.EventDone, TerminationReason: "max_tokens"}}, nil},
			{"premature_eof", []core.Event{{Type: core.EventTextDelta, Text: "cut off"}}, nil},
		} {
			t.Run(tc.name, func(t *testing.T) {
				s := &agyTestStream{events: tc.events, recvErr: tc.err}
				var out bytes.Buffer
				if err := writeAgyStream(context.Background(), &out, s, core.Request{}); err == nil {
					t.Fatalf("expected error for %s", tc.name)
				}
				if strings.Contains(out.String(), "[DONE]") {
					t.Fatalf("%s emitted [DONE]: %s", tc.name, out.String())
				}
			})
		}
	})

	t.Run("nil_guards", func(t *testing.T) {
		s := &agyTestStream{}
		if err := writeAgyStream(nil, io.Discard, s, core.Request{}); err == nil {
			t.Fatal("expected error for nil ctx")
		}
		if err := writeAgyStream(context.Background(), nil, s, core.Request{}); err == nil {
			t.Fatal("expected error for nil writer")
		}
		if err := writeAgyStream(context.Background(), io.Discard, nil, core.Request{}); err == nil {
			t.Fatal("expected error for nil stream")
		}
	})
}

func TestWriteAgyStreamBridgeNoExecutionLifecycleHandoff(t *testing.T) {
	// Simulate agyacp/bridge.go's executeTool goroutine: sends an inline
	// EventToolCall and blocks waiting on <-response or <-turnCtx.Done().
	turnCtx, cancelTurn := context.WithCancel(context.Background())
	defer cancelTurn()

	eventsCh := make(chan core.Event, 1)
	var gotFakeResponse atomic.Bool
	bridgeDone := make(chan error, 1)

	go func() {
		response := make(chan core.ToolExecutionResponse, 1)
		callCtx, callCancel := context.WithCancel(turnCtx)
		defer callCancel()

		eventsCh <- core.Event{
			Type:         core.EventToolCall,
			ToolCallID:   "acp-live-1",
			ToolName:     "read_file",
			Tool:         &core.ToolCall{ID: "acp-live-1", Name: "read_file", Arguments: json.RawMessage(`{"path":"README.md"}`)},
			ToolResponse: response,
			ToolContext:  callCtx,
		}
		select {
		case <-response:
			gotFakeResponse.Store(true)
			bridgeDone <- errors.New("unexpected tool response")
		case <-turnCtx.Done():
			bridgeDone <- turnCtx.Err()
		}
	}()

	s := &agyTestStream{
		onRecv: func(int) (core.Event, error, bool) {
			select {
			case ev := <-eventsCh:
				return ev, nil, true
			case <-turnCtx.Done():
				return core.Event{}, turnCtx.Err(), true
			}
		},
	}

	var out bytes.Buffer
	if err := writeAgyStream(turnCtx, &out, s, agyToolsRequest("read_file")); err != nil {
		t.Fatalf("writeAgyStream failed: %v", err)
	}
	if s.closed {
		t.Fatal("writeAgyStream closed stream prematurely")
	}

	// Verify bridge is still blocked waiting for lifecycle cancellation (no fake result!).
	select {
	case err := <-bridgeDone:
		t.Fatalf("bridge unblocked before lifecycle cancel: %v (fakeResponse=%v)", err, gotFakeResponse.Load())
	case <-time.After(20 * time.Millisecond):
	}

	// Lifecycle cancels turn context and closes stream after writeAgyStream returns.
	cancelTurn()
	_ = s.Close()

	select {
	case err := <-bridgeDone:
		if !errors.Is(err, context.Canceled) {
			t.Fatalf("bridge exit err = %v, want context.Canceled", err)
		}
	case <-time.After(time.Second):
		t.Fatal("bridge did not unblock after lifecycle cancel")
	}
	if gotFakeResponse.Load() {
		t.Fatal("bridge received a fake ToolExecutionResponse")
	}

	chunks, done := parseSSEFrames(t, out.String())
	if !done || len(chunks) != 1 || len(chunks[0].Choices[0].Delta.ToolCalls) != 1 {
		t.Fatalf("unexpected SSE output: %s", out.String())
	}
	if chunks[0].Choices[0].Delta.ToolCalls[0].Function.Name != "read_file" ||
		chunks[0].Choices[0].Delta.ToolCalls[0].Function.Arguments != `{"path":"README.md"}` {
		t.Fatalf("unexpected tool call: %+v", chunks[0].Choices[0].Delta.ToolCalls[0])
	}
}

func TestWriteAgyStreamUsageBeforeToolCallAndOversizedAndMidBoundaryCancel(t *testing.T) {
	t.Run("usage_before_inline_proposal_preserved", func(t *testing.T) {
		resp := make(chan core.ToolExecutionResponse, 1)
		s := &agyTestStream{
			events: []core.Event{
				{Type: core.EventUsage, Use: &core.Usage{InputTokens: 40, OutputTokens: 10}},
				{
					Type:         core.EventToolCall,
					ToolCallID:   "acp-u1",
					ToolName:     "read_file",
					Tool:         &core.ToolCall{ID: "acp-u1", Name: "read_file", Arguments: json.RawMessage(`{"path":"x.go"}`)},
					ToolResponse: resp,
				},
			},
		}
		var out bytes.Buffer
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("read_file")); err != nil {
			t.Fatalf("writeAgyStream failed: %v", err)
		}
		assertResponseUntouched(t, resp)
		chunks, done := parseSSEFrames(t, out.String())
		if !done || len(chunks) != 1 {
			t.Fatalf("unexpected SSE: %s", out.String())
		}
		if len(chunks[0].Choices[0].Delta.ToolCalls) != 1 || chunks[0].Usage["total_tokens"] != float64(50) {
			t.Fatalf("expected tool call + usage, got: %+v", chunks[0])
		}
	})

	t.Run("oversized_tool_arguments_rejected", func(t *testing.T) {
		resp := make(chan core.ToolExecutionResponse, 1)
		huge := `{"data":"` + strings.Repeat("a", 4<<20) + `"}`
		s := &agyTestStream{
			events: []core.Event{{
				Type:         core.EventToolCall,
				ToolCallID:   "acp-big",
				ToolName:     "write_file",
				Tool:         &core.ToolCall{ID: "acp-big", Name: "write_file", Arguments: json.RawMessage(huge)},
				ToolResponse: resp,
			}},
		}
		var out bytes.Buffer
		if err := writeAgyStream(context.Background(), &out, s, agyToolsRequest("write_file")); err == nil {
			t.Fatal("expected error for oversized tool arguments")
		}
		assertResponseUntouched(t, resp)
		if strings.Contains(out.String(), "[DONE]") || strings.Contains(out.String(), "tool_calls") {
			t.Fatalf("oversized call leaked into SSE: %s", out.String())
		}
	})

	t.Run("tool_context_cancelled_before_synthetic_done", func(t *testing.T) {
		toolCtx, cancelTool := context.WithCancel(context.Background())
		resp := make(chan core.ToolExecutionResponse, 1)
		s := &agyTestStream{
			events: []core.Event{{
				Type:         core.EventToolCall,
				ToolCallID:   "acp-cancel",
				ToolName:     "read_file",
				Tool:         &core.ToolCall{ID: "acp-cancel", Name: "read_file", Arguments: json.RawMessage(`{"path":"a.go"}`)},
				ToolResponse: resp,
				ToolContext:  toolCtx,
			}},
		}
		adapter, err := newAgyStreamAdapter(context.Background(), s, agyToolsRequest("read_file"))
		if err != nil {
			t.Fatal(err)
		}
		ev, err := adapter.Recv()
		if err != nil || ev.Type != core.EventToolCall {
			t.Fatalf("first Recv = (%+v, %v), want EventToolCall", ev, err)
		}
		cancelTool()
		if _, err := adapter.Recv(); !errors.Is(err, context.Canceled) {
			t.Fatalf("second Recv after toolCtx cancel = %v, want context.Canceled", err)
		}
		assertResponseUntouched(t, resp)
	})
}
