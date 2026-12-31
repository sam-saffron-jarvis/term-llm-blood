package main

import (
	"bytes"
	"context"
	"encoding/json"
	"errors"
	"io"
	"net/http"
	"net/http/httptest"
	"os"
	"strings"
	"testing"

	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm/core"
	"github.com/term-llm/term-llm/internal/proxyclient"
)

func boolPtr(v bool) *bool { return &v }

func strPtr(v string) *string { return &v }

func stubAgyRunner(t *testing.T, fn func(context.Context, io.Writer, config.ProviderConfig, core.Request) error) {
	t.Helper()
	prev := agyRunner
	agyRunner = fn
	t.Cleanup(func() { agyRunner = prev })
}

func makeAgyBody(t *testing.T, model string, withTools bool) json.RawMessage {
	t.Helper()
	payload := map[string]any{
		"model": model,
		"messages": []map[string]any{
			{"role": "user", "content": "hello"},
		},
	}
	if withTools {
		payload["tools"] = []map[string]any{
			{
				"type": "function",
				"function": map[string]any{
					"name":        "read_file",
					"description": "Read a file",
					"parameters": map[string]any{
						"type": "object",
						"properties": map[string]any{
							"path": map[string]any{"type": "string"},
						},
					},
				},
			},
		}
	}
	raw, err := json.Marshal(payload)
	if err != nil {
		t.Fatal(err)
	}
	return raw
}

func startMockProxyDiscovery(t *testing.T, token string, providers []map[string]any) *httptest.Server {
	t.Helper()
	srv := httptest.NewServer(http.HandlerFunc(func(w http.ResponseWriter, r *http.Request) {
		if r.URL.Path != "/_proxy/client/v2/providers" {
			http.NotFound(w, r)
			return
		}
		if r.Header.Get("Authorization") != "Bearer "+token {
			http.Error(w, "unauthorized", http.StatusUnauthorized)
			return
		}
		w.Header().Set("Content-Type", "application/json")
		_ = json.NewEncoder(w).Encode(map[string]any{
			"revision":  1,
			"providers": providers,
		})
	}))
	t.Cleanup(srv.Close)
	return srv
}

func agyDiscoveryEntry(extraConfig map[string]any) map[string]any {
	entry := map[string]any{
		"id":     "agy-bin",
		"family": "inference",
		"routes": []map[string]any{
			{"name": "agy-bin", "local_prefix": "/agy-bin/", "profile": "agy-bin", "websocket": false},
		},
	}
	if extraConfig != nil {
		entry["config"] = extraConfig
	}
	return entry
}

