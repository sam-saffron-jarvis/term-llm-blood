#include "internal/guardian/guardian.h"
#include <stdio.h>

#define GUARDIAN_MESSAGE_ENTRY 8000
#define GUARDIAN_TOOL_ENTRY 4000
#define GUARDIAN_MESSAGE_TOTAL 40000
#define GUARDIAN_TOOL_TOTAL 40000
#define GUARDIAN_RECENT_NONUSER 40

static const char truncation_tag[] = "\n[... truncated for guardian review ...]";

struct transcript_entry {
    const char *role;
    const char *text;
    size_t text_len;
    char *line;
    size_t line_len;
};

// The UTF-8 encodings of the spaces recognized by Go's strings.TrimSpace.
static size_t space_width(const unsigned char *s, size_t n) {
    if (*s == ' ' || (*s >= '\t' && *s <= '\r')) return 1;
    if (n >= 2 && s[0] == 0xc2 && (s[1] == 0x85 || s[1] == 0xa0)) return 2;
    if (n < 3) return 0;
    if ((s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) ||
        (s[0] == 0xe2 && s[1] == 0x80 &&
         ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) ||
        (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) ||
        (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80)) return 3;
    return 0;
}

static bool continuation(char c) {
    return ((unsigned char)c & 0xc0) == 0x80;
}

const char *guardian_trim_space(const char *text, size_t *length) {
    while (*length) {
        size_t width = space_width((const unsigned char *)text, *length);
        if (!width) break;
        text += width;
        *length -= width;
    }
    while (*length) {
        size_t last = *length - 1;
        while (last && continuation(text[last])) last--;
        size_t width = *length - last;
        if (space_width((const unsigned char *)text + last, width) != width) break;
        *length = last;
    }
    return text;
}

static const char *allowed_role(json_t *role) {
    const char *value = json_string_value(role);
    if (!value) return NULL;
    if (json_string_length(role) == 4 && memcmp(value, "user", 4) == 0) return "user";
    if (json_string_length(role) == 9 && memcmp(value, "assistant", 9) == 0) return "assistant";
    if (json_string_length(role) == 4 && memcmp(value, "tool", 4) == 0) return "tool";
    return NULL;
}

static char *render_entry(const struct transcript_entry *e, size_t index, size_t cap) {
    char clipped[GUARDIAN_MESSAGE_ENTRY];
    const char *text = e->text;
    size_t len = e->text_len;
    if (len > cap) {
        size_t tag_len = sizeof(truncation_tag) - 1;
        size_t head = (cap - tag_len) / 2;
        size_t tail = len - (cap - tag_len - head);
        while (head && continuation(text[head])) head--;
        while (tail < len && continuation(text[tail])) tail++;
        memcpy(clipped, text, head);
        memcpy(clipped + head, truncation_tag, tag_len);
        memcpy(clipped + head + tag_len, text + tail, len - tail);
        text = clipped;
        len = head + tag_len + len - tail;
    }
    json_t *obj = json_pack("{s:I,s:s,s:s#}", "index", (json_int_t)index,
                            "role", e->role, "text", text, (int)len);
    if (!obj) return NULL;
    char *line = guardian_prompt_json(obj, JSON_COMPACT, 6 * cap + 128);
    json_decref(obj);
    return line;
}

// Return 1 for retained, 0 for skipped, -1 for a rendering failure.
static int retain_entry(struct transcript_entry *e, size_t index, size_t *remaining) {
    if (!e->text_len || e->line || !*remaining) return 0;
    bool tool = strcmp(e->role, "tool") == 0;
    char *line = render_entry(e, index, tool ? GUARDIAN_TOOL_ENTRY : GUARDIAN_MESSAGE_ENTRY);
    if (!line) return -1;
    size_t len = strlen(line);
    // Heavy JSON escaping must not prevent retaining both endpoint user entries.
    if (strcmp(e->role, "user") == 0 && len > GUARDIAN_MESSAGE_TOTAL / 2) {
        free(line);
        line = render_entry(e, index, 3000); // At most 6 wire bytes per text byte.
        if (!line) return -1;
        len = strlen(line);
    }
    if (len > *remaining) {
        free(line);
        return 0;
    }
    e->line = line;
    e->line_len = len;
    *remaining -= len;
    return 1;
}

