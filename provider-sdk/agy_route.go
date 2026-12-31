package main

import (
	"context"
	"errors"
	"io"
	"os"
	"path/filepath"
	"slices"
	"strings"

	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm"
	"github.com/term-llm/term-llm/internal/llm/core"
	"github.com/term-llm/term-llm/internal/llm/providers/agyacp"
	"github.com/term-llm/term-llm/internal/proxyclient"
	"github.com/term-llm/term-llm/internal/proxyprofile"
	"gopkg.in/yaml.v3"
)

var (
	errAgyRoute                                                                               = errors.New("unsupported agy-bin route")
	errAgyRequest                                                                             = errors.New("agy-bin request failed")
	agyRunner     func(context.Context, io.Writer, config.ProviderConfig, core.Request) error = runAgy
)

// runAgyRoute performs checked setup for canonical agy-bin only after
// config.LoadWithoutCredentials. It enforces either a validated scoped proxy
// binding or deliberate direct login (never falling back between them),
// isolates cwd/env and delegates the single official provider construction and
// execution to runAgy without leaking raw diagnostics.
func runAgyRoute(ctx context.Context, out io.Writer, cfg *config.Config, p packet, req core.Request) error {
	profile, delegated, err := validateAgyRoute(cfg, p, req)
	if err != nil {
		return errAgyRoute
	}
	cleanup, err := isolateAgy(delegated, &req)
	if err != nil {
		return errAgyRoute
	}
	defer cleanup()

	pc, err := finalizedAgyConfig(cfg, p.Name, p.Model, profile, delegated)
	if err != nil {
		return errAgyRoute
	}
	if err := agyRunner(ctx, out, pc, req); err != nil {
		if ctx != nil && ctx.Err() != nil {
			return ctx.Err()
		}
		return errAgyRequest
	}
	return nil
}

func agyConfigDelegated(cfg *config.Config) bool {
	if cfg == nil || strings.TrimSpace(cfg.Proxy.URL) == "" {
		return false
	}
	if cfg.Proxy.Providers != nil {
		return slices.Contains(cfg.Proxy.Providers, string(config.ProviderTypeAgyBin))
	}
	return !slices.Contains(cfg.Proxy.Direct, string(config.ProviderTypeAgyBin))
}