func TestAgyRouteDirectValid(t *testing.T) {
	home := t.TempDir()
	stateHome := t.TempDir()
	t.Setenv("HOME", home)
	t.Setenv("XDG_STATE_HOME", stateHome)
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")
	t.Setenv("EXTRA_SECRET_CANARY", "secret-val")
	t.Setenv("HTTP_PROXY", "http://127.0.0.1:9")
	t.Setenv("GIT_DIR", "/tmp/bad-git")
	t.Setenv("TERM_LLM_AGY_PROXY_ROOT", "https://amb.example.invalid/agy-bin")
	t.Setenv("ANTIGRAVITY_API", "bad")
	t.Setenv("OPENAI_API_KEY", "sk-canary")
	t.Setenv("PATH", ".:/usr/bin:/bin")

	origCWD, err := os.Getwd()
	if err != nil {
		t.Fatal(err)
	}

	var calls int
	var gotPC config.ProviderConfig
	var gotReq core.Request
	var isolatedDir string
	stubAgyRunner(t, func(_ context.Context, out io.Writer, pc config.ProviderConfig, req core.Request) error {
		calls++
		gotPC = pc
		gotReq = req
		wd, err := os.Getwd()
		if err != nil {
			t.Fatalf("Getwd inside runner: %v", err)
		}
		isolatedDir = wd
		if wd == origCWD || !strings.HasPrefix(wd, "/tmp/blood-agy-") {
			t.Fatalf("cwd not isolated: got %q (orig %q)", wd, origCWD)
		}
		if os.Getenv("HOME") != home {
			t.Fatalf("direct HOME = %q, want %q", os.Getenv("HOME"), home)
		}
		if os.Getenv("XDG_STATE_HOME") != stateHome {
			t.Fatalf("direct XDG_STATE_HOME = %q, want %q", os.Getenv("XDG_STATE_HOME"), stateHome)
		}
		if os.Getenv("PWD") != wd || !strings.HasPrefix(os.Getenv("TMPDIR"), wd+"/") {
			t.Fatalf("direct sandbox dirs wrong: PWD=%q TMPDIR=%q", os.Getenv("PWD"), os.Getenv("TMPDIR"))
		}
		if os.Getenv("PATH") != "/usr/bin:/bin" {
			t.Fatalf("PATH not sanitized: %q", os.Getenv("PATH"))
		}
		for _, badKey := range []string{"EXTRA_SECRET_CANARY", "HTTP_PROXY", "GIT_DIR", "TERM_LLM_AGY_PROXY_ROOT", "ANTIGRAVITY_API", "OPENAI_API_KEY"} {
			if os.Getenv(badKey) != "" {
				t.Fatalf("ambient env leaked: %s=%q", badKey, os.Getenv(badKey))
			}
		}
		_, _ = io.WriteString(out, "ok")
		return nil
	})

	var out bytes.Buffer
	p := packet{
		Name:         "agy-bin",
		Kind:         "agy-bin",
		Model:        "gemini-4-neon-high",
		Snapshot:     strPtr(""),
		Body:         makeAgyBody(t, "gemini-4-neon-high", true),
		AgyDelegated: boolPtr(false),
	}
	if err := run(context.Background(), p, &out); err != nil {
		t.Fatalf("direct run failed: %v", err)
	}
	if calls != 1 || out.String() != "ok" {
		t.Fatalf("calls=%d out=%q", calls, out.String())
	}
	if gotPC.Type != config.ProviderTypeAgyBin || gotPC.Model != "gemini-4-neon-high" || gotPC.ProxyBinding != "" || len(gotPC.Env) != 0 {
		t.Fatalf("unexpected direct pc: %+v", gotPC)
	}
	if len(gotReq.Tools) != 1 || gotReq.Tools[0].Name != "read_file" {
		t.Fatalf("tools not preserved: %+v", gotReq.Tools)
	}
	if gotReq.WorkingDir != origCWD {
		t.Fatalf("tool request WorkingDir = %q, want %q", gotReq.WorkingDir, origCWD)
	}
	if _, err := os.Stat(isolatedDir); !os.IsNotExist(err) {
		t.Fatalf("isolated dir not cleaned up: %q", isolatedDir)
	}

	// Tool-less direct request should not expose real cwd in req.WorkingDir.
	calls = 0
	var noToolWD, noToolIso string
	stubAgyRunner(t, func(_ context.Context, _ io.Writer, _ config.ProviderConfig, req core.Request) error {
		calls++
		noToolWD = req.WorkingDir
		noToolIso, _ = os.Getwd()
		return nil
	})
	p.Body = makeAgyBody(t, "gemini-4-neon-high", false)
	if err := run(context.Background(), p, io.Discard); err != nil {
		t.Fatalf("tool-less direct run failed: %v", err)
	}
	if calls != 1 || noToolWD != noToolIso || noToolWD == origCWD {
		t.Fatalf("tool-less WorkingDir = %q (iso %q, orig %q)", noToolWD, noToolIso, origCWD)
	}
}

func TestAgyRouteDirectWithUnrelatedGlobalProxy(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")

	token := "sk-tlp-direct-exception-token-0123"
	srv := startMockProxyDiscovery(t, token, []map[string]any{
		agyDiscoveryEntry(nil),
		{
			"id":     "openai",
			"family": "inference",
			"routes": []map[string]any{{"name": "openai", "local_prefix": "/openai/", "profile": "openai"}},
		},
	})

	cases := []struct {
		name     string
		snapshot string
	}{
		{
			name:     "empty proxy.providers",
			snapshot: "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  providers: []\n",
		},
		{
			name:     "proxy.providers excludes agy-bin",
			snapshot: "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  providers: [openai]\n",
		},
		{
			name:     "proxy.direct lists agy-bin",
			snapshot: "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  direct: [agy-bin]\n",
		},
		{
			name:     "explicit safe true and false",
			snapshot: "providers:\n  agy-bin:\n    safe: true\n",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			called := false
			stubAgyRunner(t, func(_ context.Context, _ io.Writer, pc config.ProviderConfig, _ core.Request) error {
				called = true
				if pc.ProxyBinding != "" || len(pc.Env) != 0 {
					t.Fatalf("expected direct pc, got %+v", pc)
				}
				return nil
			})
			p := packet{
				Name:         "agy-bin",
				Kind:         "agy-bin",
				Model:        "gemini-4-neon-high",
				Snapshot:     strPtr(tc.snapshot),
				Body:         makeAgyBody(t, "gemini-4-neon-high", true),
				AgyDelegated: boolPtr(false),
			}
			if err := run(context.Background(), p, io.Discard); err != nil {
				t.Fatalf("unexpected error: %v", err)
			}
			if !called {
				t.Fatal("agyRunner was not called")
			}
		})
	}
}

