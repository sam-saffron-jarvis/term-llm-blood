#pragma once
#include <jansson.h>
#include <stddef.h>

/* Frozen v8 matching metadata. Preset pointers are process-lifetime constants. */
typedef struct {
    const char *id, *label, *kind, *family;
} b8b_legacy_preset;

typedef struct {
    char *id, *label;
    size_t *routes, route_count;
} b8b_legacy_group;

typedef struct {
    b8b_legacy_group *groups;
    size_t group_count;
    const b8b_legacy_preset **matched;
} b8b_legacy_groups;

/* The caller validates legacy shapes and names. Matched includes name fallback. */
int b8b_group_routes(const json_t *routes, const json_t *account_kinds, b8b_legacy_groups *out);
void b8b_free_groups(b8b_legacy_groups *);
const b8b_legacy_preset *b8b_preset_primary(const b8b_legacy_preset *);
int b8b_preset_builtin(const char *);
int b8b_preset_native(const char *);

/* Only old exact defaults qualify. A non-null result is caller-owned. */
int b8b_labels_patch_v11(const json_t *document, json_t **patch);

/* Pinned post-v9 provider-plan validation metadata (not the v8 picker). */
typedef struct {
    const char *id, *parent, *family, *provider;
    const char *embed_provider, *classify_provider, *model_path;
    int inference, gated;
} b8b_current_profile;
const b8b_current_profile *b8b_profile_by_id(const char *);
const char *b8b_builtin_provider_type(const char *);
int b8b_profile_client_type(const char *);
