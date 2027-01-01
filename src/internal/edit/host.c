#include "internal/tools/local_tools.h"

#include <limits.h>
#include <stdlib.h>
#include <string.h>

enum {
    EDIT_LIMIT = 256 * 1024,
    EDIT_SLOTS = 8,
    CONTEXT_LIMIT = 128 * 1024,
    // A JSON encoder can use six bytes per input byte (e.g. \u000a).
    EDIT_JSON_LIMIT = 6 * (3 * EDIT_LIMIT) + 128
};

typedef struct {
    ToolEditSnapshot *snapshot;
    char *pending;
    size_t pending_len;
} EditSlot;

// Owned only by the standalone edit command; not reachable via local tools.
static EditSlot slots[EDIT_SLOTS];
static size_t slot_count;

static void edit_reset(void) {
    while (slot_count) {
        EditSlot *slot = &slots[--slot_count];
        tool_snapshot_close(slot->snapshot);
        free(slot->pending);
        *slot = (EditSlot){0};
    }
}

static bool edit_snapshot_alias(const ToolEditSnapshot *opened) {
    for (size_t i = 0; i < slot_count; ++i) {
        if (tool_snapshot_same(slots[i].snapshot, opened)) return true;
    }
    return false;
}

static uint64_t edit_result(uint8_t *out, size_t cap, uint8_t status,
                            const char *bytes, size_t len) {
    if (len > EDIT_LIMIT || len >= cap) return 0;
    if (len) memcpy(out + 1, bytes, len);
    out[0] = status;
    return len + 1;
}

static uint64_t edit_error(uint8_t *out, size_t cap, const char *message) {
    const char *fallback = "native edit operation failed";
    if (!message || !*message) message = fallback;
    size_t len = 0;
    for (; message[len]; ++len) {
        unsigned char c = (unsigned char)message[len];
        if (c < 32 || c > 126 || len == EDIT_LIMIT) {
            message = fallback;
            len = strlen(message);
            break;
        }
    }
    return edit_result(out, cap, '-', message, len);
}

static bool edit_text(const char *bytes, size_t len) {
    if (memchr(bytes, '\0', len)) return false;
    // Use the existing JSON library's strict UTF-8 validator for raw slices.
    json_t *string = json_stringn(bytes, len);
    if (!string) return false;
    json_decref(string);
    return true;
}

static bool edit_path_syntax(const char *path, size_t len) {
    if (!len || len >= PATH_MAX || strpbrk(path, "*?[]")) return false;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = (unsigned char)path[i];
        if (c < 32 || c == 127 ||
            (c == 0xc2 && i + 1 < len && (unsigned char)path[i + 1] >= 0x80 &&
             (unsigned char)path[i + 1] <= 0x9f)) return false;
    }
    return true;
}

static uint64_t edit_read(const char *bytes, size_t len, bool snapshot,
                          uint8_t *out, size_t cap) {
    if (snapshot && slot_count == EDIT_SLOTS)
        return edit_error(out, cap, "edit snapshot limit reached");
    if (!len || len >= PATH_MAX)
        return edit_error(out, cap, "edit path is empty or exceeds path limit");
    if (!edit_text(bytes, len))
        return edit_error(out, cap, "edit path must be UTF-8 and contain no NUL");
    char path[PATH_MAX];
    memcpy(path, bytes, len);
    path[len] = '\0';
    if (!edit_path_syntax(path, len))
        return edit_error(out, cap, "edit path must be literal and contain no control characters");

    const char *err = NULL;
    char *original = NULL;
    size_t count = 0;
    size_t limit = snapshot ? EDIT_LIMIT : CONTEXT_LIMIT;
    ToolEditSnapshot *opened = NULL;
    if (snapshot) {
        opened = tool_snapshot_open(path, limit, &original, &count, &err);
        if (!opened) {
            free(original);
            return edit_error(out, cap, err);
        }
    } else {
        // Keep the same checked read and link restrictions as the target,
        // but validate under read scope and retain no writable snapshot.
        original = tool_edit_context_load(path, limit, &count, &err);
        if (!original) return edit_error(out, cap, err);
    }

    uint64_t result;
    if (!original || count > limit || !edit_text(original, count)) {
        result = edit_error(out, cap, "edit file must be bounded UTF-8 text without NUL");
    } else if (opened && edit_snapshot_alias(opened)) {
        result = edit_error(out, cap, "duplicate edit target refers to the same file");
    } else if (count >= cap) {
        result = edit_error(out, cap, "edit result exceeds output capacity");
    } else {
        result = edit_result(out, cap, '+', original, count);
        if (opened) {
            slots[slot_count++].snapshot = opened;
            opened = NULL;
        }
    }
    free(original);
    if (opened) tool_snapshot_close(opened);
    return result;
}

static const char *edit_json_string(json_t *obj, const char *key, size_t limit,
                                    size_t *len) {
    json_t *value = json_object_get(obj, key);
    if (!json_is_string(value)) return NULL;
    const char *bytes = json_string_value(value);
    *len = json_string_length(value);
    return *len <= limit && !memchr(bytes, '\0', *len) ? bytes : NULL;
}