func validateAgyRoute(cfg *config.Config, p packet, req core.Request) (proxyprofile.Profile, bool, error) {
	if cfg == nil || p.List || p.AgyDelegated == nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if p.Name != string(config.ProviderTypeAgyBin) || p.Kind != string(config.ProviderTypeAgyBin) {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if slices.Contains([]string{"xhigh", "medium", "high", "low", "max"}, strings.ToLower(p.Model)) {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if p.Model == "" || req.Model != p.Model || strings.ContainsAny(p.Model, "\x00\r\n") || req.Search {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if p.Snapshot != nil && validateAgySnapshot(*p.Snapshot) != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if llm.ProviderUnavailableError(cfg, p.Name) != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if cfg.ProviderProxyUnavailable(p.Name) {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	pc := cfg.Providers[p.Name]
	if pc.Type != "" && pc.Type != config.ProviderTypeAgyBin {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if config.InferProviderType(p.Name, pc.Type) != config.ProviderTypeAgyBin {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if (pc.Enabled != nil && !*pc.Enabled) || pc.EnableHooks || pc.Proxy != nil || pc.UseWebSocket {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if len(pc.Headers) != 0 ||
		strings.TrimSpace(pc.APIKey) != "" || strings.TrimSpace(pc.ResolvedAPIKey) != "" ||
		strings.TrimSpace(pc.URL) != "" || strings.TrimSpace(pc.ResolvedURL) != "" ||
		strings.TrimSpace(pc.Credentials) != "" {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if config.ValidateProviderCompatibility(p.Name, &pc) != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if llm.CheckProviderModelAllowed(cfg, p.Name, p.Model) != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if agyacp.ValidateEnvironment(pc.Env) != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}

	profile, ok := proxyprofile.ForProvider(config.ProviderTypeAgyBin)
	if !ok || profile.Gate != "" || profile.CLIRootEnv == "" || profile.Account != proxyclient.AgyNativeKind {
		return proxyprofile.Profile{}, false, errAgyRoute
	}

	delegated := *p.AgyDelegated
	if delegated != agyConfigDelegated(cfg) {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	root, err := pc.AgyProxyRoot()
	if err != nil {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	if delegated {
		if root == "" || pc.ProxyBinding == "" || strings.TrimSpace(pc.ProxyBinding) != pc.ProxyBinding {
			return proxyprofile.Profile{}, false, errAgyRoute
		}
		if pc.BaseURL != pc.ProxyBinding || len(pc.Env) != 1 || pc.Env[profile.CLIRootEnv] != pc.ProxyBinding {
			return proxyprofile.Profile{}, false, errAgyRoute
		}
		if !proxyclient.SameRoot(root, pc.ProxyBinding) {
			return proxyprofile.Profile{}, false, errAgyRoute
		}
		binding, err := proxyclient.ResolveAgyNativeBinding(root)
		if err != nil || binding.Kind != profile.Account || !proxyclient.SameRoot(binding.Root, pc.ProxyBinding) {
			return proxyprofile.Profile{}, false, errAgyRoute
		}
		if proxyclient.ValidateAgyNativeToken(binding.Token) != nil {
			return proxyprofile.Profile{}, false, errAgyRoute
		}
		return profile, true, nil
	}

	if root != "" || pc.ProxyBinding != "" || pc.BaseURL != "" || pc.ProxyBills != "" || len(pc.Env) != 0 {
		return proxyprofile.Profile{}, false, errAgyRoute
	}
	return profile, false, nil
}

// validateAgySnapshot rejects local provider fields on providers.agy-bin that
// bindProxyProvider would otherwise clear or overwrite during LoadWithoutCredentials.
// Matching is case-insensitive to align with Viper's YAML key folding.
func validateAgySnapshot(snapshot string) error {
	var doc map[string]any
	if err := yaml.Unmarshal([]byte(snapshot), &doc); err != nil {
		return errAgyRoute
	}
	for topKey, topVal := range doc {
		lowerTop := strings.ToLower(topKey)
		if strings.HasPrefix(lowerTop, "providers.") || strings.HasPrefix(lowerTop, "proxy.") {
			return errAgyRoute
		}
		if lowerTop != "providers" || topVal == nil {
			continue
		}
		providers, ok := topVal.(map[string]any)
		if !ok {
			return errAgyRoute
		}
		for provKey, provVal := range providers {
			if !strings.EqualFold(provKey, string(config.ProviderTypeAgyBin)) || provVal == nil {
				continue
			}
			entry, ok := provVal.(map[string]any)
			if !ok {
				return errAgyRoute
			}
			for fieldKey, fieldVal := range entry {
				if strings.ContainsRune(fieldKey, '.') {
					return errAgyRoute
				}
				switch strings.ToLower(fieldKey) {
				case "type":
					if fieldVal != nil {
						s, ok := fieldVal.(string)
						if !ok || (s != "" && s != string(config.ProviderTypeAgyBin)) {
							return errAgyRoute
						}
					}
				case "enable_hooks", "use_websocket":
					if fieldVal != nil {
						b, ok := fieldVal.(bool)
						if !ok || b {
							return errAgyRoute
						}
					}
				case "env", "headers":
					if fieldVal != nil {
						m, ok := fieldVal.(map[string]any)
						if !ok || len(m) != 0 {
							return errAgyRoute
						}
					}
				case "proxy":
					return errAgyRoute
				case "api_key", "base_url", "url", "credentials",
					"access_key_id", "secret_access_key", "session_token", "profile",
					"region", "management_key", "app_url", "app_title":
					if fieldVal != nil {
						s, ok := fieldVal.(string)
						if !ok || strings.TrimSpace(s) != "" {
							return errAgyRoute
						}
					}
				}
			}
		}
	}
	return nil
}

func finalizedAgyConfig(cfg *config.Config, name, model string, profile proxyprofile.Profile, delegated bool) (config.ProviderConfig, error) {
	pc := cfg.Providers[name]
	pc.Type = config.ProviderTypeAgyBin
	pc.Model = model
	if delegated {
		pc.Env = map[string]string{profile.CLIRootEnv: pc.ProxyBinding}
		root, err := pc.AgyProxyRoot()
		if err != nil || root == "" || !proxyclient.SameRoot(root, pc.ProxyBinding) {
			return config.ProviderConfig{}, errAgyRoute
		}
		return pc, nil
	}
	pc.Env = nil
	root, err := pc.AgyProxyRoot()
	if err != nil || root != "" || pc.ProxyBinding != "" {
		return config.ProviderConfig{}, errAgyRoute
	}
	return pc, nil
}

func isolateAgy(delegated bool, req *core.Request) (func(), error) {
	origCWD, err := os.Getwd()
	if err != nil || origCWD == "" || !filepath.IsAbs(origCWD) {
		return nil, errAgyRoute
	}
	origEnv := os.Environ()

	var directHome, directDBus, directUser, directLogname string
	directXDG := map[string]string{}
	if !delegated {
		directHome = os.Getenv("HOME")
		if directHome == "" || !filepath.IsAbs(directHome) {
			return nil, errAgyRoute
		}
		for _, key := range []string{"XDG_STATE_HOME", "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR"} {
			if val := os.Getenv(key); val != "" {
				if !filepath.IsAbs(val) {
					if key == "XDG_STATE_HOME" {
						return nil, errAgyRoute
					}
					continue
				}
				directXDG[key] = val
			}
		}
		directDBus = os.Getenv("DBUS_SESSION_BUS_ADDRESS")
		directUser = os.Getenv("USER")
		directLogname = os.Getenv("LOGNAME")
	}

	rawDir, err := os.MkdirTemp("/tmp", "blood-agy-")
	if err != nil {
		return nil, errAgyRoute
	}
	dir, err := filepath.EvalSymlinks(rawDir)
	if err != nil || !filepath.IsAbs(dir) {
		_ = os.RemoveAll(rawDir)
		return nil, errAgyRoute
	}
	if err := os.Chmod(dir, 0o700); err != nil {
		_ = os.RemoveAll(dir)
		return nil, errAgyRoute
	}

	subdirs := []string{"tmp"}
	if delegated {
		subdirs = append(subdirs, "cache", "config", "data", "home", "state")
	}
	for _, sub := range subdirs {
		if err := os.Mkdir(filepath.Join(dir, sub), 0o700); err != nil {
			_ = os.RemoveAll(dir)
			return nil, errAgyRoute
		}
	}

	nextEnv := map[string]string{
		"PATH":    sanitizeAgyPath(os.Getenv("PATH")),
		"PWD":     dir,
		"TMPDIR":  filepath.Join(dir, "tmp"),
		"LANG":    "C.UTF-8",
		"TERM":    "dumb",
		"BROWSER": "/bin/false",
	}
	for _, entry := range origEnv {
		k, v, ok := strings.Cut(entry, "=")
		if !ok || strings.ContainsRune(v, 0) {
			continue
		}
		switch {
		case k == "LANG" || k == "LANGUAGE" || k == "TZ" || k == "TERM" || k == "COLORTERM" || k == "NO_COLOR":
			if v != "" {
				nextEnv[k] = v
			}
		case strings.HasPrefix(k, "LC_"):
			if v != "" {
				nextEnv[k] = v
			}
		}
	}
	if delegated {
		nextEnv["HOME"] = filepath.Join(dir, "home")
		nextEnv["XDG_CACHE_HOME"] = filepath.Join(dir, "cache")
		nextEnv["XDG_STATE_HOME"] = filepath.Join(dir, "state")
		nextEnv["XDG_CONFIG_HOME"] = filepath.Join(dir, "config")
		nextEnv["XDG_DATA_HOME"] = filepath.Join(dir, "data")
		nextEnv["DBUS_SESSION_BUS_ADDRESS"] = ""
	} else {
		nextEnv["HOME"] = directHome
		for k, v := range directXDG {
			nextEnv[k] = v
		}
		if directUser != "" {
			nextEnv["USER"] = directUser
		}
		if directLogname != "" {
			nextEnv["LOGNAME"] = directLogname
		}
		if directDBus != "" {
			nextEnv["DBUS_SESSION_BUS_ADDRESS"] = directDBus
		}
	}

	restore := func() {
		if os.Chdir(origCWD) != nil {
			_ = os.Chdir("/")
		}
		os.Clearenv()
		for _, entry := range origEnv {
			if k, v, ok := strings.Cut(entry, "="); ok {
				_ = os.Setenv(k, v)
			}
		}
		_ = os.RemoveAll(dir)
	}

	if err := os.Chdir(dir); err != nil {
		_ = os.RemoveAll(dir)
		return nil, errAgyRoute
	}
	os.Clearenv()
	for k, v := range nextEnv {
		if err := os.Setenv(k, v); err != nil {
			restore()
			return nil, errAgyRoute
		}
	}

	if req != nil && req.WorkingDir == "" {
		if len(req.Tools) > 0 {
			req.WorkingDir = origCWD
		} else {
			req.WorkingDir = dir
		}
	}
	return restore, nil
}

func sanitizeAgyPath(raw string) string {
	var kept []string
	for _, elem := range filepath.SplitList(raw) {
		if elem == "" || !filepath.IsAbs(elem) || strings.ContainsRune(elem, 0) {
			continue
		}
		kept = append(kept, elem)
	}
	if len(kept) == 0 {
		return "/usr/local/bin:/usr/bin:/bin"
	}
	return strings.Join(kept, string(os.PathListSeparator))
}
