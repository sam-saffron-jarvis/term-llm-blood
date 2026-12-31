package main

import (
	"errors"
	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm/core"
	"github.com/term-llm/term-llm/internal/proxyclient"
	"github.com/term-llm/term-llm/internal/proxyprofile"
	"os"
)

// Only scoped, proxy-backed companions whose pinned adapter disables native
// tools are eligible. Never run local-login companions, a config-supplied
// executable, hooks or any tool bridge. This is a disposable process.
func isolate(name string, pc config.ProviderConfig, r *core.Request) (func(), error) {
	bad := errors.New("unsupported companion context")
	if name != string(pc.Type) || (name != "claude-bin" && name != "grok-bin" && name != "agy-bin") || pc.EnableHooks || !r.Ephemeral || r.Search || len(r.Tools) != 0 || len(pc.Env) != 1 || pc.ProxyBinding == "" {
		return nil, bad
	}
	profile, ok := proxyprofile.ForProvider(pc.Type)
	if !ok || pc.Env[profile.CLIRootEnv] != pc.ProxyBinding || pc.BaseURL != pc.ProxyBinding {
		return nil, bad
	}
	binding, ok := proxyclient.Lookup(pc.ProxyBinding)
	if !ok || binding.Kind != profile.Account || !proxyclient.SameRoot(binding.Root, pc.ProxyBinding) {
		return nil, bad
	}
	os.Clearenv()
	dir, err := os.MkdirTemp("/tmp", "blood-companion-")
	if err != nil {
		return nil, bad
	}
	close := func() { _ = os.Chdir("/"); _ = os.RemoveAll(dir) }
	if os.Chdir(dir) != nil {
		close()
		return nil, bad
	}
	for k, v := range map[string]string{"PATH": "/usr/local/bin:/usr/bin:/bin", "HOME": dir, "TMPDIR": dir, "PWD": dir, "LANG": "C.UTF-8", "TERM": "dumb"} {
		if os.Setenv(k, v) != nil {
			close()
			return nil, bad
		}
	}
	r.WorkingDir = dir
	return close, nil
}
