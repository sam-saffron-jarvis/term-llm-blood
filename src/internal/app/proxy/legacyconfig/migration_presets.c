#include "internal/app/proxy/legacyconfig/migration_presets.h"
#include "internal/app/proxy/legacyconfig/migrate.h"
#include <sqlite3.h>
#include <stdlib.h>
#include <string.h>

#define COUNT(a) (sizeof(a) / sizeof((a)[0]))

/* The Go v8 picker differs from the current catalog. This table is only
 * interpreted offline; it never contacts or resolves any endpoint or secret. */
typedef struct {
    const char *path, *upstream, *header, *prefix;
} preset_rule;

typedef struct {
    proxy_migration_legacy_preset info;
    const char *upstream, *header, *prefix, *family_id;
    int inference;
    const preset_rule *rules;
    size_t rule_count;
} legacy_entry;

static const preset_rule opencode_rules[] = {
    {"/", "https://opencode.ai/zen/go/v1", "Authorization", "Bearer "},
    {"/messages/", "https://opencode.ai/zen/go", "x-api-key", ""},
    {"/gemini/", "https://opencode.ai/inference/go/v1", "x-goog-api-key", ""},
};

#define PICK(id, label, endpoint, header, prefix, kind, family_id, family, inference) \
    {{id, label, kind, family}, endpoint, header, prefix, family_id, inference, NULL, 0}
#define BEARER "Authorization", "Bearer "
#define API(id, label, endpoint) PICK_BEARER(id, label, endpoint, "", "", "", 1)
#define PICK_BEARER(id, label, endpoint, kind, family_id, family, inference) \
    {{id, label, kind, family}, endpoint, BEARER, family_id, inference, NULL, 0}
static const legacy_entry legacy_presets[] = {
    PICK("anthropic", "Anthropic API", "https://api.anthropic.com", "x-api-key", "", "", "", "", 1),
    API("openai", "OpenAI API", "https://api.openai.com/v1"),
    PICK_BEARER("chatgpt", "ChatGPT plan", "https://chatgpt.com/backend-api/codex", "chatgpt", "chatgpt", "", 1),
    PICK_BEARER("chatgpt-backend", "ChatGPT plan usage and dictation", "https://chatgpt.com/backend-api", "chatgpt", "chatgpt", "", 0),
    PICK_BEARER("chatgpt-openai", "ChatGPT OAuth embeddings and live (billing unspecified)", "https://api.openai.com/v1", "chatgpt", "chatgpt", "", 0),
    PICK_BEARER("grok", "Grok plan", "https://cli-chat-proxy.grok.com/v1", "grok", "grok", "", 1),
    PICK_BEARER("copilot", "GitHub Copilot plan", "https://api.githubcopilot.com", "copilot", "", "", 1),
    PICK("gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta", "x-goog-api-key", "", "", "gemini", "", 1),
    PICK("gemini-live", "Gemini Live", "https://generativelanguage.googleapis.com", "x-goog-api-key", "", "", "gemini", "", 0),
    API("openrouter", "OpenRouter", "https://openrouter.ai/api/v1"),
    API("xai", "xAI API", "https://api.x.ai/v1"),
    API("venice", "Venice", "https://api.venice.ai/api/v1"),
    API("nearai", "NEAR AI", "https://cloud-api.near.ai/v1"),
    API("sambanova", "SambaNova", "https://api.sambanova.ai/v1"),
    API("obscurify", "Obscurify", "https://obscurify.ai/v1"),
    API("zen", "OpenCode Zen", "https://opencode.ai/zen/v1"),
    {{"opencode-go", "OpenCode Go", "", ""}, "", "", "", "", 1, opencode_rules, COUNT(opencode_rules)},
    PICK_BEARER("bedrock", "AWS Bedrock", "", "aws-sigv4", "", "", 1),
    PICK("ollama", "Ollama", "http://127.0.0.1:11434", "", "", "", "", "", 1),
    API("vllm", "vLLM", ""),
    API("openai-compatible", "OpenAI-compatible server", ""),
    PICK_BEARER("claude-code", "Claude Code plan", "https://api.anthropic.com", "claude-code", "", "", 1),
    PICK_BEARER("grok-bin", "Grok CLI plan", "https://cli-chat-proxy.grok.com/v1", "grok", "grok", "", 1),
    PICK_BEARER("agy-bin", "Antigravity personal subscription", "https://daily-cloudcode-pa.googleapis.com", "agy-bin", "", "", 1),
    PICK("elevenlabs", "ElevenLabs", "https://api.elevenlabs.io", "xi-api-key", "", "", "", "media", 0),
    PICK("flux", "Flux", "https://api.bfl.ai/v1", "x-key", "", "", "", "media", 0),
    PICK_BEARER("jina", "Jina embeddings", "https://api.jina.ai/v1", "", "", "embeddings", 0),
    PICK_BEARER("voyage", "Voyage embeddings", "https://api.voyageai.com/v1", "", "", "embeddings", 0),
    API("mistral", "Mistral", "https://api.mistral.ai/v1"),
};
#undef PICK
#undef BEARER
#undef API
#undef PICK_BEARER

