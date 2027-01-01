#ifndef TERM_BUILD_TEAM_H
#define TERM_BUILD_TEAM_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Descriptor 5 belongs to the trusted worker/broker, not the test. */
#define BUILD_TEAM_EVIDENCE_FD 5
#define BUILD_TEAM_TEST_ENV "TERM_LLM_SWARM_BUILD_TEST"
#define BUILD_TEAM_MEMBER_MAX 2

bool build_team_test_valid(const char *test);
int build_team_evidence_create(void);
bool build_team_child_init(int job_fd, size_t job_size, int evidence_fd, const char *test);
const char *build_team_child_mode(void);
bool build_team_board_allowed(bool write);
size_t build_team_child_dispatch(const char *op, const uint8_t *payload, size_t len,
                              int root_fd, const char *root, uint8_t *out, size_t cap);
size_t build_team_evidence(int baseline, int workspace, int evidence_fd, uint8_t *out, size_t cap);

#endif
