// The provider SDK is a single-request transport, not an agent or shell.
// No term-llm CLI subprocess, tool executor, session storage or retries.
package main

import (
	"context"
	"encoding/json"
	"errors"
	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm"
	"io"
	"os"
	"os/signal"
	"strings"
	"syscall"
)

type packet struct {
	Name, Model, Kind string
	Snapshot          *string
	Body              json.RawMessage
	List              bool
	AgyDelegated      *bool
}

func run(ctx context.Context, p packet, out io.Writer) error {
	bad := errors.New("invalid provider request")
	if p.Name == "" || strings.ContainsAny(p.Name, "\x00\n\r:/") || p.Name == "debug" {
		return bad
	}
	cfg, err := loadConfig(p.Snapshot)
	if err != nil {
		return err
	}
	if err = llm.ProviderUnavailableError(cfg, p.Name); err != nil {
		return err
	}
	pc := cfg.Providers[p.Name]
	kind := string(config.InferProviderType(p.Name, pc.Type))
	if kind != p.Kind {
		return bad
	}
	if kind != string(config.ProviderTypeAgyBin) && p.AgyDelegated != nil {
		return bad
	}
	companion := strings.HasSuffix(kind, "-bin")
	if p.List && companion {
		return bad
	}
	if p.List {
		ids, err := listModels(ctx, cfg, p.Name)
		if err != nil {
			return err
		}
		if ids == nil {
			ids = []string{}
		}
		return json.NewEncoder(out).Encode(ids)
	}
	req, err := makeRequest(p.Body)
	if err != nil || req.Model != p.Model || req.Model == "" {
		return bad
	}
	if kind == string(config.ProviderTypeAgyBin) {
		return runAgyRoute(ctx, out, cfg, p, req)
	}
	if companion {
		cleanup, err := isolate(p.Name, pc, &req)
		if err != nil {
			return err
		}
		defer cleanup()
	}
	provider, err := llm.NewProviderByNameNoRetry(cfg, p.Name, p.Model)
	if err != nil {
		return err
	}
	stream, err := provider.Stream(ctx, req)
	if err != nil {
		return err
	}
	defer stream.Close()
	return writeStream(ctx, out, stream, companion)
}
func main() {
	// Keep library diagnostics off the protocol channel.
	output := os.Stdout
	os.Stdout = os.Stderr
	ctx, cancel := signal.NotifyContext(context.Background(), os.Interrupt, syscall.SIGTERM)
	defer cancel()
	const limit = 36 << 20
	in, err := io.ReadAll(io.LimitReader(os.Stdin, limit+1))
	var p packet
	if err != nil || len(in) > limit || json.Unmarshal(in, &p) != nil || run(ctx, p, output) != nil {
		os.Exit(1)
	}
}