static const proxy_migration_legacy_preset gated_legacy[] = {
    {"cursor-bin", "", "cursor", ""}, {"vibe-bin", "", "", ""},
};

static const legacy_entry *legacy_by_id(const char *id) {
    for (size_t i = 0; i < COUNT(legacy_presets); i++)
        if (!strcmp(id, legacy_presets[i].info.id)) return &legacy_presets[i];
    return NULL;
}

static const legacy_entry *legacy_primary(const legacy_entry *entry) {
    return *entry->family_id ? legacy_by_id(entry->family_id) : NULL;
}

const proxy_migration_legacy_preset *proxy_migration_preset_primary(const proxy_migration_legacy_preset *preset) {
    if (!preset) return NULL;
    const legacy_entry *entry = legacy_by_id(preset->id);
    const legacy_entry *primary = entry ? legacy_primary(entry) : NULL;
    return primary ? &primary->info : preset;
}

int proxy_migration_preset_native(const char *kind) {
    return !strcmp(kind, "claude-code") || !strcmp(kind, "agy-bin");
}

/* encoding/json matches struct keys case-insensitively and later keys win.
 * Map keys (header names, account aliases, provider IDs) are not struct keys. */
static json_t *lookup_field(const json_t *obj, const char *name, int ignore_null) {
    const char *key;
    json_t *value, *found = NULL;
    json_object_foreach((json_t *)obj, key, value) {
        if (migration_equal_fold(key, name) && (!ignore_null || !json_is_null(value))) found = value;
    }
    return found;
}

static json_t *field(const json_t *obj, const char *name) {
    return lookup_field(obj, name, 1); /* null does not reset a Go string */
}

static json_t *raw_field(const json_t *obj, const char *name) {
    return lookup_field(obj, name, 0);
}

static const char *text(const json_t *value) {
    const char *s = json_string_value(value);
    return s ? s : "";
}

static int equals_text(const json_t *value, const char *s) {
    return json_is_string(value) && json_string_length(value) == strlen(s) && !strcmp(text(value), s);
}

static int same_endpoint(const json_t *value, const char *preset) {
    if (!*preset) return 0;
    const char *saved = text(value);
    size_t sn = json_string_length(value), pn = strlen(preset);
    if (sn && saved[sn - 1] == '/') sn--;
    if (preset[pn - 1] == '/') pn--;
    return sn == pn && !memcmp(saved, preset, pn);
}

/* Only compare references. Do not resolve references or inspect literal values. */
static const char *credential(const json_t *dest, const char *account, const char *header, const char *prefix) {
    const json_t *headers = raw_field(dest, "set_headers");
    size_t count = json_object_size(headers);
    if (*account || !*header) return count ? NULL : account;
    if (count != 1) return NULL;
    void *iter = json_object_iter((json_t *)headers);
    const json_t *rule = json_object_iter_value(iter);
    const json_t *p = field(rule, "prefix");
    const char *ref = text(field(rule, "secret"));
    const json_t *literal = raw_field(rule, "value");
    if (!migration_equal_fold(json_object_iter_key(iter), header) ||
        (p ? !equals_text(p, prefix) : *prefix != '\0') || (literal && !json_is_null(literal)) || !*ref) return NULL;
    return ref;
}

