#pragma once
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

// A scoped native call stages parts until it returns a successful tool result.
// The ID is borrowed from the broker envelope until tool_media_end.
void tool_media_begin(const char *id);
bool tool_media_end(bool success, const char **err);
int tool_attach_detail(const char *mime, const unsigned char *data, size_t len,
                       const char *detail, uint64_t pixels, const char **err);
char *tool_enrich(const char *body, const char **err);
void tool_media_close(void);

// Trusted host helpers. Code Mode validates decoded bytes before reusing the
// same request-local attachment projection as the approved view_image tool.
#include <jansson.h>
json_t *tool_media_take(const char *id);
int tool_attach_base64(const char *mime, const char *encoded, size_t len, const char **err);
