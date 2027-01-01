#pragma once
#include <jansson.h>
#include <stddef.h>
#include <stdint.h>

#define CM_MODULE_REQUEST 32768
#define CM_MODULE_CHUNK 16384
#define CM_MODULE_CALLS 4096
#define CM_MODULE_BYTES (1024 * 1024)

// Parent only. A cell retains the original admission objects by reference;
// replacing or removing one changes its identity without touching the cell.
json_t *cm_modules_capture(uint64_t epoch);
void cm_modules_reset(void);
// Private lookup from frozen snapshots, with current host policy checks.
// No guest-controlled filesystem access or tool dispatch occurs here.
// Reply: '+' normalized name, '=' last source chunk, '~' more, '-' error.
size_t cm_modules_lookup(uint64_t epoch, json_t *captured, json_t *cell_roster,
                         const char *wire, size_t len, char out[CM_MODULE_CHUNK]);