static const char *preset_credential(const json_t *route, const char *account, const legacy_entry *entry) {
    const json_t *rules = raw_field(route, "rules");
    if (json_array_size(rules) != entry->rule_count) return NULL;
    if (!entry->rule_count) {
        if (!same_endpoint(field(route, "upstream"), entry->upstream)) return NULL;
        return credential(route, account, entry->header, entry->prefix);
    }
    const char *ref = "";
    for (size_t i = 0; i < entry->rule_count; i++) {
        const preset_rule *candidate = &entry->rules[i];
        const char *next = NULL;
        size_t j;
        json_t *rule;
        json_array_foreach(rules, j, rule) {
            if (equals_text(field(rule, "path_prefix"), candidate->path) &&
                same_endpoint(field(rule, "upstream"), candidate->upstream)) {
                next = credential(rule, account, candidate->header, candidate->prefix);
                break;
            }
        }
        if (!next || (*ref && strcmp(ref, next))) return NULL;
        ref = next;
    }
    return ref;
}

typedef struct {
    const char *name, *explicit_id, *account, *kind, *label, *ref;
    const legacy_entry *entry, *primary;
    size_t group;
} route_match;

static void match_route(const json_t *route, const json_t *kinds, route_match *row) {
    row->name = text(field(route, "name"));
    row->explicit_id = text(field(route, "provider"));
    row->account = text(field(route, "account"));
    row->kind = text(json_object_get(kinds, row->account));
    row->label = row->name;
    if (*row->account && !*row->kind) return;

    const legacy_entry *match = NULL;
    const char *ref = "";
    for (size_t i = 0; i < COUNT(legacy_presets); i++) {
        const legacy_entry *entry = &legacy_presets[i];
        if (strcmp(row->kind, entry->info.kind)) continue;
        if (proxy_migration_preset_native(row->kind)) {
            match = entry;  /* Legacy native routes label by kind only. */
            break;
        }
        const char *candidate = preset_credential(route, row->account, entry);
        if (!candidate) continue;
        if (!match) {
            match = entry;
            ref = candidate;
            continue;
        }
        const legacy_entry *primary = legacy_primary(match);
        if (!primary || primary != legacy_primary(entry) || strcmp(candidate, ref)) return;
        if (!strcmp(entry->info.id, row->name) || (strcmp(match->info.id, row->name) && entry == primary))
            match = entry;
    }
    if (!match) return;
    row->entry = match;
    row->label = !strcmp(match->info.id, "chatgpt") ? "ChatGPT" : match->info.label;
    if (*ref) {
        const legacy_entry *primary = legacy_primary(match);
        if (primary && !strcmp(primary->info.kind, match->info.kind)) {
            row->primary = primary;
            row->ref = ref;
        }
    }
}

static const proxy_migration_legacy_preset *profile_by_name(const route_match *row) {
    if (*row->account && !*row->kind) return NULL;
    const legacy_entry *entry = legacy_by_id(row->name);
    if (entry && entry->inference && !strcmp(entry->info.kind, row->kind)) return &entry->info;
    for (size_t i = 0; i < COUNT(gated_legacy); i++) {
        const proxy_migration_legacy_preset *p = &gated_legacy[i];
        if (!strcmp(p->id, row->name) && !strcmp(p->kind, row->kind)) return p;
    }
    return NULL;
}

static int same_bucket(const route_match *a, const route_match *b) {
    if (*a->explicit_id || *b->explicit_id)
        return *a->explicit_id && !strcmp(a->explicit_id, b->explicit_id);
    return a->primary && a->primary == b->primary && !strcmp(a->ref, b->ref);
}

static int merge_inferred(const route_match *rows, size_t n, size_t i) {
    if (!rows[i].primary) return 0;
    size_t count = 0;
    /* At most 128 routes. Track roles in the frozen picker namespace. */
    int seen[COUNT(legacy_presets)] = {0};
    for (size_t j = 0; j < n; j++) {
        if (!same_bucket(&rows[i], &rows[j])) continue;
        size_t role = (size_t)(rows[j].entry - legacy_presets);
        if (seen[role]) return 0;
        seen[role] = 1;
        count++;
    }
    return count > 1;
}