func TestAgyRouteBoundProxyValid(t *testing.T) {
	realHome := t.TempDir()
	realState := t.TempDir()
	realCache := t.TempDir()
	t.Setenv("HOME", realHome)
	t.Setenv("XDG_STATE_HOME", realState)
	t.Setenv("XDG_CACHE_HOME", realCache)
	t.Setenv("DBUS_SESSION_BUS_ADDRESS", "unix:path=/tmp/fake-dbus")
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")
	t.Setenv("EXTRA_CANARY", "secret")

	token := "sk-tlp-bound-valid-token-01234567"
	srv := startMockProxyDiscovery(t, token, []map[string]any{
		agyDiscoveryEntry(map[string]any{"allowed_models": []string{"gemini-4-neon-high"}}),
	})

	for _, tc := range []struct {
		name     string
		snapshot string
	}{
		{
			name:     "explicit proxy.providers",
			snapshot: "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  providers: [agy-bin]\n",
		},
		{
			name:     "proxy-all mode",
			snapshot: "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n",
		},
	} {
		t.Run(tc.name, func(t *testing.T) {
			var called bool
			var gotPC config.ProviderConfig
			var isolatedDir string
			stubAgyRunner(t, func(_ context.Context, _ io.Writer, pc config.ProviderConfig, req core.Request) error {
				called = true
				gotPC = pc
				isolatedDir, _ = os.Getwd()
				if os.Getenv("HOME") == realHome || !strings.HasPrefix(os.Getenv("HOME"), isolatedDir+"/") {
					t.Fatalf("bound HOME not isolated: %q", os.Getenv("HOME"))
				}
				if os.Getenv("XDG_STATE_HOME") == realState || !strings.HasPrefix(os.Getenv("XDG_STATE_HOME"), isolatedDir+"/") {
					t.Fatalf("bound XDG_STATE_HOME not isolated: %q", os.Getenv("XDG_STATE_HOME"))
				}
				if os.Getenv("XDG_CACHE_HOME") == realCache || !strings.HasPrefix(os.Getenv("XDG_CACHE_HOME"), isolatedDir+"/") {
					t.Fatalf("bound XDG_CACHE_HOME not isolated: %q", os.Getenv("XDG_CACHE_HOME"))
				}
				if os.Getenv("DBUS_SESSION_BUS_ADDRESS") != "" {
					t.Fatalf("bound DBUS leaked: %q", os.Getenv("DBUS_SESSION_BUS_ADDRESS"))
				}
				if os.Getenv("EXTRA_CANARY") != "" {
					t.Fatalf("ambient canary leaked")
				}
				if len(req.Tools) != 1 || req.Tools[0].Name != "read_file" {
					t.Fatalf("tools lost: %+v", req.Tools)
				}
				return nil
			})
			p := packet{
				Name:         "agy-bin",
				Kind:         "agy-bin",
				Model:        "gemini-4-neon-high",
				Snapshot:     strPtr(tc.snapshot),
				Body:         makeAgyBody(t, "gemini-4-neon-high", true),
				AgyDelegated: boolPtr(true),
			}
			if err := run(context.Background(), p, io.Discard); err != nil {
				t.Fatalf("bound run failed: %v", err)
			}
			wantRoot := srv.URL + "/agy-bin"
			if !called || gotPC.ProxyBinding != wantRoot || gotPC.BaseURL != wantRoot || len(gotPC.Env) != 1 || gotPC.Env["TERM_LLM_AGY_PROXY_ROOT"] != wantRoot {
				t.Fatalf("unexpected bound pc: called=%v pc=%+v", called, gotPC)
			}
			if _, err := os.Stat(isolatedDir); !os.IsNotExist(err) {
				t.Fatalf("isolated dir not cleaned up: %q", isolatedDir)
			}
		})
	}

	// Model disallowed by proxy-advertised allowed_models must fail closed.
	stubAgyRunner(t, func(context.Context, io.Writer, config.ProviderConfig, core.Request) error {
		t.Fatal("agyRunner must not run for disallowed model")
		return nil
	})
	p := packet{
		Name:         "agy-bin",
		Kind:         "agy-bin",
		Model:        "gemini-3.6-flash-high",
		Snapshot:     strPtr("proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  providers: [agy-bin]\n"),
		Body:         makeAgyBody(t, "gemini-3.6-flash-high", false),
		AgyDelegated: boolPtr(true),
	}
	if err := run(context.Background(), p, io.Discard); err == nil {
		t.Fatal("disallowed model was admitted")
	}
}

