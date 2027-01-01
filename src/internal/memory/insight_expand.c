#include "internal/memory/memory.h"

/* Match the UTF-8 whitespace set used by Go's strings.TrimSpace. */
static size_t space_width(const unsigned char *s, size_t len) {
    if (!len)
        return 0;
    if (s[0] == ' ' || (s[0] >= '\t' && s[0] <= '\r'))
        return 1;
    if (len >= 2 && s[0] == 0xc2 && (s[1] == 0x85 || s[1] == 0xa0))
        return 2;
    if (len >= 3 &&
        ((s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) ||
         (s[0] == 0xe2 && s[1] == 0x80 &&
          ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) ||
         (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) ||
         (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80)))
        return 3;
    return 0;
}

static const char *trim(const char *text, size_t *len) {
    size_t width;
    while ((width = space_width((const unsigned char *)text, *len))) {
        text += width;
        *len -= width;
    }
    while (*len) {
        size_t start = *len - 1;
        while (start && *len - start < 3 && ((unsigned char)text[start] & 0xc0) == 0x80)
            start--;
        if (space_width((const unsigned char *)text + start, *len - start) != *len - start)
            break;
        *len = start;
    }
    return text;
}

static const char *trim_field(json_t *row, const char *key, size_t *len) {
    json_t *field = json_object_get(row, key);
    const char *text = json_string_value(field);
    *len = json_string_length(field);
    return trim(text ? text : "", len);
}

static int excluded(json_t *row) {
    static const char *const categories[] = {"mining", "user-profile", "infrastructure"};
    size_t len;
    const char *category = trim_field(row, "category", &len);
    for (size_t i = 0; i < sizeof(categories) / sizeof(categories[0]); i++) {
        if (len == strlen(categories[i]) && !memcmp(category, categories[i], len))
            return 1;
    }
    return 0;
}

json_t *mm_iexpand(Mem *m) {
    static const char header[] = "<insights>\nBehavioral guidelines from past sessions:\n";
    static const char footer[] = "</insights>";
    size_t agent_len = strlen(m->agent);
    trim(m->agent, &agent_len);
    if (!agent_len)
        return NULL;

    json_t *rows =
        mm_rows(m,
                "SELECT content, compact_content, category, confidence FROM memory_insights"
                " WHERE agent = ?1 ORDER BY confidence DESC, last_reinforced DESC LIMIT 200",
                "s", m->agent);
    if (!rows)
        return NULL;

    uint64_t budget = (uint64_t)(m->tokens > 0 ? m->tokens : 500) * 4;
    size_t used = sizeof(header) - 1;
    char *block = NULL;
    json_t *row, *result = NULL;
    size_t i;
    int n = 0;
    json_array_foreach(rows, i, row) {
        if (json_number_value(json_object_get(row, "confidence")) < 0.4 || excluded(row))
            continue;
        size_t len;
        const char *text = trim_field(row, "compact_content", &len);
        if (!len)
            text = trim_field(row, "content", &len);
        char prefix[16];
        size_t prefix_len = (size_t)snprintf(prefix, sizeof(prefix), "%d. ", ++n);
        /* Go counts the header and lines, not the closing tag, and stops at the first miss. */
        if (used + prefix_len + 1 > budget || len > budget - used - prefix_len - 1)
            break;
        if (len > SIZE_MAX - used - prefix_len - 1 - sizeof(footer))
            goto done;
        char *next = realloc(block, used + prefix_len + len + 1 + sizeof(footer));
        if (!next)
            goto done;
        if (n == 1)
            memcpy(next, header, used);
        block = next;
        memcpy(block + used, prefix, prefix_len);
        used += prefix_len;
        memcpy(block + used, text, len);
        used += len;
        block[used++] = '\n';
    }
    if (block) {
        memcpy(block + used, footer, sizeof(footer));
        result = json_stringn(block, used + sizeof(footer) - 1);
    } else {
        result = json_string(
            n ? "<insights>\nBehavioral guidelines from past sessions:\n</insights>" : "");
    }
done:
    free(block);
    json_decref(rows);
    return result;
}
