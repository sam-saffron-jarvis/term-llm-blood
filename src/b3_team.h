#ifndef TERM_B3_TEAM_H
#define TERM_B3_TEAM_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

/* Session-owned, parent event-loop only. Does not call the provider or sleep. */
bool b3_team_busy(void);
size_t b3_team_dispatch(const uint8_t *op, size_t op_len, const uint8_t *payload,
                        size_t len, uint64_t slot, uint8_t *out, size_t cap);

#endif
