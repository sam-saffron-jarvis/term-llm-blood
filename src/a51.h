#ifndef TERM_A51_H
#define TERM_A51_H
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#define A51_LIMIT (1024u * 1024u)

/* Caller owns all strings. A key is an array of 1..3 nonempty NUL-terminated
 * path segments. The FFI accepts only keys selected by the Blood CLI. */
typedef struct {
    const char *part[3];
    size_t count;
} a51_key;

typedef struct a51_file a51_file;
/* On success returns an open handle, with original bytes (non-NULL even for
 * empty files) valid until end. A missing file is allowed only for write. */
a51_file *a51_begin(const char *path, bool write_mode, const char **data, size_t *len);
bool a51_commit(a51_file *file, const char *data, size_t len);
void a51_end(a51_file *file);

typedef enum { A51_REPLACE, A51_BLOCK, A51_FLOW, A51_APPEND, A51_READ_ONLY } a51_action;
typedef struct {
    a51_action action;
    size_t start, end; /* editable span [start,end) for A51_REPLACE; equal for insertion;
                       * unused for A51_READ_ONLY */
    size_t depth;      /* number of matched keys: count for a scalar, 0 for new document */
    size_t indent;     /* block mapping indentation in spaces */
    bool nonempty;     /* flow mapping already has elements */
    char value[1025];  /* NUL-terminated decoded scalar for A51_REPLACE or A51_READ_ONLY */
} a51_site;
/* Scan the whole document. Missing key -> valid insertion site. Unsupported
 * syntax or conflicting shape -> false. A51_APPEND = empty/comment-only.
 * A51_READ_ONLY = a decoded scalar without a safe replacement span. */
bool a51_scan(const char *data, size_t len, const a51_key *key, a51_site *site);
/* Produce newly allocated bytes; caller frees. encoded is NUL-terminated.
 * A51_READ_ONLY is not a patchable action. */
bool a51_patch(const char *data, size_t len, const a51_key *key, const a51_site *site,
               const char *encoded, char **result, size_t *result_len);
uint64_t term_a51_edit(const uint8_t *path, size_t path_len, const uint8_t *key, size_t key_len,
                       const uint8_t *encoded, size_t encoded_len, uint8_t *out, size_t cap);
#endif
