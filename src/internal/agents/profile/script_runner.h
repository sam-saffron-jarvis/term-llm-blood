#ifndef PROFILE_RUNNER_H
#define PROFILE_RUNNER_H

#include <stdbool.h>
#include <jansson.h>

#define PROFILE_RUNNER_INPUT_MAX (64u * 1024u)
#define PROFILE_RUNNER_TIMEOUT_MAX 60

typedef struct ProfileScriptRunner ProfileScriptRunner;

/* Trusted installed declarations only. No model argument may populate any
 * of these fields. Validate declarations before adding them to the roster. */
bool profile_script_decl_valid(const char *key, const char *tool_name,
                                  const char *script, const json_t *env,
                                  int timeout_seconds);
ProfileScriptRunner *profile_runner_pin(const char *root, const char *key, const char *tool_name,
                          const char *script, const json_t *env,
                          int timeout_seconds, const char **err);
/* Borrowed SHA-256 of approved main/sibling sources, for the terminal prompt. */
const char *profile_runner_identity(const ProfileScriptRunner *runner);
/* Only after exact human approval. Single-use even after error. The caller
 * binds exact_json to the approval and receives owned stdout or static err. */
char *profile_runner_call(ProfileScriptRunner *runner, const char *exact_json, const char **err);
void profile_runner_free(ProfileScriptRunner *runner);

#endif
