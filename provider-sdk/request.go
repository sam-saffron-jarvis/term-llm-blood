package main

import (
	"bytes"
	"encoding/base64"
	"encoding/json"
	"errors"
	"strings"

	"github.com/term-llm/term-llm/internal/llm/core"
)

type sdkRequestFunction struct {
	Name        string         `json:"name"`
	Description string         `json:"description"`
	Parameters  map[string]any `json:"parameters"`
	Strict      bool           `json:"strict"`
}

type sdkRequestTool struct {
	Type     string             `json:"type"`
	Function sdkRequestFunction `json:"function"`
}

type sdkRequestMessage struct {
	Role       core.Role       `json:"role"`
	Content    json.RawMessage `json:"content"`
	ToolCallID string          `json:"tool_call_id"`
	Name       string          `json:"name"`
	ToolCalls  []struct {
		ID       string `json:"id"`
		Type     string `json:"type"`
		Function struct {
			Name      string `json:"name"`
			Arguments string `json:"arguments"`
		} `json:"function"`
	} `json:"tool_calls"`
}

// makeRequest only translates wire data. Function specs and historical calls
// are model-facing data, not registrations or instructions to run tools.
func makeRequest(body json.RawMessage) (core.Request, error) {
	var chat struct {
		Model               string              `json:"model"`
		Messages            []sdkRequestMessage `json:"messages"`
		Tools               []sdkRequestTool    `json:"tools"`
		ToolChoice          json.RawMessage     `json:"tool_choice"`
		ParallelToolCalls   bool                `json:"parallel_tool_calls"`
		ReasoningEffort     string              `json:"reasoning_effort"`
		MaxTokens           int                 `json:"max_tokens"`
		MaxCompletionTokens *int                `json:"max_completion_tokens"`
		Temperature         *float32            `json:"temperature"`
		TopP                *float32            `json:"top_p"`
	}
	if err := json.Unmarshal(body, &chat); err != nil || len(chat.Messages) == 0 ||
		strings.ContainsRune(chat.Model, 0) || strings.ContainsRune(chat.ReasoningEffort, 0) {
		return core.Request{}, errors.New("invalid chat request")
	}

	req := core.Request{
		Model:                   chat.Model,
		Ephemeral:               true,
		DisableExternalWebFetch: true,
		ParallelToolCalls:       chat.ParallelToolCalls,
		ReasoningEffort:         chat.ReasoningEffort,
		MaxOutputTokens:         chat.MaxTokens,
	}
	if chat.MaxCompletionTokens != nil {
		req.MaxOutputTokens = *chat.MaxCompletionTokens
	}
	if req.MaxOutputTokens < 0 {
		return core.Request{}, errors.New("invalid chat token limit")
	}
	if chat.Temperature != nil {
		req.Temperature, req.TemperatureSet = *chat.Temperature, true
	}
	if chat.TopP != nil {
		req.TopP, req.TopPSet = *chat.TopP, true
	}

	toolNames := make(map[string]bool, len(chat.Tools))
	for _, tool := range chat.Tools {
		f := tool.Function
		if tool.Type != "function" || !sdkRequestIdentifier(f.Name) || toolNames[f.Name] {
			return core.Request{}, errors.New("invalid chat function definition")
		}
		toolNames[f.Name] = true
		req.Tools = append(req.Tools, core.ToolSpec{
			Name: f.Name, Description: f.Description, Schema: f.Parameters, Strict: f.Strict,
		})
	}

	choice, err := sdkRequestChoice(chat.ToolChoice, toolNames)
	if err != nil {
		return core.Request{}, err
	}
	req.ToolChoice = choice

	pending := make(map[string]string)
	req.Messages = make([]core.Message, 0, len(chat.Messages))
	for _, msg := range chat.Messages {
		switch msg.Role {
		case core.RoleSystem, core.RoleDeveloper, core.RoleUser, core.RoleAssistant, core.RoleTool:
		default:
			return core.Request{}, errors.New("unsupported chat message role")
		}
		if msg.Role != core.RoleAssistant && len(msg.ToolCalls) != 0 {
			return core.Request{}, errors.New("tool calls require an assistant message")
		}
		parts, err := sdkRequestParts(msg.Content, msg.Role)
		if err != nil {
			return core.Request{}, err
		}
		if msg.Role == core.RoleTool {
			name, ok := pending[msg.ToolCallID]
			if !ok || (msg.Name != "" && msg.Name != name) {
				return core.Request{}, errors.New("chat tool result does not match a prior call")
			}
			delete(pending, msg.ToolCallID)
			var text strings.Builder
			for _, part := range parts {
				text.WriteString(part.Text)
			}
			req.Messages = append(req.Messages, core.ToolResultMessage(msg.ToolCallID, name, text.String(), nil))
			continue
		}
		for _, call := range msg.ToolCalls {
			if call.Type != "function" || !sdkRequestIdentifier(call.ID) || !sdkRequestIdentifier(call.Function.Name) || pending[call.ID] != "" {
				return core.Request{}, errors.New("invalid historical chat tool call")
			}
			args := json.RawMessage(call.Function.Arguments)
			if len(bytes.TrimSpace(args)) == 0 {
				args = json.RawMessage(`{}`)
			} else if !json.Valid(args) {
				return core.Request{}, errors.New("invalid historical chat tool arguments")
			}
			pending[call.ID] = call.Function.Name
			parts = append(parts, core.Part{Type: core.PartToolCall, ToolCall: &core.ToolCall{
				ID: call.ID, Name: call.Function.Name, Arguments: args,
			}})
		}
		if len(parts) == 0 {
			return core.Request{}, errors.New("chat message has no content or tool calls")
		}
		req.Messages = append(req.Messages, core.Message{Role: msg.Role, Parts: parts})
	}
	return req, nil
}