static int distinguish_chatgpt(proxy_migration_legacy_groups *out, const route_match *rows) {
    const char *accounts[128] = {0};
    size_t labels[128] = {0}, aliases[128] = {0};
    for (size_t i = 0; i < out->group_count; i++) {
        const proxy_migration_legacy_group *g = &out->groups[i];
        if (strncmp(g->label, "ChatGPT", 7)) continue;
        for (size_t j = 0; j < g->route_count; j++) {
            const route_match *row = &rows[g->routes[j]];
            if (row->entry && !strcmp(row->entry->info.kind, "chatgpt") &&
                *row->account && (!accounts[i] || !strcmp(row->name, g->id)))
                accounts[i] = row->account;
        }
    }
    for (size_t i = 0; i < out->group_count; i++) {
        if (!accounts[i]) continue;
        for (size_t j = 0; j < out->group_count; j++) {
            if (!accounts[j] || strcmp(out->groups[i].label, out->groups[j].label)) continue;
            labels[i]++;
            if (!strcmp(accounts[i], accounts[j])) aliases[i]++;
        }
    }
    for (size_t i = 0; i < out->group_count; i++) {
        if (labels[i] < 2) continue;
        proxy_migration_legacy_group *g = &out->groups[i];
        char *label = aliases[i] > 1 ? sqlite3_mprintf("%s (%s / %s)", g->label, accounts[i], rows[g->routes[0]].name)
                                    : sqlite3_mprintf("%s (%s)", g->label, accounts[i]);
        if (!label) return SQLITE_NOMEM;
        sqlite3_free(g->label);
        g->label = label;
    }
    return SQLITE_OK;
}

void proxy_migration_free_groups(proxy_migration_legacy_groups *out) {
    for (size_t i = 0; i < out->group_count; i++) {
        sqlite3_free(out->groups[i].id);
        sqlite3_free(out->groups[i].label);
        free(out->groups[i].routes);
    }
    free(out->groups);
    free(out->matched);
    *out = (proxy_migration_legacy_groups){0};
}

int proxy_migration_group_routes(const json_t *routes, const json_t *account_kinds, proxy_migration_legacy_groups *out) {
    *out = (proxy_migration_legacy_groups){0};
    size_t n = json_array_size(routes);
    if (n > 128) return SQLITE_CONSTRAINT;
    if (!n) return SQLITE_OK;
    route_match *rows = calloc(n, sizeof(*rows));
    out->groups = calloc(n, sizeof(*out->groups));
    out->matched = calloc(n, sizeof(*out->matched));
    int rc = SQLITE_NOMEM;
    if (!rows || !out->groups || !out->matched) goto done;
    for (size_t i = 0; i < n; i++) match_route(json_array_get(routes, i), account_kinds, &rows[i]);
    for (size_t i = 0; i < n; i++) {
        route_match *row = &rows[i];
        out->matched[i] = row->entry ? &row->entry->info : profile_by_name(row);
        int explicit = *row->explicit_id != '\0';
        int merge = explicit || merge_inferred(rows, n, i);
        size_t j = 0;
        if (merge) {
            while (j < i && !same_bucket(row, &rows[j])) j++;
        } else {
            j = i;
        }
        if (j < i) {
            row->group = rows[j].group;
            proxy_migration_legacy_group *g = &out->groups[row->group];
            g->routes[g->route_count++] = i;
            if (explicit && !strcmp(row->explicit_id, row->name)) {
                sqlite3_free(g->label);
                g->label = sqlite3_mprintf("%s", row->label);
                if (!g->label) goto done;
            }
            continue;
        }
        size_t capacity = 1;
        if (merge) {
            for (j = i + 1; j < n; j++) if (same_bucket(row, &rows[j])) capacity++;
        }
        int collision = 0;
        if (!explicit) {
            for (j = 0; j < n; j++) {
                if (*rows[j].explicit_id && !strcmp(row->name, rows[j].explicit_id)) collision = 1;
            }
        }
        row->group = out->group_count++;
        proxy_migration_legacy_group *g = &out->groups[row->group];
        g->id = sqlite3_mprintf("%s%s", collision ? "route:" : "", explicit ? row->explicit_id : row->name);
        const char *label = row->label;
        if (!explicit && merge) label = !strcmp(row->primary->info.id, "chatgpt") ? "ChatGPT" : row->primary->info.label;
        g->label = sqlite3_mprintf("%s", label);
        g->routes = calloc(capacity, sizeof(*g->routes));
        if (!g->id || !g->label || !g->routes) goto done;
        g->routes[g->route_count++] = i;
    }
    rc = distinguish_chatgpt(out, rows);
done:
    free(rows);
    if (rc != SQLITE_OK) proxy_migration_free_groups(out);
    return rc;
}

