package main

import (
	"context"
	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm/core"
	"github.com/term-llm/term-llm/internal/proxyclient"
	"github.com/term-llm/term-llm/internal/proxyprofile"
	"io"
	"os"
	"strings"
	"testing"
)

type syntheticStream struct{ events []core.Event }

func (s *syntheticStream) Close() error { return nil }
func (s *syntheticStream) Recv() (core.Event, error) {
	if len(s.events) == 0 {
		return core.Event{}, io.EOF
	}
	e := s.events[0]
	s.events = s.events[1:]
	return e, nil
}
func TestCompanionEvents(t *testing.T) {
	for _, typ := range []core.EventType{core.EventToolCall, core.EventToolExecStart, core.EventToolActivity, core.EventToolExecEnd, core.EventTextDelta} {
		s := &syntheticStream{[]core.Event{{Type: typ, Text: "ok"}, {Type: core.EventDone}}}
		err := writeStream(context.Background(), io.Discard, s, true)
		if (typ == core.EventTextDelta) != (err == nil) {
			t.Fatal(typ, err)
		}
	}
}
func TestIsolate(t *testing.T) {
	before := os.Environ()
	cwd, _ := os.Getwd()
	defer func() {
		os.Chdir(cwd)
		os.Clearenv()
		for _, e := range before {
			k, v, _ := strings.Cut(e, "=")
			os.Setenv(k, v)
		}
	}()
	for _, name := range []string{"agy-bin", "claude-bin", "grok-bin", "cursor-bin", "vibe-bin"} {
		kind := config.ProviderType(name)
		profile, _ := proxyprofile.ForProvider(kind)
		root := "http://127.0.0.1:8685/" + name
		pc := config.ProviderConfig{Type: kind, BaseURL: root, ProxyBinding: root, Env: map[string]string{profile.CLIRootEnv: root}}
		r := core.Request{Ephemeral: true}
		no := func() {
			if close, err := isolate(name, pc, &r); err == nil {
				close()
				t.Fatal("unexpected admission", name)
			}
		}
		no()
		if err := proxyclient.Register([]proxyclient.Binding{{Root: root, Kind: profile.Account, Token: "synthetic-fixture-not-real"}}); err != nil {
			t.Fatal(err)
		}
		if name == "cursor-bin" || name == "vibe-bin" {
			no()
			continue
		}
		pc.EnableHooks = true
		no()
		pc.EnableHooks = false
		pc.Env["EXTRA"] = "1"
		no()
		delete(pc.Env, "EXTRA")
		r.Ephemeral = false
		no()
		r.Ephemeral = true
		r.Search = true
		no()
		r.Search = false
		os.Setenv("EXTRA_TEST_VAR", "1")
		close, err := isolate(name, pc, &r)
		if err != nil {
			t.Fatal(name, err)
		}
		dir, _ := os.Getwd()
		if dir == cwd || dir != r.WorkingDir || dir != os.Getenv("HOME") || os.Getenv("EXTRA_TEST_VAR") != "" {
			t.Fatal("isolation")
		}
		close()
		if _, err := os.Stat(dir); !os.IsNotExist(err) {
			t.Fatal("cleanup")
		}
	}
}
