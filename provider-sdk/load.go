package main

import (
	"errors"
	"fmt"
	"github.com/term-llm/term-llm/internal/config"
	"golang.org/x/sys/unix"
	"os"
	"path/filepath"
)

// Run the Go loader against the original command snapshot, not a path that
// may change between tool rounds. The one-shot process restores discovery
// before constructing providers. No config bytes are written to disk.
func loadConfig(snapshot *string) (*config.Config, error) {
	bad := errors.New("invalid provider configuration")
	if snapshot == nil || len(*snapshot) > 1<<20 {
		return nil, bad
	}
	fd, err := unix.MemfdCreate("provider-config", unix.MFD_CLOEXEC|unix.MFD_ALLOW_SEALING)
	if err != nil {
		return nil, bad
	}
	file := os.NewFile(uintptr(fd), "config.yaml")
	defer file.Close()
	if _, err = file.WriteString(*snapshot); err != nil {
		return nil, bad
	}
	if _, err = unix.FcntlInt(file.Fd(), unix.F_ADD_SEALS, unix.F_SEAL_SEAL|unix.F_SEAL_WRITE|unix.F_SEAL_GROW|unix.F_SEAL_SHRINK); err != nil {
		return nil, bad
	}
	dir, err := os.MkdirTemp("", "blood-provider-")
	if err != nil {
		return nil, bad
	}
	defer os.RemoveAll(dir)
	sub := filepath.Join(dir, "term-llm")
	name := filepath.Join(sub, "config.yaml")
	if os.Mkdir(sub, 0700) != nil || os.Symlink(fmt.Sprintf("/proc/self/fd/%d", fd), name) != nil {
		return nil, bad
	}
	old, had := os.LookupEnv("XDG_CONFIG_HOME")
	if os.Setenv("XDG_CONFIG_HOME", dir) != nil {
		return nil, bad
	}
	if had {
		defer os.Setenv("XDG_CONFIG_HOME", old)
	} else {
		defer os.Unsetenv("XDG_CONFIG_HOME")
	}
	found, err := config.FindConfigFile()
	if err != nil || found != name {
		return nil, bad
	}
	cfg, err := config.LoadWithoutCredentials()
	if err != nil || cfg == nil {
		return nil, bad
	}
	return cfg, nil
}