/* v11 recognizes exact old defaults only. In particular neither Cursor nor
 * OpenCode Go used its previous picker label as a stored default. */
static const struct { const char *id, *old_label, *new_label; } label_changes[] = {
    {"agy-bin", "Antigravity personal subscription", "Antigravity"},
    {"anthropic", "Anthropic API", "Anthropic"},
    {"bedrock", "AWS Bedrock", "Bedrock"},
    {"chatgpt", "ChatGPT plan", "ChatGPT"},
    {"chatgpt-backend", "ChatGPT plan usage and dictation", "ChatGPT Usage & Dictation"},
    {"chatgpt-openai", "ChatGPT OAuth embeddings and live (billing unspecified)", "ChatGPT Embeddings & Live"},
    {"claude-bin", "Claude Code plan", "Claude Code"},
    {"cloudflare-clef", "Cloudflare Workers AI Clef", "Cloudflare Clef"},
    {"copilot", "GitHub Copilot plan", "GitHub Copilot"},
    {"gemini", "Google Gemini", "Gemini"},
    {"grok", "Grok plan", "Grok"},
    {"grok-bin", "Grok CLI plan", "Grok CLI"},
    {"jina", "Jina embeddings", "Jina"},
    {"openai", "OpenAI API", "OpenAI"},
    {"openai-compatible", "OpenAI-compatible server", "OpenAI-compatible"},
    {"perplexity", "Perplexity Search", "Perplexity"},
    {"typesafe", "TypeSafe (Jev)", "TypeSafe"},
    {"voyage", "Voyage embeddings", "Voyage"},
    {"xai", "xAI API", "xAI"},
};

static int valid_label_row(const json_t *row, const char *first, const char *second) {
    if (json_is_null(row)) return 1;
    if (!json_is_object(row)) return 0;
    const char *key;
    json_t *value;
    json_object_foreach((json_t *)row, key, value) {
        if ((migration_equal_fold(key, first) || (second && migration_equal_fold(key, second))) &&
            !json_is_null(value) && !json_is_string(value)) return 0;
    }
    return 1;
}

int proxy_migration_labels_patch_v11(const json_t *document, json_t **patch) {
    *patch = NULL;
    if (json_is_null(document)) return SQLITE_OK;
    if (!json_is_object(document)) return SQLITE_MISMATCH;
    const char *key;
    json_t *value;
    /* Decode every recognized field; a malformed label on an otherwise
     * untouched provider must still fail, as in Go's partial struct decode. */
    json_object_foreach((json_t *)document, key, value) {
        if (json_is_null(value)) continue;
        if (migration_equal_fold(key, "routes")) {
            if (!json_is_array(value)) return SQLITE_MISMATCH;
            size_t i;
            json_t *route;
            json_array_foreach(value, i, route) {
                if (!valid_label_row(route, "profile", "provider")) return SQLITE_MISMATCH;
            }
        } else if (migration_equal_fold(key, "providers")) {
            if (!json_is_object(value)) return SQLITE_MISMATCH;
            const char *id;
            json_t *provider;
            json_object_foreach(value, id, provider) {
                (void)id;
                if (!valid_label_row(provider, "label", NULL)) return SQLITE_MISMATCH;
            }
        }
    }
    const json_t *routes = raw_field(document, "routes");
    const json_t *providers = raw_field(document, "providers");
    json_t *labels = NULL;
    size_t i;
    json_t *route;
    json_array_foreach(routes, i, route) {
        const char *id = text(field(route, "provider"));
        const json_t *label = field(json_object_get(providers, id), "label");
        const json_t *profile = field(route, "profile");
        for (size_t j = 0; j < COUNT(label_changes); j++) {
            if (!equals_text(profile, label_changes[j].id) || !equals_text(label, label_changes[j].old_label)) continue;
            if (!labels) labels = json_object();
            json_t *delta = json_pack("{s:s}", "label", label_changes[j].new_label);
            if (!labels || !delta) {
                json_decref(delta);
                json_decref(labels);
                return SQLITE_NOMEM;
            }
            if (json_object_set_new(labels, id, delta)) {
                json_decref(labels);
                return SQLITE_NOMEM;
            }
            break;
        }
    }
    if (labels) {
        *patch = json_object();
        if (!*patch) {
            json_decref(labels);
            return SQLITE_NOMEM;
        }
        if (json_object_set_new(*patch, "providers", labels)) {
            json_decref(*patch);
            *patch = NULL;
            return SQLITE_NOMEM;
        }
    }
    return SQLITE_OK;
}

