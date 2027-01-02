#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include <errno.h>
#include <fcntl.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <yaml.h>

#define CONFIG_LIMIT (1024u * 1024u)
#define IMAGE_CONFIG_FIELD_COUNT 23u
#define TERM_CONFIG_FIELD_COUNT 42u
#define ASK_INSTRUCTIONS_SLOT 5u
#define CHAT_INSTRUCTIONS_SLOT 18u

enum cfg_field_type {
    CFG_MAP,
    CFG_TEXT,
    CFG_NONEMPTY,
    CFG_INSTRUCTIONS,
    CFG_DIR,
    CFG_TOKEN,
    CFG_TOKEN_PATH,
    CFG_PROVIDERS,
    CFG_DIRECT,
    CFG_BOOL
};

struct cfg_slot {
    char *data;
    size_t len;
};

struct cfg_output {
    char *buf;
    size_t cap;
    struct cfg_slot *slot;
};

struct cfg_field {
    const char *key;
    enum cfg_field_type type;
    bool required;
    bool no_refs;
    bool allow_int_tag;
    struct cfg_output out;
    const struct cfg_field *fields; /* Null-key-terminated for mappings. */
};

struct cfg_parser {
    yaml_parser_t parser;
    yaml_event_t event;
};

static void cfg_wipe(void *data, size_t len) {
    volatile unsigned char *p = data;
    while (len--) *p++ = 0;
}

static void cfg_delete_event(yaml_event_t *event) {
    if (event->type == YAML_SCALAR_EVENT) {
        cfg_wipe(event->data.scalar.value, event->data.scalar.length);
    }
    yaml_event_delete(event);
}

static bool cfg_next(struct cfg_parser *p) {
    cfg_delete_event(&p->event);
    return yaml_parser_parse(&p->parser, &p->event) != 0;
}

/* The Go settings loader treats mapping keys as case-insensitive. */
static bool cfg_equal_fold(const unsigned char *p, size_t len, const char *word) {
    if (len != strlen(word)) return false;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = p[i];
        if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
        if (c != (unsigned char)word[i]) return false;
    }
    return true;
}

static bool cfg_tag(const yaml_char_t *tag, const char *expected) {
    return !tag || strcmp((const char *)tag, expected) == 0;
}

static bool cfg_scalar_tag(const yaml_char_t *tag, bool allow_int_tag) {
    return !tag || strcmp((const char *)tag, YAML_STR_TAG) == 0 ||
           (allow_int_tag && strcmp((const char *)tag, YAML_INT_TAG) == 0);
}

static bool cfg_is_multiline_plain(const yaml_event_t *event) {
    return event->data.scalar.style == YAML_PLAIN_SCALAR_STYLE &&
           event->start_mark.line != event->end_mark.line;
}

static bool cfg_is_blank(const unsigned char *s, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        if (s[i] != ' ') return false;
    }
    return true;
}

static bool cfg_scalar_valid(const yaml_event_t *event, const struct cfg_field *field) {
    if (event->type != YAML_SCALAR_EVENT ||
        !cfg_scalar_tag(event->data.scalar.tag, field->allow_int_tag)) return false;
    if (cfg_is_multiline_plain(event)) return false;

    const unsigned char *s = event->data.scalar.value;
    size_t len = event->data.scalar.length;
    if (!event->data.scalar.tag && event->data.scalar.style == YAML_PLAIN_SCALAR_STYLE &&
        (!len || (len == 1 && s[0] == '~') || cfg_equal_fold(s, len, "null"))) {
        return false;
    }

    const bool instructions = field->type == CFG_INSTRUCTIONS;
    for (size_t i = 0; i < len; ++i) {
        unsigned char c = s[i];
        if (c == 0 ||
            (c < 0x20 && !(instructions && (c == '\t' || c == '\n' || c == '\r'))) ||
            c == 0x7f ||
            (c == 0xc2 && i + 1 < len && s[i + 1] >= 0x80 && s[i + 1] <= 0x9f)) {
            return false;
        }
        if (field->no_refs && c == '$' && i + 1 < len && (s[i + 1] == '(' || s[i + 1] == '{')) {
            return false;
        }
    }

    if (field->no_refs) {
        const unsigned char *t = s;
        size_t tlen = len;
        while (tlen && *t == ' ') { ++t; --tlen; }
        if (tlen && *t == '$') return false;
        if ((tlen >= 5 && cfg_equal_fold(t, 5, "op://")) ||
            (tlen >= 6 && cfg_equal_fold(t, 6, "srv://")) ||
            (tlen >= 7 && cfg_equal_fold(t, 7, "file://"))) {
            return false;
        }
    }

    if (!instructions) {
        bool blank = cfg_is_blank(s, len);
        if (field->type == CFG_NONEMPTY || field->required) {
            if (!len || blank) return false;
        } else if (len && blank) {
            return false;
        }
    }

    if (field->type == CFG_DIR && len && s[0] == '~' && (len < 2 || s[1] != '/')) return false;
    return true;
}