func sdkRequestIdentifier(s string) bool {
	return s != "" && strings.TrimSpace(s) == s && !strings.ContainsRune(s, 0)
}

func sdkRequestChoice(raw json.RawMessage, names map[string]bool) (core.ToolChoice, error) {
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
		return core.ToolChoice{Mode: core.ToolChoiceAuto}, nil
	}
	var mode core.ToolChoiceMode
	if json.Unmarshal(raw, &mode) == nil {
		switch mode {
		case core.ToolChoiceAuto, core.ToolChoiceNone:
			return core.ToolChoice{Mode: mode}, nil
		case core.ToolChoiceRequired:
			if len(names) != 0 {
				return core.ToolChoice{Mode: mode}, nil
			}
		}
	} else {
		var named struct {
			Type     string `json:"type"`
			Function struct {
				Name string `json:"name"`
			} `json:"function"`
		}
		if json.Unmarshal(raw, &named) == nil && named.Type == "function" && names[named.Function.Name] {
			return core.ToolChoice{Mode: core.ToolChoiceName, Name: named.Function.Name}, nil
		}
	}
	return core.ToolChoice{}, errors.New("invalid chat tool choice")
}

func sdkRequestParts(raw json.RawMessage, role core.Role) ([]core.Part, error) {
	raw = bytes.TrimSpace(raw)
	if len(raw) == 0 || bytes.Equal(raw, []byte("null")) {
		if role == core.RoleAssistant {
			return nil, nil // A tool-call message may omit content.
		}
		return nil, errors.New("missing chat message content")
	}

	if raw[0] == '"' {
		var text string
		if json.Unmarshal(raw, &text) != nil || strings.ContainsRune(text, 0) {
			return nil, errors.New("invalid chat message text")
		}
		return []core.Part{{Type: core.PartText, Text: text}}, nil
	}

	var content []struct {
		Type     string  `json:"type"`
		Text     *string `json:"text"`
		ImageURL struct {
			URL    string `json:"url"`
			Detail string `json:"detail"`
		} `json:"image_url"`
	}
	if raw[0] != '[' || json.Unmarshal(raw, &content) != nil || len(content) == 0 {
		return nil, errors.New("invalid chat message content")
	}
	parts := make([]core.Part, 0, len(content))
	for _, part := range content {
		switch part.Type {
		case "text":
			if part.Text == nil || strings.ContainsRune(*part.Text, 0) {
				return nil, errors.New("invalid chat text part")
			}
			parts = append(parts, core.Part{Type: core.PartText, Text: *part.Text})
		case "image_url":
			if role != core.RoleUser {
				return nil, errors.New("chat images require a user message")
			}
			image, err := sdkRequestImage(part.ImageURL.URL, part.ImageURL.Detail)
			if err != nil {
				return nil, err
			}
			parts = append(parts, core.Part{Type: core.PartImage, ImageData: image})
		default:
			return nil, errors.New("unsupported chat content part")
		}
	}
	return parts, nil
}

func sdkRequestImage(url, detail string) (*core.ToolImageData, error) {
	header, encoded, ok := strings.Cut(url, ",")
	if !ok || encoded == "" || strings.ContainsAny(encoded, "\r\n") {
		return nil, errors.New("chat images must be inline base64 data URLs")
	}
	switch header {
	case "data:image/png;base64", "data:image/jpeg;base64", "data:image/webp;base64", "data:image/gif;base64":
	default:
		return nil, errors.New("unsupported chat image data URL")
	}
	switch detail {
	case "", "auto", "low", "high":
	default:
		return nil, errors.New("unsupported chat image detail")
	}
	if _, err := base64.StdEncoding.Strict().DecodeString(encoded); err != nil {
		return nil, errors.New("invalid chat image base64")
	}
	mediaType := strings.TrimSuffix(strings.TrimPrefix(header, "data:"), ";base64")
	return &core.ToolImageData{MediaType: mediaType, Base64: encoded, Detail: detail}, nil
}
