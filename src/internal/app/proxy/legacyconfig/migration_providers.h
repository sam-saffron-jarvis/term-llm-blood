#pragma once

#include <jansson.h>
#include <sqlite3.h>

/* Rewrites a private, caller-owned v8 JSON document. Discard it on failure.
 * account_kinds maps stored account names to v8 kinds. error is a static,
 * value-free diagnostic; caller owns both document and account_kinds. */
int proxy_migrate_providers(json_t *document, const json_t *account_kinds,
                          int *claude_renamed, const char **error);

/* Go's typed hint decode and omitempty encode. comparison retains distinctions
 * used by Go's DeepEqual for conflicting alias hints; wire is stored in v9. */
int proxy_migration_hint(const json_t *raw, json_t **comparison, json_t **wire);
int proxy_migration_validate_hint(const json_t *wire);

int proxy_client_config_normalize(const json_t *, json_t **);