/* Bearer credentials use the RFC 6750 b64token alphabet. */
static bool cfg_bearer(const unsigned char *s, size_t len) {
    // Validate the full byte span before any C-string use of the bearer.
    if (memchr(s, 0, len)) return false;
    size_t i = 0;
    for (; i < len && s[i] != '='; ++i) {
        unsigned char c = s[i];
        if (!((c >= 'A' && c <= 'Z') || (c >= 'a' && c <= 'z') ||
              (c >= '0' && c <= '9') || strchr("-._~+/", c))) return false;
    }
    if (!i) return false;
    while (i < len && s[i] == '=') ++i;
    return i == len;
}

// libyaml diagnoses invalid UTF-8; spaces and tabs alone need no parser.
static bool cfg_blank_doc(const unsigned char *data, size_t size) {
    for (size_t i = 0; i < size; i++)
        if (data[i]!=' ' && data[i]!='\n' && data[i]!='\r' && data[i]!='\t') return false;
    return true;
}

/* Skip unknown values without interpreting their tags or following aliases. */
static bool cfg_skip(struct cfg_parser *p) {
    size_t depth = 0;
    do {
        switch (p->event.type) {
        case YAML_SEQUENCE_START_EVENT: case YAML_MAPPING_START_EVENT: ++depth; break;
        case YAML_SEQUENCE_END_EVENT: case YAML_MAPPING_END_EVENT:
            if (!depth) return false;
            --depth;
            break;
        case YAML_SCALAR_EVENT: case YAML_ALIAS_EVENT: break;
        default: return false;
        }
        if (depth && !cfg_next(p)) return false;
    } while (depth);
    return true;
}

static bool cfg_providers(struct cfg_parser *p, bool delegated) {
    if (p->event.type != YAML_SEQUENCE_START_EVENT ||
        !cfg_tag(p->event.data.sequence_start.tag, YAML_SEQ_TAG)) return false;
    static const struct cfg_field elem = {NULL, CFG_NONEMPTY, true, true, false, {0}, NULL};
    bool chatgpt = false;
    while (cfg_next(p)) {
        if (p->event.type == YAML_SEQUENCE_END_EVENT) return chatgpt == delegated;
        if (!cfg_scalar_valid(&p->event, &elem)) return false;
        if (p->event.data.scalar.length == 7 &&
            memcmp(p->event.data.scalar.value, "chatgpt", 7) == 0) {
            if (chatgpt) return false;
            chatgpt = true;
        }
    }
    return false;
}

static bool cfg_store_value(const struct cfg_output *out, const unsigned char *s, size_t len) {
    if (out->slot) {
        char *copy = malloc(len + 1);
        if (!copy) return false;
        if (len) memcpy(copy, s, len);
        copy[len] = '\0';
        out->slot->data = copy;
        out->slot->len = len;
        return true;
    }
    if (len >= out->cap) return false;
    if (len) memcpy(out->buf, s, len);
    out->buf[len] = '\0';
    return true;
}