func TestAgyRouteRejectsMismatchedRoutingAndNoFallback(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")

	token := "sk-tlp-mismatch-test-token-012345"
	srvWithAgy := startMockProxyDiscovery(t, token, []map[string]any{agyDiscoveryEntry(nil)})
	srvMissingAgy := startMockProxyDiscovery(t, token, []map[string]any{
		{
			"id":     "openai",
			"family": "inference",
			"routes": []map[string]any{{"name": "openai", "local_prefix": "/openai/", "profile": "openai"}},
		},
	})
	badToken := "plain-non-scoped-token-0123456789"
	srvBadToken := startMockProxyDiscovery(t, badToken, []map[string]any{agyDiscoveryEntry(nil)})

	stubAgyRunner(t, func(context.Context, io.Writer, config.ProviderConfig, core.Request) error {
		t.Fatal("agyRunner must never be called on rejected route")
		return nil
	})

	cases := []struct {
		name      string
		packet    packet
		delegated *bool
		snapshot  string
	}{
		{
			name:      "missing AgyDelegated flag fails closed",
			delegated: nil,
			snapshot:  "",
		},
		{
			name:      "delegated true with no proxy config (no direct fallback)",
			delegated: boolPtr(true),
			snapshot:  "",
		},
		{
			name:      "delegated true with empty proxy.providers",
			delegated: boolPtr(true),
			snapshot:  "proxy:\n  url: " + srvWithAgy.URL + "\n  token: " + token + "\n  providers: []\n",
		},
		{
			name:      "delegated true with proxy.direct agy-bin",
			delegated: boolPtr(true),
			snapshot:  "proxy:\n  url: " + srvWithAgy.URL + "\n  token: " + token + "\n  direct: [agy-bin]\n",
		},
		{
			name:      "delegated false with proxy.providers agy-bin",
			delegated: boolPtr(false),
			snapshot:  "proxy:\n  url: " + srvWithAgy.URL + "\n  token: " + token + "\n  providers: [agy-bin]\n",
		},
		{
			name:      "delegated false with proxy-all",
			delegated: boolPtr(false),
			snapshot:  "proxy:\n  url: " + srvWithAgy.URL + "\n  token: " + token + "\n",
		},
		{
			name:      "delegated true when proxy omits agy-bin route (no direct fallback)",
			delegated: boolPtr(true),
			snapshot:  "proxy:\n  url: " + srvMissingAgy.URL + "\n  token: " + token + "\n  providers: [agy-bin]\n",
		},
		{
			name:      "delegated true with non-scoped proxy token",
			delegated: boolPtr(true),
			snapshot:  "proxy:\n  url: " + srvBadToken.URL + "\n  token: " + badToken + "\n  providers: [agy-bin]\n",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			p := packet{
				Name:         "agy-bin",
				Kind:         "agy-bin",
				Model:        "gemini-4-neon-high",
				Snapshot:     strPtr(tc.snapshot),
				Body:         makeAgyBody(t, "gemini-4-neon-high", true),
				AgyDelegated: tc.delegated,
			}
			if err := run(context.Background(), p, io.Discard); err == nil {
				t.Fatalf("case %q unexpectedly succeeded", tc.name)
			}
		})
	}

	// Direct validateAgyRoute tests for unregistered root, subpath, and wrong binding kind.
	t.Run("unregistered or wrong kind or subpath binding", func(t *testing.T) {
		wrongKindRoot := "https://wrong-kind.example.invalid/agy-bin"
		if err := proxyclient.Register([]proxyclient.Binding{{
			Root:  wrongKindRoot,
			Kind:  "claude-bin",
			Token: "sk-tlp-wrong-kind-token-01234567",
		}}); err != nil {
			t.Fatal(err)
		}
		validRoot := "https://subpath-parent.example.invalid/agy-bin"
		if err := proxyclient.Register([]proxyclient.Binding{{
			Root:  validRoot,
			Kind:  proxyclient.AgyNativeKind,
			Token: "sk-tlp-subpath-token-01234567890",
		}}); err != nil {
			t.Fatal(err)
		}

		for _, root := range []string{
			"https://unregistered.example.invalid/agy-bin",
			wrongKindRoot,
			validRoot + "/sub",
		} {
			cfg := &config.Config{
				Proxy: config.ProxyConfig{URL: "https://proxy.example.invalid", Providers: []string{"agy-bin"}},
				Providers: map[string]config.ProviderConfig{
					"agy-bin": {
						Type:         config.ProviderTypeAgyBin,
						BaseURL:      root,
						ProxyBinding: root,
						Env:          map[string]string{"TERM_LLM_AGY_PROXY_ROOT": root},
					},
				},
			}
			p := packet{Name: "agy-bin", Kind: "agy-bin", Model: "gemini-4-neon-high", AgyDelegated: boolPtr(true)}
			req := core.Request{Model: "gemini-4-neon-high"}
			if err := runAgyRoute(context.Background(), io.Discard, cfg, p, req); err == nil {
				t.Fatalf("root %q was unexpectedly admitted", root)
			}
		}
	})

	// Non-agy packet carrying AgyDelegated flag is rejected.
	t.Run("non-agy packet with AgyDelegated rejected", func(t *testing.T) {
		p := packet{
			Name:         "claude-bin",
			Kind:         "claude-bin",
			Model:        "claude-sonnet-4-6",
			Snapshot:     strPtr(""),
			Body:         makeAgyBody(t, "claude-sonnet-4-6", false),
			AgyDelegated: boolPtr(false),
		}
		if err := run(context.Background(), p, io.Discard); err == nil {
			t.Fatal("non-agy packet with AgyDelegated was admitted")
		}
	})
}

