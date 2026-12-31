package main

import (
	"context"
	"crypto/rand"
	"encoding/hex"
	"io"
	"time"

	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm/core"
	"github.com/term-llm/term-llm/internal/llm/factory"
	"github.com/term-llm/term-llm/internal/llm/providers/agyacp"
)

func runAgy(ctx context.Context, out io.Writer, pc config.ProviderConfig, req core.Request) error {
	root, err := pc.AgyProxyRoot()
	if err != nil {
		return err
	}
	pc.Model = req.Model
	provider, err := factory.NewAgyProvider(&pc)
	if err != nil {
		return err
	}
	// Ephemeral disables all ACP tools. A single random owner instead gives
	// tool-bearing requests a fresh conversation, never an imported manifest.
	req.Ephemeral = len(req.Tools) == 0
	req.SessionID = ""
	if !req.Ephemeral {
		var id [16]byte
		rand.Read(id[:])
		req.SessionID = "blood-" + hex.EncodeToString(id[:])
		if root == "" {
			defer func() {
				gc, stop := context.WithTimeout(context.Background(), 5*time.Second)
				defer stop()
				_ = agyacp.DeleteSession(gc, req.SessionID)
			}()
		}
	}
	defer provider.Close()
	child, cancel := context.WithCancel(ctx)
	stream, err := provider.Stream(child, req)
	if err != nil {
		cancel()
		return err
	}
	// A yielded proposal waits on the provider's inline response channel.
	// Cancel it before Close: the Blood caller alone will review and run it.
	defer stream.Close()
	defer cancel()
	return writeAgyStream(child, out, stream, req)
}