static bool cfg_mapping(struct cfg_parser *p, const struct cfg_field *fields) {
    if (p->event.type != YAML_MAPPING_START_EVENT ||
        !cfg_tag(p->event.data.mapping_start.tag, YAML_MAP_TAG)) return false;
    uint32_t seen = 0;
    while (cfg_next(p)) {
        if (p->event.type == YAML_MAPPING_END_EVENT) {
            for (unsigned i = 0; fields[i].key; ++i) {
                if (fields[i].required && !(seen & (1u << i))) return false;
            }
            return true;
        }
        if (p->event.type != YAML_SCALAR_EVENT ||
            !cfg_tag(p->event.data.scalar.tag, YAML_STR_TAG) ||
            cfg_is_multiline_plain(&p->event)) return false;
        const unsigned char *key = p->event.data.scalar.value;
        size_t len = p->event.data.scalar.length;
        if (!p->event.data.scalar.tag && p->event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE &&
            len == 2 && memcmp(key, "<<", 2) == 0) return false; /* YAML merge */
        unsigned i = 0;
        while (fields[i].key && !cfg_equal_fold(key, len, fields[i].key)) ++i;
        if (!cfg_next(p)) return false;
        const struct cfg_field *field = &fields[i];
        if (!field->key) {
            if (!cfg_skip(p)) return false;
            continue;
        }
        if (i >= 32 || (seen & (1u << i))) return false;
        seen |= 1u << i;
        if (field->type == CFG_MAP) {
            if (!cfg_mapping(p, field->fields)) return false;
        } else if (field->type == CFG_PROVIDERS || field->type == CFG_DIRECT) {
            if (!cfg_providers(p, field->type == CFG_PROVIDERS)) return false;
        } else if (field->type == CFG_BOOL) {
            if (p->event.type != YAML_SCALAR_EVENT || cfg_is_multiline_plain(&p->event)) return false;
            const yaml_char_t *tag = p->event.data.scalar.tag;
            if (tag && strcmp((const char *)tag, YAML_BOOL_TAG) &&
                strcmp((const char *)tag, YAML_STR_TAG) && strcmp((const char *)tag, YAML_INT_TAG)) return false;
            const char *value = (const char *)p->event.data.scalar.value;
            if (strlen(value) != p->event.data.scalar.length) return false;
            const char *normalized;
            if (!strcmp(value, "true") || !strcmp(value, "TRUE") || !strcmp(value, "True") ||
                !strcmp(value, "t") || !strcmp(value, "T") || !strcmp(value, "1")) normalized = "true";
            else if (!strcmp(value, "false") || !strcmp(value, "FALSE") || !strcmp(value, "False") ||
                !strcmp(value, "f") || !strcmp(value, "F") || !strcmp(value, "0")) normalized = "false";
            else return false;
            if (!cfg_store_value(&field->out, (const unsigned char *)normalized, strlen(normalized))) return false;
        } else {
            // Only an absolute, local, plain-file token reference can be deferred.
            // Resolve it once after the entire trusted configuration has parsed.
            const bool token = field->type == CFG_TOKEN || field->type == CFG_TOKEN_PATH;
            const bool ref = token && p->event.type == YAML_SCALAR_EVENT &&
                 cfg_tag(p->event.data.scalar.tag, YAML_STR_TAG) &&
                 !cfg_is_multiline_plain(&p->event) &&
                 p->event.data.scalar.length > 8 &&
                 !memcmp(p->event.data.scalar.value, "file:///", 8);
            if (!ref && !cfg_scalar_valid(&p->event, field)) return false;
            const unsigned char *s = p->event.data.scalar.value;
            len = p->event.data.scalar.length;
            if (ref && (memchr(s, 0, len) || strpbrk((const char *)s, "\n\r\t#$?"))) return false;
            if (!ref && token && !cfg_bearer(s, len)) return false;
            if (field->type == CFG_TOKEN_PATH) {
                // Do not copy inline bearers or guess between URI path spellings.
                if (ref && (memchr(s, '%', len) || !cfg_store_value(&field->out, s + 7, len - 7))) return false;
            } else if (!cfg_store_value(&field->out, s, len)) return false;
        }
    }
    return false;
}

static bool cfg_parse_doc(const unsigned char *data, size_t size,
                          const struct cfg_field *fields, bool allow_empty) {
    if (allow_empty && cfg_blank_doc(data, size)) return true;
    // A comment-only document followed by a tab-indented blank line is
    // legal in yaml.v3. Do not reinterpret tabs inside scalar values.
    if (allow_empty && size && data[0]=='#') {
        size_t i=0;
        while (i<size && data[i]=='#') {
            while (i<size && data[i]!='\n') i++;
            if (i<size) i++;
        }
        if (cfg_blank_doc(data+i,size-i)) return true;
    }

    struct cfg_parser p = {0};
    bool ok = false;
    if (yaml_parser_initialize(&p.parser)) {
        yaml_parser_set_input_string(&p.parser, data ? data : (const unsigned char *)"", size);
        if (cfg_next(&p) && p.event.type == YAML_STREAM_START_EVENT &&
            cfg_next(&p)) {
            if (p.event.type == YAML_STREAM_END_EVENT) {
                ok = allow_empty;
            } else if (p.event.type == YAML_DOCUMENT_START_EVENT && cfg_next(&p)) {
                bool body_ok = false;
                if (allow_empty && p.event.type == YAML_SCALAR_EVENT &&
                    !p.event.data.scalar.tag &&
                    p.event.data.scalar.style == YAML_PLAIN_SCALAR_STYLE &&
                    p.event.data.scalar.length == 0) {
                    body_ok = true;
                } else {
                    body_ok = cfg_mapping(&p, fields);
                }
                ok = body_ok &&
                     cfg_next(&p) && p.event.type == YAML_DOCUMENT_END_EVENT &&
                     cfg_next(&p) && p.event.type == YAML_STREAM_END_EVENT;
            }
        }
        cfg_delete_event(&p.event);
        yaml_parser_delete(&p.parser);
    }
    return ok;
}

