#ifndef BUILD_RUNNER_H
#define BUILD_RUNNER_H

#include <stdbool.h>
#include <jansson.h>

/* One `python3 <visible/relative.py>` command; no shell syntax. */
bool build_test_command_valid(const char *command);

/* root_fd is a borrowed, pinned PRIVATE copy root. Both strings must match
 * verbatim. The caller must reject embedded NULs at the JSON boundary. This
 * returns an owned result object (NULL on allocation failure). */
json_t *build_test_run(int root_fd, const char *approved, const char *requested);

#endif
