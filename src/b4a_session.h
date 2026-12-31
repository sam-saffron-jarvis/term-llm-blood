#ifndef TERM_B4A_SESSION_H
#define TERM_B4A_SESSION_H

#include <jansson.h>

/* The dispatcher must bind db_path and agent_name from the opted-in interactive
 * profile and obtain an exact human grant before calling run. Neither value is
 * accepted from the model. New JSON reference on success; otherwise static error. */
json_t *b4a_session_spec(const char *name);
json_t *b4a_session_run(const char *name, const char *db_path, const char *agent_name,
                        const json_t *args, const char **err);

#endif
