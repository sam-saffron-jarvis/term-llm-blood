package main

import (
	"context"
	"github.com/term-llm/term-llm/internal/config"
	"github.com/term-llm/term-llm/internal/llm"
	"strings"
)

func listModels(ctx context.Context, cfg *config.Config, name string) ([]string, error) {
	pc := cfg.Providers[name]
	pc.Type = config.InferProviderType(name, pc.Type)
	if _, _, delegated := llm.DelegatedModelCatalog(cfg, name); delegated || strings.HasSuffix(string(pc.Type), "-bin") || pc.Type == config.ProviderTypeBedrock {
		return llm.ModelIDsForConfiguredProvider(cfg, name), nil
	}
	lister, err := llm.NewEndpointModelLister(name, pc)
	if err != nil {
		return nil, err
	}
	models, err := lister.ListModels(ctx)
	if err != nil {
		return nil, err
	}
	ids := make([]string, 0, len(models))
	for _, m := range llm.ProviderModelsForDiscovery(cfg, name, models) {
		ids = append(ids, m.ID)
	}
	return ids, nil
}
