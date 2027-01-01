#pragma once

#include <jansson.h>
#include <stdbool.h>

/* These are for the native builder only. The caller owns the immutable
 * launch grant and pins a private O_PATH root; never take those values from
 * a tool request. The caller serializes calls for each workspace and bounds
 * the JSON before parsing it (with duplicate-key rejection). */
json_t *build_tool_definition(const char *name, const char *approved_test);
bool build_tool_validate(const char *ceiling_csv, const char *approved_test,
                      const char *name, json_t *args, const char **err);

/* Return an owned {status:"ok"|"error"|"refused",text:...} or NULL on OOM.
 * Shell includes the runner's additional trusted test receipt fields. */
json_t *build_tool_call(int rootfd, const char *root, const char *ceiling_csv,
                     const char *approved_test, const char *name, json_t *args);
