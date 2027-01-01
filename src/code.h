#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <jansson.h>

#define CM_MAX_OUT 32768
#define CM_MAX_STATE 65536
#define CM_MAX_CODE 65536
#define CM_MAX_PACKET 131072

// Literal --tools opt-ins. The parent must also check the live native registry.
#define CM_READ_FILE UINT32_C(1)
#define CM_READ_GREP UINT32_C(2)
#define CM_READ_GLOB UINT32_C(4)
#define CM_READ_MASK (CM_READ_FILE | CM_READ_GREP | CM_READ_GLOB)

#define CM_MAX_REQUEST 8192 // wire bytes, including the 'Q' tag
#define CM_MAX_REQUEST_DEPTH 32
#define CM_MAX_REPLY 16384 // encoded bytes per reply, excluding any terminator
#define CM_MAX_REPLY_TEXT 8192 // UTF-8 bytes before JSON encoding
#define CM_MAX_CALLS 16
#define CM_MAX_REPLY_TOTAL 65536 // encoded reply bytes per cell

// One reply at a time. The parent writes len/data then release-publishes id.
// The child has only a read-only mapping: acquire-load id and copy the reply
// before sending another request. Only the parent may create/publish mailboxes.
struct cm_reply {
    _Atomic uint32_t id;
    uint32_t len;
    char data[CM_MAX_REPLY];
};

// Parent: create owned RW and RO mappings (caller munmaps), 0 on success.
// Only RO may survive the fork into the child. No mailbox FD survives setup.
int cm_reply_open(struct cm_reply **rw, const struct cm_reply **ro);
void cm_reply_publish(struct cm_reply *rw, uint32_t id, const char *wire, size_t len);

// Child only. Evaluate after installing descriptor, syscall and environment
// isolation. Broker inputs are immutable; pure cells have no reply mapping.
#ifdef __linux__
#define CM_ISOLATION_AVAILABLE 1
#else
#define CM_ISOLATION_AVAILABLE 0
#endif
#define CM_ISOLATION_ERROR "Code Mode needs the Linux seccomp sandbox and is unavailable on this platform"
int cm_isolate(int outfd); // install no_new_privs, rlimits + seccomp. 0 OK
char *cm_eval(const char *code, const char *snapshot, unsigned timeout_ms,
              const char *roster_json, const struct cm_reply *reply,
              bool bridged); // owned JSON packet or NULL

// Parent only below. Returned JSON is owned; state is replaced on commit.
// Validate borrowed args before dispatch; NULL on success, otherwise static error text.
const char *cm_validate(const char *name, json_t *args);
// Validate a terminal {ok:bool,output:string,writes:object,error:string} packet.
json_t *cm_packet(const char *bytes, size_t length);
// Validate a tagged broker request for the exact expected id; NULL on failure.
json_t *cm_request(const char *wire, size_t len, uint32_t expected);
// Atomic merge writes into state, null means DELETE. Return 0 on success,
// nonzero leaves state unchanged.
int cm_commit(json_t **state, json_t *writes);
// Summary includes status, cell_id, output and error strings, utf8 limit on output.
json_t *cm_receipt(const char *status, const char *id, const char *output, const char *error, unsigned max_output_tokens);

// Live-registry roster and read-only dispatch; no generic native operation.
json_t *cm_lt_describe(uint32_t mask);
char *cm_lt_invoke(uint32_t mask, const char *name, json_t *args, const char **err); // owned text or NULL; err is borrowed
char *cm_tool_reply(const char *text, bool is_error, bool timed_out); // owned bounded JSON wire or NULL

// Cooperative deadline and interruption scope for one parent native call.
void cm_local_begin(uint64_t monotonic_deadline_ms);
void cm_local_end(void);
uint64_t cm_local_deadline_ms(void); // 0 outside scope
bool cm_local_stop(void); // false outside scope

uint64_t term_code_run(const uint8_t *name, size_t n, const uint8_t *args, size_t len,
                       uint64_t read_mask, uint64_t budget_ms, uint8_t *out, size_t cap);
uint64_t term_code_reset(void);

// Interactive tool bridge, separate from the legacy /code state and grant.
// For each output buffer provide at least 2 * CM_MAX_PACKET bytes. A callback
// receipt is private to the native pump, never a provider tool response. Only
// an admitted, currently claimed callback may be resolved or detached.
uint64_t term_code_bridge_run(const uint8_t *name, size_t n, const uint8_t *args, size_t len,
                           const uint8_t *roster, size_t roster_len, uint64_t epoch,
                           uint64_t budget_ms, uint8_t *out, size_t cap);
uint64_t term_code_bridge_resolve(const uint8_t *cell_id, size_t len, uint64_t epoch,
                               uint64_t request_id, const uint8_t *reply, size_t reply_len,
                               uint8_t *out, size_t cap);
uint64_t term_code_bridge_yield(const uint8_t *cell_id, size_t len, uint64_t epoch,
                             uint64_t request_id, uint8_t *out, size_t cap);
// Revoke, discard all staged data, return the next available epoch.
uint64_t term_code_bridge_reset(void);