/* Validation-only subset of the pinned current proxyprofile catalog. Provider
 * bindings can confer inference capability even without a providerspec type. */
#define INFERENCE(name) {name, "", "inference", name, "", "", "", 1, 0}
#define OTHER(name, parent, family) {name, parent, family, "", "", "", "", 0, 0}
static const proxy_migration_current_profile profiles[] = {
    INFERENCE("anthropic"),
    INFERENCE("openai"),
    INFERENCE("chatgpt"),
    OTHER("chatgpt-backend", "chatgpt", "inference"),
    OTHER("chatgpt-openai", "chatgpt", "inference"),
    INFERENCE("grok"),
    INFERENCE("copilot"),
    INFERENCE("gemini"),
    OTHER("gemini-live", "gemini", "inference"),
    INFERENCE("openrouter"),
    INFERENCE("xai"),
    INFERENCE("venice"),
    INFERENCE("nearai"),
    INFERENCE("sambanova"),
    INFERENCE("obscurify"),
    INFERENCE("zen"),
    INFERENCE("opencode-go"),
    OTHER("opencode-go-messages", "", "inference"),
    OTHER("opencode-go-gemini", "", "inference"),
    INFERENCE("bedrock"),
    INFERENCE("ollama"),
    INFERENCE("vllm"),
    {"openai-compatible", "", "inference", "openai_compatible", "", "", "", 1, 0},
    INFERENCE("claude-bin"),
    {"cursor-bin", "", "inference", "cursor-bin", "", "", "", 1, 1},
    {"cursor-bin-agent", "", "inference", "", "", "", "", 0, 1},
    {"cursor-bin-repo", "", "inference", "", "", "", "", 0, 1},
    {"grok-bin", "grok", "inference", "grok-bin", "", "", "", 1, 0},
    INFERENCE("agy-bin"),
    {"vibe-bin", "", "inference", "vibe-bin", "", "", "", 1, 1},
    OTHER("elevenlabs", "", "media"),
    OTHER("flux", "", "media"),
    OTHER("jina", "", "embeddings"),
    OTHER("jina-reader", "jina", "embeddings"),
    OTHER("voyage", "", "embeddings"),
    {"openai-embeddings", "", "embeddings", "", "openai_compatible", "", "", 0, 0},
    {"typesafe", "", "classification", "", "", "typesafe", "/v1/systemone", 0, 0},
    {"openai-decisions", "", "classification", "", "", "openai", "/decisions", 0, 0},
    {"cloudflare-clef", "", "classification", "", "", "cloudflare", "", 0, 0},
    {"mistral", "", "inference", "", "", "", "", 1, 0},
    OTHER("exa", "", "search"),
    OTHER("exa-mcp", "exa", "search"),
    OTHER("brave", "", "search"),
    OTHER("tavily", "", "search"),
    OTHER("perplexity", "", "search"),
    OTHER("parallel", "", "search"),
    OTHER("youcom", "", "search"),
    OTHER("keenable", "", "search"),
    OTHER("sofya", "", "search"),
};
#undef INFERENCE
#undef OTHER

const proxy_migration_current_profile *proxy_migration_profile_by_id(const char *id) {
    for (size_t i = 0; i < COUNT(profiles); i++)
        if (!strcmp(id, profiles[i].id)) return &profiles[i];
    return NULL;
}

const char *proxy_migration_builtin_provider_type(const char *id) {
    const proxy_migration_current_profile *p = proxy_migration_profile_by_id(id);
    /* providerspec.Lookup excludes the generic custom spec. */
    return p && !strcmp(p->id, p->provider) ? p->provider : NULL;
}

int proxy_migration_preset_builtin(const char *id) {
    return proxy_migration_builtin_provider_type(id) != NULL;
}

int proxy_migration_profile_client_type(const char *type) {
    if (!*type) return 0;
    for (size_t i = 0; i < COUNT(profiles); i++)
        if (!strcmp(type, profiles[i].provider)) return !profiles[i].gated;
    return 0;
}
