#ifndef TERM_PROFILE_MEMORY_H
#define TERM_PROFILE_MEMORY_H

#include <stdbool.h>
#include <jansson.h>

/* Applies only to the reserved memory_write name in the installed-profile
 * roster. The runner still enforces trusted paths and exact per-call consent. */
bool profile_memory_declaration(const char *key, const char *script,
                            const json_t *env, const json_t *schema);

/* Call after validating the declared JSON schema, before asking for consent.
 * The trusted script implements atomic create/compare-and-replace; the host
 * neither opens memory storage nor changes the approved arguments. */
bool profile_memory_validate(const json_t *args);

#endif
