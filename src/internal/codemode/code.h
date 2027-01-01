#pragma once
#include <stdint.h>
#include <stddef.h>
#include <stdbool.h>
#include <stdatomic.h>
#include <jansson.h>
#include "internal/codemode/modules.h"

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
#define CM_REPLY_HEADER (1 + sizeof(uint32_t)) // macOS tagged bridge reply
#define CM_MAX_REPLY 16384 // encoded bytes per reply, excluding any terminator
#define CM_MAX_REPLY_TEXT 8192 // UTF-8 bytes before JSON encoding
#define CM_MAX_CALLS 16 // legacy local /code supervisor
#define CM_MAX_BRIDGE_CALLS 64
#define CM_MAX_REPLY_TOTAL 65536 // encoded reply bytes per cell

// Append-only payload arena: one immutable, independently published slot per
// request. The sandboxed worker can acquire and copy but cannot write to it.
struct cm_reply_slot {
    _Atomic uint32_t len;
    uint32_t offset;
};
struct cm_reply {
    // Separate synchronous private module response. The sandbox worker can
    // only read this sealed mapping. The next module request acknowledges
    // that it has copied the previous response bytes.
    _Atomic uint32_t module_id;
    uint32_t module_len;
    char module_data[CM_MODULE_CHUNK];
    struct cm_reply_slot slots[CM_MAX_BRIDGE_CALLS];
    uint32_t used; // parent only
    char data[CM_MAX_REPLY_TOTAL];
};

#ifdef __linux__
#include <sys/types.h>
// Parent: create a writable view (caller munmaps) and a sealed CLOEXEC FD.
int cm_reply_open(struct cm_reply **rw, int *fd);
// Clean worker: map the sealed FD read-only and verify it cannot become writable.
const struct cm_reply *cm_reply_map(int fd);
int cm_linux_start(pid_t *pid, int *fd, const char *code, const char *snapshot,
                   const char *roster, int reply_fd, bool bridged);
// Clean worker: cooperative interrupt ahead of the unchanged hard CPU cap.
bool cm_linux_cpu_expired(void);
#endif
int cm_reply_publish(struct cm_reply *rw, uint32_t id, const char *wire, size_t len);

// Child only. Evaluate after installing descriptor, syscall and environment
// isolation. Broker inputs are immutable; pure cells have no reply mapping.
#if defined(__linux__) || defined(__APPLE__)
#define CM_ISOLATION_AVAILABLE 1
#else
#define CM_ISOLATION_AVAILABLE 0
#endif
#define CM_ISOLATION_ERROR "Code Mode is unavailable without a supported OS sandbox"
int cm_isolate(int outfd); // install the OS sandbox and resource limits; 0 on success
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
// Atomic merge writes: null means DELETE, [value] means SET (including JSON null).
// Return 0 on success, nonzero leaves state unchanged.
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
void cm_local_bind_cancel(const _Atomic bool *cancel);
void cm_bridge_shell_allow(bool allow);
bool cm_bridge_shell_pending(void);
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
                           const uint8_t *roster, size_t roster_len, const uint8_t *call_id, size_t call_len, uint64_t epoch,
                           uint64_t budget_ms, uint8_t *out, size_t cap);
uint64_t term_code_bridge_resolve(const uint8_t *cell_id, size_t len, uint64_t epoch,
                               uint64_t request_id, const uint8_t *reply, size_t reply_len,
                               uint8_t *out, size_t cap);
uint64_t term_code_bridge_yield(const uint8_t *cell_id, size_t len, uint64_t epoch,
                             uint64_t request_id, uint8_t *out, size_t cap);
// Revoke, discard all staged data, return the next available epoch.
uint64_t term_code_bridge_reset(void);