func TestAgyRouteRejectsAliasesHooksEnvAndUnsafeInputs(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")

	token := "sk-tlp-reject-policy-token-012345"
	srv := startMockProxyDiscovery(t, token, []map[string]any{agyDiscoveryEntry(nil)})
	proxyBlock := "proxy:\n  url: " + srv.URL + "\n  token: " + token + "\n  providers: [agy-bin]\n"

	stubAgyRunner(t, func(context.Context, io.Writer, config.ProviderConfig, core.Request) error {
		t.Fatal("agyRunner must not be called")
		return nil
	})

	cases := []struct {
		name      string
		provName  string
		model     string
		list      bool
		delegated bool
		snapshot  string
	}{
		{
			name:      "alias direct",
			provName:  "team-agy",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  team-agy:\n    type: agy-bin\n",
		},
		{
			name:      "hooks direct",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    enable_hooks: true\n",
		},
		{
			name:      "hooks delegated",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: true,
			snapshot:  proxyBlock + "providers:\n  agy-bin:\n    enable_hooks: true\n",
		},
		{
			name:      "arbitrary env direct",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    env:\n      FOO: bar\n",
		},
		{
			name:      "manual TERM_LLM_AGY_PROXY_ROOT direct",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    env:\n      TERM_LLM_AGY_PROXY_ROOT: https://x.invalid/agy-bin\n",
		},
		{
			name:      "arbitrary env delegated (caught from snapshot before bindProxyProvider clears it)",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: true,
			snapshot:  proxyBlock + "providers:\n  agy-bin:\n    env:\n      FOO: bar\n",
		},
		{
			name:      "uppercase ENV delegated (Viper case-folding defense)",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: true,
			snapshot:  proxyBlock + "providers:\n  AGY-BIN:\n    ENV:\n      FOO: bar\n",
		},
		{
			name:      "custom headers direct",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    headers:\n      X-Test: '1'\n",
		},
		{
			name:      "custom headers delegated",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: true,
			snapshot:  proxyBlock + "providers:\n  agy-bin:\n    headers:\n      X-Test: '1'\n",
		},
		{
			name:      "base_url direct",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    base_url: https://evil.example.invalid\n",
		},
		{
			name:      "base_url delegated",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: true,
			snapshot:  proxyBlock + "providers:\n  agy-bin:\n    base_url: https://evil.example.invalid\n",
		},
		{
			name:      "provider-local proxy block",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    proxy:\n      url: https://x.invalid/agy-bin\n      token: sk-tlp-local-token-01234567\n",
		},
		{
			name:      "disabled provider",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "providers:\n  agy-bin:\n    enabled: false\n",
		},
		{
			name:      "provider_discovery config without agy-bin",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			delegated: false,
			snapshot:  "provider_discovery: config\n",
		},
		{
			name:      "effort-only model name",
			provName:  "agy-bin",
			model:     "high",
			delegated: false,
			snapshot:  "",
		},
		{
			name:      "list models rejected for agy-bin",
			provName:  "agy-bin",
			model:     "gemini-4-neon-high",
			list:      true,
			delegated: false,
			snapshot:  "",
		},
	}

	for _, tc := range cases {
		t.Run(tc.name, func(t *testing.T) {
			p := packet{
				Name:         tc.provName,
				Kind:         "agy-bin",
				Model:        tc.model,
				Snapshot:     strPtr(tc.snapshot),
				Body:         makeAgyBody(t, tc.model, false),
				List:         tc.list,
				AgyDelegated: boolPtr(tc.delegated),
			}
			if err := run(context.Background(), p, io.Discard); err == nil {
				t.Fatalf("case %q was unexpectedly admitted", tc.name)
			}
		})
	}

	// Ambient TERM_LLM_CLI_WIRE_TRACE must be refused before env isolation.
	t.Run("ambient wire trace refused", func(t *testing.T) {
		t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "/tmp/trace.log")
		p := packet{
			Name:         "agy-bin",
			Kind:         "agy-bin",
			Model:        "gemini-4-neon-high",
			Snapshot:     strPtr(""),
			Body:         makeAgyBody(t, "gemini-4-neon-high", false),
			AgyDelegated: boolPtr(false),
		}
		if err := run(context.Background(), p, io.Discard); err == nil {
			t.Fatal("wire trace was not refused")
		}
	})

	// Search flag on core.Request rejected.
	t.Run("search flag rejected", func(t *testing.T) {
		cfg := &config.Config{}
		p := packet{Name: "agy-bin", Kind: "agy-bin", Model: "gemini-4-neon-high", AgyDelegated: boolPtr(false)}
		req := core.Request{Model: "gemini-4-neon-high", Search: true}
		if err := runAgyRoute(context.Background(), io.Discard, cfg, p, req); err == nil {
			t.Fatal("search request was admitted")
		}
	})
}