/* Bound the snapshot even if the file changes after fstat. Do not block on a FIFO. */
static unsigned char *cfg_read_fd(int fd, size_t *size, bool secret, bool allow_empty) {
    unsigned char *data = NULL;
    struct stat st;
    if (fstat(fd, &st) == 0 && S_ISREG(st.st_mode) &&
        (st.st_size > 0 || (allow_empty && st.st_size == 0)) &&
        st.st_uid == geteuid() && !(st.st_mode & (secret ? 077 : 022)) &&
        st.st_size <= (secret ? 8192 : CONFIG_LIMIT)) {
        size_t expected = (size_t)st.st_size;
        data = malloc(expected + 1);
        if (data) {
            size_t used = 0;
            bool complete = false;
            while (used <= expected) {
                ssize_t n = read(fd, data + used, expected + 1 - used);
                if (n < 0 && errno == EINTR) continue;
                if (n <= 0) { complete = n == 0 && used == expected; break; }
                used += (size_t)n;
            }
            if (complete) {
                *size = used;
            } else {
                cfg_wipe(data, used);
                free(data);
                data = NULL;
            }
        }
    }
    return data;
}

static unsigned char *cfg_load(const char *path, size_t *size, bool secret) {
    int fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    if (fd < 0) return NULL;
    unsigned char *data = cfg_read_fd(fd, size, secret, false);
    close(fd);
    return data;
}

// Never interpret a command, URL fragment or arbitrary config override as
// permission to resolve a token file. Only the user's default config may
// request a private regular file and only for a TLS proxy.
static bool cfg_reference(const char *path, const char *root, char *token, size_t cap) {
    const char *xdg = getenv("XDG_CONFIG_HOME"), *home = getenv("HOME");
    bool use_xdg = xdg && xdg[0] == '/';
    const char *base = use_xdg ? xdg : home;
    const char *suffix_yaml = use_xdg ? "/term-llm/config.yaml" : "/.config/term-llm/config.yaml";
    const char *suffix_yml  = use_xdg ? "/term-llm/config.yml"  : "/.config/term-llm/config.yml";
    if (!base || *base != '/' || strncmp(root, "https://", 8)) return false;
    size_t base_len = strlen(base);
    if (strncmp(path, base, base_len)) return false;
    const char *rest = path + base_len;
    if (strcmp(rest, suffix_yaml) && strcmp(rest, suffix_yml)) return false;

    size_t n = 0;
    unsigned char *bytes = cfg_load(token + 7, &n, true);
    if (!bytes) return false;
    size_t end = n;
    while (end && (bytes[end - 1] == '\n' || bytes[end - 1] == '\r' ||
                   bytes[end - 1] == ' ' || bytes[end - 1] == '\t')) --end;
    bool valid = end < cap && cfg_bearer(bytes, end);
    cfg_wipe(token, cap);
    if (valid) memcpy(token, bytes, end);
    cfg_wipe(bytes, n);
    free(bytes);
    return valid;
}

// These settings have non-empty defaults, so the record marks a present value
// to keep an explicit empty string distinct from a missing setting.
static bool cfg_marks_presence(size_t slot) {
    return slot == ASK_INSTRUCTIONS_SLOT || slot == CHAT_INSTRUCTIONS_SLOT;
}

