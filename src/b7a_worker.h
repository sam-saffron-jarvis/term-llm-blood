#pragma once
#include <jansson.h>

/* Private actor ABI. The actor receives no inherited descriptors except
 * stdin (/dev/null), stdout, stderr, the sealed input and the progress pipe. */
enum { B7A_INPUT_FD = 3, B7A_PROGRESS_FD = 4, B7A_FIRST_TEMP_FD = 5, B7A_INPUT_LIMIT = 65536 };

int b7a_worker_input(json_t *config);
int b7a_worker_pipe(int fds[2]);
