#pragma once
#include <jansson.h>

/* Private actor ABI. The actor receives no inherited descriptors except
 * stdin (/dev/null), stdout, stderr, the sealed input and the progress pipe. */
enum { NAMED_JOB_INPUT_FD = 3, NAMED_JOB_PROGRESS_FD = 4, NAMED_JOB_FIRST_TEMP_FD = 5, NAMED_JOB_INPUT_LIMIT = 65536 };

int named_job_worker_input(json_t *config);
int named_job_worker_pipe(int fds[2]);