// Both projections share the public field decoder. Only the native image
// session supplies a proxy schema; no credential enters the public record.
static uint64_t cfg_decode(const uint8_t *data, size_t size, uint8_t *out, size_t cap,
                           const struct cfg_field *proxy) {
    const size_t field_count = proxy ? IMAGE_CONFIG_FIELD_COUNT : TERM_CONFIG_FIELD_COUNT;
    if ((size && !data) || size > CONFIG_LIMIT || !out || cap < field_count) return 0;

    struct cfg_slot slots[TERM_CONFIG_FIELD_COUNT] = {0};

    const struct cfg_field ollama[] = {
        {"type",         CFG_TEXT,         false, false, false, {NULL, 0, &slots[15]}, NULL},
        {"model",        CFG_NONEMPTY,     false, false, false, {NULL, 0, &slots[1]}, NULL},
        {"base_url",     CFG_NONEMPTY,     false, false, false, {NULL, 0, &slots[2]}, NULL},
        {0},
    };
    const struct cfg_field chatgpt[] = {
        {"model",        CFG_TEXT,         false, true,  false, {NULL, 0, &slots[20]}, NULL},
        {"type",         CFG_TEXT,         false, true,  false, {NULL, 0, &slots[21]}, NULL},
        {0},
    };
    const struct cfg_field providers[] = {
        {"ollama",       CFG_MAP,          false, false, false, {0}, ollama},
        {"chatgpt",      CFG_MAP,          false, false, false, {0}, chatgpt},
        {0},
    };
    const struct cfg_field exec_fields[] = {
        {"suggestions",  CFG_NONEMPTY,     false, false, true,  {NULL, 0, &slots[3]}, NULL},
        {"instructions", CFG_INSTRUCTIONS, false, false, false, {NULL, 0, &slots[4]}, NULL},
        {"provider",     CFG_TEXT,         false, false, false, {NULL, 0, &slots[9]}, NULL},
        {"model",        CFG_TEXT,         false, false, false, {NULL, 0, &slots[10]}, NULL},
        {0},
    };
    const struct cfg_field ask_fields[] = {
        {"instructions", CFG_INSTRUCTIONS, false, false, false, {NULL, 0, &slots[ASK_INSTRUCTIONS_SLOT]}, NULL},
        {"provider",     CFG_TEXT,         false, false, false, {NULL, 0, &slots[7]}, NULL},
        {"model",        CFG_TEXT,         false, false, false, {NULL, 0, &slots[8]}, NULL},
        {"max_turns",    CFG_NONEMPTY,     false, false, true,  {NULL, 0, &slots[11]}, NULL},
        // Keep the last two fields text-only. A null key ends the image schema.
        {proxy ? NULL : "stdin_inline_max_bytes", CFG_NONEMPTY, false, false, true, {NULL, 0, &slots[27]}, NULL},
        {"stdin_max_bytes", CFG_NONEMPTY, false, false, true, {NULL, 0, &slots[28]}, NULL},
        {0},
    };
    const struct cfg_field chat_fields[] = {
        {"provider",     CFG_TEXT,         false, false, false, {NULL, 0, &slots[16]}, NULL},
        {"model",        CFG_TEXT,         false, false, false, {NULL, 0, &slots[17]}, NULL},
        {"instructions", CFG_INSTRUCTIONS, false, false, false, {NULL, 0, &slots[CHAT_INSTRUCTIONS_SLOT]}, NULL},
        {"max_turns",    CFG_NONEMPTY,     false, false, true,  {NULL, 0, &slots[19]}, NULL},
        {0},
    };
    const struct cfg_field theme_fields[] = {
        {"spinner",      CFG_TEXT,         false, false, true,  {NULL, 0, &slots[6]}, NULL},
        {0},
    };
    const struct cfg_field image_chatgpt[] = {
        {"model",        CFG_TEXT,         false, true, false, {NULL, 0, &slots[13]}, NULL},
        {0},
    };
    const struct cfg_field image_fields[] = {
        {"provider",     CFG_TEXT,         false, true, false, {NULL, 0, &slots[12]}, NULL},
        {"chatgpt",      CFG_MAP,          false, false, false, {0}, image_chatgpt},
        {"output_dir",   CFG_DIR,          false, true, false, {NULL, 0, &slots[14]}, NULL},
        {0},
    };
    const struct cfg_field sessions_fields[] = {
        {"enabled", CFG_BOOL, false, true, false, {NULL, 0, &slots[22]}, NULL},
        {"path",    CFG_TEXT, false, true, false, {NULL, 0, &slots[41]}, NULL},
        {0},
    };
    const struct cfg_field edit_fields[] = {
        {"provider",     CFG_TEXT,         false, false, false, {NULL, 0, &slots[23]}, NULL},
        {"model",        CFG_TEXT,         false, false, false, {NULL, 0, &slots[24]}, NULL},
        {"instructions", CFG_INSTRUCTIONS, false, false, false, {NULL, 0, &slots[25]}, NULL},
        {"diff_format",  CFG_TEXT,         false, false, false, {NULL, 0, &slots[26]}, NULL},
        {0},
    };
    const struct cfg_field reasoning_chat_fields[] = {
        {"display", CFG_TEXT, false, true, false, {NULL, 0, &slots[33]}, NULL},
        {"history", CFG_TEXT, false, true, false, {NULL, 0, &slots[34]}, NULL},
        {"status",  CFG_TEXT, false, true, false, {NULL, 0, &slots[35]}, NULL},
        {"raw",     CFG_BOOL, false, true, false, {NULL, 0, &slots[36]}, NULL},
        {0},
    };
    const struct cfg_field reasoning_fields[] = {
        {"display", CFG_TEXT, false, true, false, {NULL, 0, &slots[29]}, NULL},
        {"history", CFG_TEXT, false, true, false, {NULL, 0, &slots[30]}, NULL},
        {"status",  CFG_TEXT, false, true, false, {NULL, 0, &slots[31]}, NULL},
        {"raw",     CFG_BOOL, false, true, false, {NULL, 0, &slots[32]}, NULL},
        {"chat",    CFG_MAP,  false, true, false, {0}, reasoning_chat_fields},
        {"source", CFG_TEXT, false, true, false, {NULL, 0, &slots[37]}, NULL},
        {"persist_summaries", CFG_BOOL, false, true, false, {NULL, 0, &slots[38]}, NULL},
        {"extract_titles", CFG_BOOL, false, true, false, {NULL, 0, &slots[39]}, NULL},
        {0},
    };
    const struct cfg_field root_fields[] = {
        {"default_provider", CFG_NONEMPTY, false, false, false, {NULL, 0, &slots[0]}, NULL},
        {"providers",        CFG_MAP,      false, false, false, {0}, providers},
        {"exec",             CFG_MAP,      false, false, false, {0}, exec_fields},
        {"ask",              CFG_MAP,      false, false, false, {0}, ask_fields},
        {"chat",             CFG_MAP,      false, false, false, {0}, chat_fields},
        {"theme",            CFG_MAP,      false, false, false, {0}, theme_fields},
        {"image",            CFG_MAP,      false, false, false, {0}, image_fields},
        {proxy ? "proxy" : "sessions", CFG_MAP, proxy != NULL, true, false, {0}, proxy ? proxy : sessions_fields},
        // The native image projection still ignores edit and returns 23 fields.
        {proxy ? NULL : "edit", CFG_MAP, false, false, false, {0}, edit_fields},
        {"reasoning", CFG_MAP, false, true, false, {0}, reasoning_fields},
        {"prompt_cache", CFG_TEXT, false, true, false, {NULL, 0, &slots[40]}, NULL},
        {0},
    };

    bool ok = cfg_parse_doc(data, size, root_fields, !proxy);
    uint64_t written = 0;
    if (ok) {
        size_t total = 0;
        for (size_t i = 0; i < field_count; ++i) {
            const size_t len = slots[i].len + (cfg_marks_presence(i) && slots[i].data);
            if (len >= cap - total) {
                ok = false;
                break;
            }
            total += len + 1;
        }
        if (ok) {
            size_t pos = 0;
            for (size_t i = 0; i < field_count; ++i) {
                if (cfg_marks_presence(i) && slots[i].data) out[pos++] = '1';
                if (slots[i].len) {
                    memcpy(out + pos, slots[i].data, slots[i].len);
                    pos += slots[i].len;
                }
                out[pos++] = '\0';
            }
            written = (uint64_t)pos;
        }
    }

    for (size_t i = 0; i < TERM_CONFIG_FIELD_COUNT; ++i) {
        if (slots[i].data) {
            cfg_wipe(slots[i].data, slots[i].len);
            free(slots[i].data);
        }
    }
    return written;
}

