#ifndef B4A_SCHEMA_H
#define B4A_SCHEMA_H
#include <jansson.h>

/* Fixed diagnostic on error, NULL on success. Strict JSON decoding (including
 * rejecting duplicate keys) is the host's responsibility before these calls. */
const char *b4a_schema_check(const json_t *schema);
const char *b4a_schema_validate(const json_t *schema, const json_t *args);
#endif
