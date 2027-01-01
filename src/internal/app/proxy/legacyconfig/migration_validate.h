#pragma once
#include <jansson.h>

/* Validate the decoded v9 output of legacyconfig.Migrate; no lookup or activation. */
int proxy_migration_validate_config(const json_t *document);
