#pragma once

#include "internal/codemode/code.h"

#define CM_CELL_ID_SIZE 6
#define CM_LABEL_SIZE (76 * 4 + 1)
#define CM_CALL_ID_SIZE 32
#define CM_DEFAULT_OUTPUT_TOKENS 10000

// Reserve a process-local cell ID. Eviction never makes a stale ID usable again.
int cm_cell_id(char out[CM_CELL_ID_SIZE]);
int cm_call_id(char out[CM_CALL_ID_SIZE]);
void cm_label(json_t *value, char out[CM_LABEL_SIZE]);
bool cm_id_valid(json_t *value);

// Build one page without mutating the terminal receipt. Commit the returned
// cursor only after assembling a complete page and its incremental audit.
json_t *cm_observe_receipt(json_t *source, size_t *offset, unsigned max_tokens,
                           unsigned max_wait, uint64_t elapsed_ms, const char *label);

struct cm_audit {
    json_t *rows[CM_MAX_BRIDGE_CALLS + 1];
    bool dirty[CM_MAX_BRIDGE_CALLS + 1];
};

// Admission fails closed if the attempt cannot receive an audit identity.
int cm_audit_begin(struct cm_audit *audit, uint32_t seq, const char *name);
void cm_audit_finish(struct cm_audit *audit, uint32_t seq,
                     const char *outcome, const char *error, bool is_error);
void cm_audit_reply(struct cm_audit *audit, uint32_t seq, json_t *reply);
bool cm_audit_page(struct cm_audit *audit, json_t *page, bool terminal);
void cm_audit_clear(struct cm_audit *audit);
