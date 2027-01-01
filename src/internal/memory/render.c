#include "internal/memory/memory.h"

#include <stdio.h>
#include <string.h>

/* Render controls visibly rather than letting stored text control the terminal.
 * A UTF-8 C1 control starts with C2; don't mistake ordinary continuation bytes
 * in other UTF-8 characters for C1 controls. */
static void render_text(json_t *value, int multiline) {
    const unsigned char *s = (const unsigned char *)json_string_value(value);
    size_t n = json_string_length(value);
    if (!s)
        return;
    for (size_t i = 0; i < n; i++) {
        unsigned char c = s[i];
        if (c == 0xc2 && i + 1 < n && s[i + 1] >= 0x80 && s[i + 1] <= 0x9f) {
            printf("\\u%04x", (unsigned)s[++i]);
        } else if ((c < 0x20 && !(multiline && (c == '\n' || c == '\t'))) || c == 0x7f) {
            printf("\\x%02x", (unsigned)c);
        } else {
            putchar(c);
        }
    }
}

static void render_field(json_t *row, const char *key) {
    render_text(json_object_get(row, key), 0);
}

static void render_optional(json_t *row, const char *key, const char *label) {
    json_t *v = json_object_get(row, key);
    if (json_is_string(v) && json_string_length(v)) {
        fputs(label, stdout);
        render_text(v, 0);
    }
}

static void render_body(json_t *v) {
    const char *s = json_string_value(v);
    size_t n = json_string_length(v);
    render_text(v, 1);
    if (!n || s[n - 1] != '\n')
        putchar('\n');
}

static void render_fragment_path(json_t *row) {
    putchar('[');
    render_field(row, "agent");
    fputs("] ", stdout);
    render_field(row, "path");
}

static void render_fragment_list(json_t *row) {
    render_fragment_path(row);
    render_optional(row, "updated_at", "  updated=");
    render_optional(row, "source", "  source=");
    json_t *count = json_object_get(row, "access_count");
    if (json_is_integer(count))
        printf("  accesses=%lld", (long long)json_integer_value(count));
    json_t *decay = json_object_get(row, "decay_score");
    if (json_is_number(decay))
        printf("  decay=%.3f", json_number_value(decay));
    putchar('\n');
}

static void render_search_result(json_t *row) {
    render_fragment_path(row);
    printf("  score=%.6g\n", json_number_value(json_object_get(row, "score")));
    render_body(json_object_get(row, "snippet"));
}

static void render_insight(json_t *row) {
    printf("#%lld", (long long)json_integer_value(json_object_get(row, "id")));
    render_optional(row, "agent", "  agent=");
    render_optional(row, "category", "  category=");
    json_t *confidence = json_object_get(row, "confidence");
    if (json_is_number(confidence))
        printf("  confidence=%.2f", json_number_value(confidence));
    json_t *reinforcement = json_object_get(row, "reinforcement_count");
    if (json_is_integer(reinforcement))
        printf("  reinforced=%lld", (long long)json_integer_value(reinforcement));
    render_optional(row, "trigger", "  trigger=");
    putchar('\n');
    render_body(json_object_get(row, "content"));
}

static void render_status(json_t *row) {
    render_field(row, "agent");
    printf(": %lld fragments\n",
           (long long)json_integer_value(json_object_get(row, "fragment_count")));
}

int mm_render(Mem *m, json_t *value) {
    if (!m || !value)
        return -1;

    const char *op = m->op;
    void (*render_row)(json_t *) = NULL;
    const char *empty = NULL;
    if (!strcmp(op, "fragments list")) {
        render_row = render_fragment_list;
        empty = "No fragments found.";
    } else if (!strcmp(op, "search")) {
        render_row = render_search_result;
        empty = "No matching fragments found.";
    } else if (!strcmp(op, "insights list") || !strcmp(op, "insights search")) {
        render_row = render_insight;
        empty = "No insights found.";
    } else if (!strcmp(op, "status")) {
        render_row = render_status;
        empty = "No memory agents found.";
    }

    int show = !strcmp(op, "fragments show");
    int expand = !strcmp(op, "insights expand");
    if ((render_row && !json_is_array(value)) || (show && !json_is_object(value)) ||
        (expand && !json_is_string(value)))
        return -1;

    if (m->dry)
        puts("Dry run (preview; no changes saved):");
    if (render_row) {
        if (!json_array_size(value))
            puts(empty);
        size_t i;
        json_t *row;
        json_array_foreach(value, i, row) render_row(row);
    } else if (show) {
        if (!m->no_path) {
            render_fragment_path(value);
            fputs("\n\n", stdout);
        }
        render_body(json_object_get(value, "content"));
    } else if (expand) {
        render_body(value);
    } else {
        if (json_dumpf(value, stdout, JSON_INDENT(2) | JSON_ENSURE_ASCII | JSON_ENCODE_ANY) != 0)
            return -1;
        putchar('\n');
    }
    return fflush(stdout) == EOF || ferror(stdout) ? -1 : 0;
}