static uint64_t edit_transform(const char *bytes, size_t len, bool diff,
                               uint8_t *out, size_t cap) {
    if (!len || len > EDIT_JSON_LIMIT || memchr(bytes, '\0', len))
        return edit_error(out, cap, "invalid or oversized edit JSON");
    json_t *obj = json_loadb(bytes, len, JSON_REJECT_DUPLICATES, NULL);
    const char *err = "invalid edit JSON fields";
    size_t count = 0;
    char *result = NULL;
    if (json_is_object(obj) && json_object_size(obj) == 3) {
        size_t before_n, operand_n, change_n;
        const char *before = edit_json_string(obj, "before", EDIT_LIMIT, &before_n);
        const char *operand = edit_json_string(obj, diff ? "label" : "search",
                                              diff ? PATH_MAX - 1 : EDIT_LIMIT, &operand_n);
        const char *change = edit_json_string(obj, diff ? "patch" : "replacement",
                                             EDIT_LIMIT, &change_n);
        if (before && operand && operand_n && change) {
            if (diff && change_n && edit_path_syntax(operand, operand_n)) {
                err = NULL;
                result = tool_diff_preview(operand, before, before_n, change, change_n, &count, &err);
            } else if (!diff) {
                err = NULL;
                result = tool_edit_exact(before, before_n, operand, operand_n, change, change_n, &count, &err);
            }
        }
    }
    json_decref(obj);
    if (!result) return edit_error(out, cap, err);

    uint64_t written;
    if (count > EDIT_LIMIT || count >= cap)
        written = edit_error(out, cap, "proposed file exceeds edit output limit");
    else if (!edit_text(result, count))
        written = edit_error(out, cap, "proposed file must be UTF-8 text without NUL");
    else
        written = edit_result(out, cap, '+', result, count);
    free(result);
    return written;
}

static uint64_t edit_stage(const char *bytes, size_t len, uint8_t *out, size_t cap) {
    if (!len || bytes[0] < '0' || bytes[0] > '9')
        return edit_error(out, cap, "edit stage requires an ASCII slot digit");
    size_t index = (size_t)(bytes[0] - '0');
    if (index >= slot_count)
        return edit_error(out, cap, "edit stage requires an existing snapshot slot");
    EditSlot *slot = &slots[index];
    if (slot->pending) return edit_error(out, cap, "edit snapshot slot is already staged");

    --len;
    bytes = len ? bytes + 1 : "";
    if (len > EDIT_LIMIT || !edit_text(bytes, len))
        return edit_error(out, cap, "approved edit must be bounded UTF-8 text without NUL");
    char *pending = malloc(len + 1);
    if (!pending) return edit_error(out, cap, "cannot allocate staged edit text");
    memcpy(pending, bytes, len);
    pending[len] = '\0';
    slot->pending = pending;
    slot->pending_len = len;
    return edit_result(out, cap, '+', "", 0);
}

static int edit_save_batch(const char **err) {
    ToolEditSnapshot *snapshots[EDIT_SLOTS];
    const char *pending[EDIT_SLOTS];
    size_t lengths[EDIT_SLOTS];
    for (size_t i = 0; i < slot_count; ++i) {
        snapshots[i] = slots[i].snapshot;
        pending[i] = slots[i].pending;
        lengths[i] = slots[i].pending_len;
    }
    return tool_snapshot_save_batch(snapshots, pending, lengths, slot_count, err);
}

static uint64_t edit_commit(const char *bytes, size_t len, bool batch,
                            uint8_t *out, size_t cap) {
    const char *err = NULL;
    int saved = -1;
    if (batch && len)
        err = "edit batch requires an empty payload";
    else if (!slot_count)
        err = "no active edit snapshot";
    else if (batch)
        saved = edit_save_batch(&err);
    else if (slot_count != 1 || slots[0].pending)
        err = "edit commit requires one unstaged snapshot";
    else if (len > EDIT_LIMIT || !edit_text(bytes, len))
        err = "approved edit must be bounded UTF-8 text without NUL";
    else
        saved = tool_snapshot_save(slots[0].snapshot, bytes, len, &err);
    edit_reset();
    return saved == 0 ? edit_result(out, cap, '+', "", 0) : edit_error(out, cap, err);
}

uint64_t term_edit(const uint8_t *operation, size_t olen, const uint8_t *payload,
                   size_t plen, uint8_t *out, size_t cap) {
    if (!operation || !olen || olen > 8 || memchr(operation, '\0', olen)) {
        if (!out || !cap) return 0;
        return edit_error(out, cap, "invalid native edit request");
    }
    char op[9];
    memcpy(op, operation, olen);
    op[olen] = '\0';
    bool reset = !strcmp(op, "reset");
    bool batch = !strcmp(op, "batch");
    bool commit = !strcmp(op, "commit");
    if (!out || !cap || (!payload && plen)) {
        if (reset || batch || commit) edit_reset();
        if (!out || !cap) return 0;
        return edit_error(out, cap, "invalid native edit request");
    }
    const char *bytes = plen ? (const char *)payload : "";

    if (!strcmp(op, "snapshot")) return edit_read(bytes, plen, true, out, cap);
    if (!strcmp(op, "context")) return edit_read(bytes, plen, false, out, cap);
    if (!strcmp(op, "replace")) return edit_transform(bytes, plen, false, out, cap);
    if (!strcmp(op, "udiff")) return edit_transform(bytes, plen, true, out, cap);
    if (!strcmp(op, "stage")) return edit_stage(bytes, plen, out, cap);
    if (batch || commit) return edit_commit(bytes, plen, batch, out, cap);
    if (reset) {
        edit_reset();
        if (plen) return edit_error(out, cap, "edit reset requires an empty payload");
        return edit_result(out, cap, '+', "", 0);
    }
    return edit_error(out, cap, "unknown native edit operation");
}
