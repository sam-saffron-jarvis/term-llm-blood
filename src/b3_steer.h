#ifndef B3_STEER_H
#define B3_STEER_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#define B3_STEER_ENV "TERM_LLM_B3_STEER"
enum { B3_STEER_FD = 6, B3_STEER_LIMIT = 8192 };
typedef struct b3_steer b3_steer;

/* One mailbox per launched generation/member. The caller retains the mapping
 * and closes *fd after fork or on failure. Parent submitters must be serialized
 * by the owner, which also resolves the generation before accessing this API. */
b3_steer *b3_steer_create(int *fd);
/* +1 queued, 0 an instruction is already pending, -1 sealed, -2 invalid. */
int b3_steer_submit(b3_steer *, const uint8_t *, size_t, uint64_t *sequence);
/* Returns true when sealed. The counters are exact; queued > ack on a
 * sealed mailbox means the last instruction was not applied. */
bool b3_steer_state(b3_steer *, uint64_t *queued, uint64_t *ack);
void b3_steer_seal(b3_steer *);
void b3_steer_destroy(b3_steer *);

/* Call only after the existing private worker gate. An absent marker leaves
 * legacy launches unchanged. A present but invalid descriptor fails closed. */
bool b3_steer_child_attach(void);
bool b3_steer_attached(void);
uint64_t term_b3_steer_child(uint64_t op, uint8_t *out, size_t cap);

#endif
