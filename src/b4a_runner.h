#ifndef B4A_RUNNER_H
#define B4A_RUNNER_H

#include <stdbool.h>
#include <jansson.h>

#define B4A_RUNNER_INPUT_MAX (64u * 1024u)
#define B4A_RUNNER_TIMEOUT_MAX 60

typedef struct B4ARunner B4ARunner;

/* Trusted installed declarations only. No model argument may populate any
 * of these fields. Validate declarations before adding them to the roster. */
bool b4a_runner_declaration_valid(const char *key, const char *tool_name,
                                  const char *script, const json_t *env,
                                  int timeout_seconds);
B4ARunner *b4a_runner_pin(const char *root, const char *key, const char *tool_name,
                          const char *script, const json_t *env,
                          int timeout_seconds, const char **err);
/* Borrowed SHA-256 of approved main/sibling sources, for the terminal prompt. */
const char *b4a_runner_identity(const B4ARunner *runner);
/* Only after exact human approval. Single-use even after error. The caller
 * binds exact_json to the approval and receives owned stdout or static err. */
char *b4a_runner_call(B4ARunner *runner, const char *exact_json, const char **err);
void b4a_runner_free(B4ARunner *runner);

#endif