char *guardian_transcript(json_t *messages, const char **err) {
    const char *failure = "invalid Guardian transcript evidence";
    struct transcript_entry *entries = NULL;
    char *out = NULL;
    size_t count = json_array_size(messages);
    size_t first = SIZE_MAX, last = SIZE_MAX;
    size_t message_left = GUARDIAN_MESSAGE_TOTAL, tool_left = GUARDIAN_TOOL_TOTAL;
    if (!json_is_array(messages) || count > INT64_MAX || count > SIZE_MAX / sizeof(*entries)) goto done;
    failure = "Guardian transcript requires nonempty user evidence";
    if (!count) goto done;
    failure = "cannot render Guardian transcript";
    entries = calloc(count, sizeof(*entries));
    if (!entries) goto done;

    failure = "invalid Guardian transcript evidence";
    for (size_t i = 0; i < count; i++) {
        struct transcript_entry *e = &entries[i];
        json_t *msg = json_array_get(messages, i);
        json_t *text = json_object_get(msg, "text");
        e->role = allowed_role(json_object_get(msg, "role"));
        e->text = json_string_value(text);
        if (!e->role || !e->text) goto done;
        e->text_len = json_string_length(text);
        e->text = guardian_trim_space(e->text, &e->text_len);
        if (e->text_len && strcmp(e->role, "user") == 0) {
            if (first == SIZE_MAX) first = i;
            last = i;
        }
    }
    failure = "Guardian transcript requires nonempty user evidence";
    if (first == SIZE_MAX) goto done;

    failure = "cannot render Guardian transcript";
    if (retain_entry(&entries[first], first + 1, &message_left) < 0 ||
        retain_entry(&entries[last], last + 1, &message_left) < 0) goto done;
    for (size_t i = count; i-- > 0;) {
        if (strcmp(entries[i].role, "user") == 0 &&
            retain_entry(&entries[i], i + 1, &message_left) < 0) goto done;
    }
    size_t recent = 0;
    for (size_t i = count; i-- > 0 && recent < GUARDIAN_RECENT_NONUSER;) {
        if (strcmp(entries[i].role, "user") == 0) continue;
        size_t *remaining = strcmp(entries[i].role, "tool") == 0 ? &tool_left : &message_left;
        int retained = retain_entry(&entries[i], i + 1, remaining);
        if (retained < 0) goto done;
        recent += (size_t)retained;
    }

    size_t bytes = (GUARDIAN_MESSAGE_TOTAL - message_left) + (GUARDIAN_TOOL_TOTAL - tool_left);
    size_t retained = 0, omitted = 0;
    for (size_t i = 0; i < count; i++) {
        if (entries[i].line) retained++;
        else if (entries[i].text_len) omitted++;
    }
    if (retained > (SIZE_MAX - bytes - 128) / 2) goto done;
    size_t capacity = bytes + 2 * retained + 128;
    out = malloc(capacity);
    if (!out) goto done;
    size_t pos = 0;
    for (size_t i = 0; i < count; i++) {
        if (!entries[i].line) continue;
        if (pos) out[pos++] = '\n';
        size_t len = entries[i].line_len;
        memcpy(out + pos, entries[i].line, len);
        pos += len;
        out[pos++] = '\n';
    }
    out[pos] = '\0';
    if (omitted)
        snprintf(out + pos, capacity - pos, "\n%zu transcript entries were omitted due to the review budget.\n", omitted);
    failure = NULL;

done:
    if (entries) {
        for (size_t i = 0; i < count; i++) free(entries[i].line);
        free(entries);
    }
    if (err) *err = failure;
    return out;
}