uint64_t term_config_parse(const uint8_t *data, size_t size, uint8_t *out, size_t cap) {
    return cfg_decode(data, size, out, cap, NULL);
}

uint64_t cfg_open_image(const char *path, char *root, size_t rootcap, char *token,
                        size_t tokcap, uint8_t *out, size_t cap) {
    size_t size;
    unsigned char *data = cfg_load(path, &size, false);
    if (!data) return 0;
    const struct cfg_field proxy[] = {
        {"url",        CFG_TEXT,      true,  true, false, {root, rootcap, NULL}, NULL},
        {"token",      CFG_TOKEN,     true,  true, false, {token, tokcap, NULL}, NULL},
        {"providers",  CFG_PROVIDERS, false, true, false, {0}, NULL}, // Omitted selects every provider, as in Go.
        {"direct",     CFG_DIRECT,    false, true, false, {0}, NULL},
        {0},
    };
    uint64_t n = cfg_decode(data, size, out, cap, proxy);
    cfg_wipe(data, size);
    free(data);
    if (n && !strncmp(token, "file:///", 8) && !cfg_reference(path, root, token, tokcap)) n = 0;
    // The owning image session wipes its fixed buffers on every failure or close.
    return n;
}


// Resolve a scoped provider token from the initial configuration snapshot.
// File references use the same owner, path and TLS checks as image/ChatGPT.
int cfg_provider_token(const char *path,const char *root,char *token,size_t cap) {
    if(!strncmp(token,"file:///",8)) return cfg_reference(path,root,token,cap);
    return cfg_bearer((const unsigned char*)token,strlen(token));
}