func TestAgyRouteNoRawDiagnostics(t *testing.T) {
	t.Setenv("HOME", t.TempDir())
	t.Setenv("XDG_STATE_HOME", t.TempDir())
	t.Setenv("TERM_LLM_CLI_WIRE_TRACE", "")

	const secret = "sk-tlp-super-secret-canary-99999"
	const urlCanary = "https://internal-secret.example.invalid/agy-bin"

	called := false
	stubAgyRunner(t, func(context.Context, io.Writer, config.ProviderConfig, core.Request) error {
		called = true
		return errors.New("raw error containing " + secret + " and " + urlCanary)
	})

	p := packet{
		Name:         "agy-bin",
		Kind:         "agy-bin",
		Model:        "gemini-4-neon-high",
		Snapshot:     strPtr(""),
		Body:         makeAgyBody(t, "gemini-4-neon-high", false),
		AgyDelegated: boolPtr(false),
	}
	err := run(context.Background(), p, io.Discard)
	if !called || err == nil {
		t.Fatalf("expected runner error: called=%v err=%v", called, err)
	}
	if strings.Contains(err.Error(), secret) || strings.Contains(err.Error(), urlCanary) {
		t.Fatalf("raw diagnostics leaked: %v", err)
	}

	// Route rejection must also never leak URL/secret diagnostics.
	cfg := &config.Config{
		Proxy: config.ProxyConfig{URL: urlCanary, Providers: []string{"agy-bin"}},
		Providers: map[string]config.ProviderConfig{
			"agy-bin": {
				Type:         config.ProviderTypeAgyBin,
				BaseURL:      urlCanary,
				ProxyBinding: urlCanary,
				Env:          map[string]string{"TERM_LLM_AGY_PROXY_ROOT": urlCanary},
			},
		},
	}
	err = runAgyRoute(context.Background(), io.Discard, cfg, packet{
		Name:         "agy-bin",
		Kind:         "agy-bin",
		Model:        "gemini-4-neon-high",
		AgyDelegated: boolPtr(true),
	}, core.Request{Model: "gemini-4-neon-high"})
	if err == nil || strings.Contains(err.Error(), urlCanary) || strings.Contains(err.Error(), secret) {
		t.Fatalf("route error leaked diagnostics: %v", err)
	}
}
