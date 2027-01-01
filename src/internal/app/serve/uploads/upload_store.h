#ifndef WEB_UPLOAD_STORE_H
#define WEB_UPLOAD_STORE_H

#include <jansson.h>
#include <stddef.h>
#include <stdint.h>

#define WEB_UPLOAD_ID_CAP 48u
#define WEB_UPLOAD_MAX_BYTES (64u * 1024u)
#define WEB_UPLOAD_MAX_COUNT 4u

// All calls run on the web request thread. Owner comes from the immutable
// server binding, never the request. PUT returns HTTP status, 201 on success.
int web_upload_store_put(const char *owner, const char *name, const char *mime, const void *bytes,
                  size_t len, char id[WEB_UPLOAD_ID_CAP]);

// Validate a pending batch for this owner. Preview returns hydrated JSON
// without changing the IDs. Consume rechecks the entire batch and binds it
// atomically to the reserved session, returning {} or 0 on failure.
uint64_t web_upload_pending(const char *owner, int consume, const uint8_t *data, size_t len,
                     uint8_t *out, size_t cap);

// Owned JSON reference (or NULL), available only for the committed session.
// The caller must verify it against the persisted attachment metadata.
json_t *web_upload_store_attachment(const char *owner, const char *session, const char *id);

#endif