// Match FindConfigFile: try config.yml only if config.yaml is missing or a
// directory. Other errors must be reported by the loader, not hidden by fallback.
uint64_t term_config_candidate(const uint8_t *path, size_t n) {
    char file[4096];
    struct stat st;
    if (!n || n >= sizeof file || memchr(path,0,n)) return 1;
    memcpy(file,path,n); file[n]=0;
    if (stat(file,&st)) return errno != ENOENT;
    return !S_ISDIR(st.st_mode);
}

// A missing optional path is normal, but ENOENT can also mean a dangling
// symlink. Check the first existing ancestor so only genuine absence is safe.
static bool cfg_canonical(const char *path, bool optional, char **resolved) {
    *resolved = realpath(path, NULL);
    if (*resolved) return true;
    if (!optional || errno != ENOENT) return false;
    char *prefix = strdup(path);
    if (!prefix) return false;
    bool absent = false, ancestor = false;
    for (;;) {
        size_t len = strlen(prefix);
        while (len > 1 && prefix[len - 1] == '/') prefix[--len] = '\0';
        struct stat st;
        if (!lstat(prefix, &st)) {
            absent = ancestor && (S_ISDIR(st.st_mode) ||
                (S_ISLNK(st.st_mode) && !stat(prefix, &st) && S_ISDIR(st.st_mode)));
            break;
        }
        if (errno != ENOENT || len <= 1) break;
        char *slash = strrchr(prefix, '/');
        if (slash == prefix) slash[1] = '\0';
        else *slash = '\0';
        ancestor = true;
    }
    free(prefix);
    return absent;
}

static bool cfg_tree_protected(const char *base, const char *suffix, const char *target) {
    if (!base || !*base) return false;
    char *path, *root;
    if (*base != '/' || asprintf(&path, "%s%s", base, suffix) < 0) return true;
    bool protected = !cfg_canonical(path, true, &root);
    if (root) {
        struct stat st;
        size_t len = strlen(root);
        protected = stat(root, &st) || !S_ISDIR(st.st_mode) || !strcmp(root, "/") ||
            (!strncmp(target, root, len) && (target[len] == '/' || !target[len]));
    }
    free(root);
    free(path);
    return protected;
}

static bool cfg_same_file(const struct stat *a, const struct stat *b) {
    return a->st_dev == b->st_dev && a->st_ino == b->st_ino;
}

// Record identities, never token bytes. Keeping those from startup blocks an
// active config or token moved into scope while an ordinary child is running.
struct cfg_read_guard {
    struct stat config, token;
    bool have_config, have_token;
};
static struct cfg_read_guard child_config_guard;
static bool child_config_guard_ready;

