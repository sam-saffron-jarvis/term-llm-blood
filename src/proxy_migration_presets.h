#pragma once
#include <jansson.h>
#include <stddef.h>

/* Frozen v8 matching metadata. Preset pointers are process-lifetime constants. */
typedef struct {
    const char *id, *label, *kind, *family;
} proxy_migration_legacy_preset;

typedef struct {
    char *id, *label;
    size_t *routes, route_count;
} proxy_migration_legacy_group;

typedef struct {
    proxy_migration_legacy_group *groups;
    size_t group_count;
    const proxy_migration_legacy_preset **matched;
} proxy_migration_legacy_groups;

/* The caller validates legacy shapes and names. Matched includes name fallback. */
int proxy_migration_group_routes(const json_t *routes, const json_t *account_kinds, proxy_migration_legacy_groups *out);
void proxy_migration_free_groups(proxy_migration_legacy_groups *);
const proxy_migration_legacy_preset *proxy_migration_preset_primary(const proxy_migration_legacy_preset *);
int proxy_migration_preset_builtin(const char *);
int proxy_migration_preset_native(const char *);

/* Only old exact defaults qualify. A non-null result is caller-owned. */
int proxy_migration_labels_patch_v11(const json_t *document, json_t **patch);

/* Pinned post-v9 provider-plan validation metadata (not the v8 picker). */
typedef struct {
    const char *id, *parent, *family, *provider;
    const char *embed_provider, *classify_provider, *model_path;
    int inference, gated;
} proxy_migration_current_profile;
const proxy_migration_current_profile *proxy_migration_profile_by_id(const char *);
const char *proxy_migration_builtin_provider_type(const char *);
int proxy_migration_profile_client_type(const char *);
