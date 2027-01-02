#ifndef TERM_CONFIG_SCALAR_H
#define TERM_CONFIG_SCALAR_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define CONFIG_SCALAR_LIMIT (1024u * 1024u)

/* Caller owns all strings. A key is an array of 1..4 nonempty NUL-terminated
 * path segments. The FFI accepts only keys selected by the Blood CLI. */
typedef struct {
    const char *part[4];
    size_t count;
} config_scalar_key;

typedef struct config_scalar_file config_scalar_file;
/* On success returns an open handle, with original bytes (non-NULL even for
 * empty files) valid until end. A missing file is allowed only for write. */
config_scalar_file *config_scalar_begin(const char *path, bool write_mode, const char **data, size_t *len);
bool config_scalar_commit(config_scalar_file *file, const char *data, size_t len);
void config_scalar_end(config_scalar_file *file);

typedef enum { CONFIG_SCALAR_REPLACE, CONFIG_SCALAR_BLOCK, CONFIG_SCALAR_FLOW, CONFIG_SCALAR_APPEND, CONFIG_SCALAR_READ_ONLY } config_scalar_action;
typedef struct {
    config_scalar_action action;
    size_t start, end; /* editable span [start,end) for CONFIG_SCALAR_REPLACE; equal for insertion;
                       * unused for CONFIG_SCALAR_READ_ONLY */
    size_t depth;      /* number of matched keys: count for a scalar, 0 for new document */
    size_t indent;     /* block mapping indentation in spaces */
    bool nonempty;     /* flow mapping already has elements */
    char value[1025];  /* NUL-terminated decoded scalar for CONFIG_SCALAR_REPLACE or CONFIG_SCALAR_READ_ONLY */
} config_scalar_site;
/* Scan the whole document. Missing key -> valid insertion site. Unsupported
 * syntax or conflicting shape -> false. CONFIG_SCALAR_APPEND = empty/comment-only.
 * CONFIG_SCALAR_READ_ONLY = a decoded scalar without a safe replacement span. */
bool config_scalar_scan(const char *data, size_t len, const config_scalar_key *key, config_scalar_site *site);
/* Produce newly allocated bytes; caller frees. encoded is NUL-terminated.
 * CONFIG_SCALAR_READ_ONLY is not a patchable action. */
bool config_scalar_patch(const char *data, size_t len, const config_scalar_key *key, const config_scalar_site *site,
               const char *encoded, char **result, size_t *result_len);
uint64_t term_config_scalar_edit(const uint8_t *path, size_t path_len, const uint8_t *key, size_t key_len,
                       const uint8_t *encoded, size_t encoded_len, uint8_t *out, size_t cap);
#endif
