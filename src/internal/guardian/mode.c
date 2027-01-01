#include "internal/guardian/guardian.h"

static const char prompt_mode[] = "prompt";
static const char auto_mode[] = "auto";
// Only the command line can ask for this; configuration cannot.
static const char yolo_mode[] = "yolo";

// UTF-8 encodings of the whitespace recognized by Go's strings.TrimSpace.
static size_t space_width(const unsigned char *s, size_t n) {
    if (!n) return 0;
    if (s[0] == ' ' || (s[0] >= '\t' && s[0] <= '\r')) return 1;
    if (n >= 2 && s[0] == 0xc2 && (s[1] == 0x85 || s[1] == 0xa0)) return 2;
    if (n < 3) return 0;
    if ((s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) ||
        (s[0] == 0xe2 && s[1] == 0x80 &&
         ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) ||
        (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) ||
        (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80)) return 3;
    return 0;
}

static const unsigned char *skip_space(const unsigned char *s, size_t *n) {
    size_t width;
    while ((width = space_width(s, *n)) != 0) {
        s += width;
        *n -= width;
    }
    return s;
}

static bool mode_matches(const unsigned char *s, size_t n, const char *mode) {
    for (; *mode; ++mode, ++s, --n) {
        if (!n) return false;
        unsigned char c = *s;
        if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
        if (c != (unsigned char)*mode) return false;
    }
    skip_space(s, &n);
    return n == 0;
}

static bool configured_mode(json_t *value, const char **mode) {
    *mode = NULL;
    if (!value) return true;
    const char *text = json_string_value(value);
    if (!text) return false;
    size_t n = json_string_length(value);
    const unsigned char *s = skip_space((const unsigned char *)text, &n);
    if (!n) return true;
    if (mode_matches(s, n, prompt_mode)) *mode = prompt_mode;
    else if (mode_matches(s, n, auto_mode)) *mode = auto_mode;
    return *mode != NULL;
}

const char *guardian_mode(json_t *root, const char *surface, const char *cli, bool resume, const char **err) {
    static const struct {
        const char *section, *subsection, *key, *error;
    } fields[] = {
        {"approval", NULL, "default_mode", "invalid approval.default_mode: expected prompt or auto"},
        {"chat", NULL, "approval_mode", "invalid chat.approval_mode: expected prompt or auto"},
        {"ask", NULL, "approval_mode", "invalid ask.approval_mode: expected prompt or auto"},
        {"edit", NULL, "approval_mode", "invalid edit.approval_mode: expected prompt or auto"},
        {"exec", NULL, "approval_mode", "invalid exec.approval_mode: expected prompt or auto"},
        {"loop", NULL, "approval_mode", "invalid loop.approval_mode: expected prompt or auto"},
        {"serve", NULL, "approval_mode", "invalid serve.approval_mode: expected prompt or auto"},
        {"serve", "mcp", "approval_mode", "invalid serve.mcp.approval_mode: expected prompt or auto"},
    };
    const char *error = NULL;
    const char *global = NULL, *local = NULL, *explicit_mode = NULL;
    if (root && !json_is_object(root)) {
        error = "invalid approval configuration: expected a mapping";
        goto fail;
    }
    if (!surface || (strcmp(surface, "chat") && strcmp(surface, "ask"))) {
        error = "unknown approval surface: expected chat or ask";
        goto fail;
    }
    if (cli && *cli) {
        if (!strcmp(cli, prompt_mode)) explicit_mode = prompt_mode;
        else if (!strcmp(cli, auto_mode)) explicit_mode = auto_mode;
        else if (!strcmp(cli, yolo_mode)) explicit_mode = yolo_mode;
        else {
            error = "invalid CLI approval mode: expected prompt, auto or yolo";
            goto fail;
        }
    }
    for (size_t i = 0; i < sizeof(fields) / sizeof(fields[0]); ++i) {
        json_t *section = json_object_get(root, fields[i].section);
        if (section && !json_is_object(section)) {
            error = fields[i].error;
            goto fail;
        }
        if (fields[i].subsection) section = json_object_get(section, fields[i].subsection);
        const char *mode;
        if ((section && !json_is_object(section)) ||
            !configured_mode(json_object_get(section, fields[i].key), &mode)) {
            error = fields[i].error;
            goto fail;
        }
        if (i == 0) global = mode;
        else if (!strcmp(surface, fields[i].section)) local = mode;
    }

    if (err) *err = NULL;
    if (explicit_mode) return explicit_mode;
    if (resume) return prompt_mode; // The interface only signals a legacy resume.
    if (local) return local;
    return global ? global : auto_mode;

fail:
    if (err) *err = error;
    return NULL;
}