// Pin and vet the config before reopening it for metadata parsing. In
// particular a replacement device or FIFO must not be opened for data.
static bool cfg_proxy_guard(const char *path, struct cfg_read_guard *guard) {
    int pin = open(path, O_PATH | O_NONBLOCK | O_CLOEXEC | O_NOFOLLOW);
    if (pin < 0) return false;
    int fd = -1;
    struct stat st;
    if (!fstat(pin, &st) && S_ISREG(st.st_mode)) {
#ifdef __APPLE__
        fd = term_mac_reopen(pin, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#else
        char proc[64];
        snprintf(proc, sizeof proc, "/proc/self/fd/%d", pin);
        fd = open(proc, O_RDONLY | O_NONBLOCK | O_CLOEXEC);
#endif
    }
    close(pin);
    if (fd < 0) return false;
    guard->have_config = true;
    guard->config = st;
    size_t size;
    unsigned char *data = cfg_read_fd(fd, &size, false, true);
    close(fd);
    if (!data) return false;

    struct cfg_slot token_path = {0};
    const struct cfg_field proxy[] = {
        {"token", CFG_TOKEN_PATH, false, true, false, {NULL, 0, &token_path}, NULL},
        {0},
    };
    const struct cfg_field root[] = {
        {"proxy", CFG_MAP, false, false, false, {0}, proxy},
        {0},
    };
    bool valid = cfg_parse_doc(data, size, root, true);
    cfg_wipe(data, size);
    free(data);
    if (token_path.data) {
        // stat follows path aliases without ever opening the referenced file.
        guard->have_token = !stat(token_path.data, &guard->token) && S_ISREG(guard->token.st_mode);
        valid = valid && guard->have_token;
        cfg_wipe(token_path.data, token_path.len);
        free(token_path.data);
    }
    return valid;
}

static bool cfg_active_guard(const char *home, const char *xdg, struct cfg_read_guard *guard) {
    // The child receives the parent's canonical explicit --config (including an
    // environment override) and local_open records it before any tool runs.
    const char *override = tool_config && *tool_config ? tool_config : getenv("TERM_LLM_CONFIG");
    if (override && *override) {
        if (*override != '/') return false;
        char *path = realpath(override, NULL);
        bool valid = path && cfg_proxy_guard(path, guard);
        free(path);
        return valid;
    }

    bool use_xdg = xdg && *xdg;
    const char *base = use_xdg ? xdg : home;
    if (!base || !*base) return true;
    if (*base != '/') return false;
    const char *subdir = use_xdg ? "/term-llm" : "/.config/term-llm";
    const char *names[] = {"config.yaml", "config.yml"};
    for (size_t i = 0; i < sizeof names / sizeof *names; ++i) {
        char *path, *resolved;
        if (asprintf(&path, "%s%s/%s", base, subdir, names[i]) < 0) return false;
        bool ok = cfg_canonical(path, true, &resolved);
        free(path);
        if (!ok) return false;
        if (!resolved) continue;
        struct stat st;
        bool skip = i == 0 && !stat(resolved, &st) && S_ISDIR(st.st_mode);
        bool valid = !skip && cfg_proxy_guard(resolved, guard);
        free(resolved);
        if (!skip) return valid;
    }
    return true;
}

void tool_config_child_protect_init(void) {
    child_config_guard = (struct cfg_read_guard){0};
    child_config_guard_ready = cfg_active_guard(getenv("HOME"), getenv("XDG_CONFIG_HOME"),
                                                &child_config_guard);
}

static bool cfg_guard_matches(const struct cfg_read_guard *guard, const struct stat *st) {
    return (guard->have_config && cfg_same_file(&guard->config, st)) ||
           (guard->have_token && cfg_same_file(&guard->token, st));
}

// Internal scoped-read deny predicate. Neither paths nor credentials leave it.
bool tool_config_read_protected(const char *target, int inode) {
    if (!target || *target != '/') return true;
    const char *home = getenv("HOME"), *xdg = getenv("XDG_CONFIG_HOME");
    struct stat st;
    struct cfg_read_guard current = {0};
    return !child_config_guard_ready || fstat(inode, &st) ||
        cfg_guard_matches(&child_config_guard, &st) ||
        cfg_tree_protected(xdg, "/term-llm", target) ||
        cfg_tree_protected(getenv("XDG_DATA_HOME"), "/term-llm", target) ||
        cfg_tree_protected(getenv("XDG_STATE_HOME"), "/term-llm", target) ||
        cfg_tree_protected(home, "/.config/term-llm", target) ||
        cfg_tree_protected(home, "/.local/share/term-llm", target) ||
        cfg_tree_protected(home, "/.local/state/term-llm", target) ||
        !cfg_active_guard(home, xdg, &current) || cfg_guard_matches(&current, &st);
}
