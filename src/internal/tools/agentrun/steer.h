#ifndef BACKGROUND_STEER_H
#define BACKGROUND_STEER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define BACKGROUND_STEER_ENV "TERM_LLM_BACKGROUND_STEER"
enum { BACKGROUND_STEER_FD = 6, BACKGROUND_STEER_LIMIT = 8192 };
typedef struct background_steer background_steer;

/* One mailbox per launched generation/member. The caller retains the mapping
 * and closes *fd after fork or on failure. Parent submitters must be serialized
 * by the owner, which also resolves the generation before accessing this API. */
background_steer *background_steer_create(int *fd);
/* +1 queued, 0 an instruction is already pending, -1 sealed, -2 invalid. */
int background_steer_submit(background_steer *, const uint8_t *, size_t, uint64_t *sequence);
/* Returns true when sealed. The counters are exact; queued > ack on a
 * sealed mailbox means the last instruction was not applied. */
bool background_steer_state(background_steer *, uint64_t *queued, uint64_t *ack);
void background_steer_seal(background_steer *);
void background_steer_destroy(background_steer *);

/* Call only after the existing private worker gate. An absent marker leaves
 * legacy launches unchanged. A present but invalid descriptor fails closed. */
bool background_steer_child_attach(void);
bool background_steer_attached(void);
uint64_t term_background_steer_child(uint64_t op, uint8_t *out, size_t cap);

#endif
