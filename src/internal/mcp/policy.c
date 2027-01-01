#define _POSIX_C_SOURCE 200809L
#include "internal/mcp/mcp.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/stat.h>
#include <unistd.h>
#include <yaml.h>

static const char *text(yaml_node_t *node) {
    if (!node || node->type != YAML_SCALAR_NODE ||
        strcmp((char *)node->tag, YAML_STR_TAG) != 0 ||
        memchr(node->data.scalar.value, '\0', node->data.scalar.length)) return NULL;
    return (const char *)node->data.scalar.value;
}

static bool fold_equal(const char *s, const char *lower) {
    for (; *s && *lower; ++s, ++lower) {
        char c = *s;
        if (c >= 'A' && c <= 'Z') c += 'a' - 'A';
        if (c != *lower) return false;
    }
    return *s == *lower;
}

static bool map(yaml_node_t *node) {
    return node && node->type == YAML_MAPPING_NODE &&
           strcmp((char *)node->tag, YAML_MAP_TAG) == 0;
}

static bool digit(char c) { return c >= '0' && c <= '9'; }

/* libyaml leaves implicit scalars tagged as strings. Reject plain values
 * that resolve to nonstrings in Go's YAML decoder; quote ambiguous names. */
static const char *policy_string(yaml_node_t *node) {
    const char *s = text(node);
    if (!s || node->data.scalar.style != YAML_PLAIN_SCALAR_STYLE) return s;
    if (!*s || !strcmp(s, "~") || !strcmp(s, "<<") ||
        fold_equal(s, "null") || fold_equal(s, "true") || fold_equal(s, "false")) return NULL;
    if (digit(*s) || *s == '.' || *s == '-' || *s == '+') {
        char *plain = strdup(s);
        if (!plain) return NULL;
        size_t n = 0;
        for (size_t i = 0; s[i]; ++i) if (s[i] != '_') plain[n++] = s[i];
        plain[n] = 0;
        char *end;
        (void)strtod(plain, &end);
        bool typed = end != plain && !*end;
        const char *p = plain + (*plain == '+' || *plain == '-');
        if (p[0] == '0' && p[1] && strchr("bBoO", p[1]) && p[2]) {
            size_t len = strspn(p + 2, p[1] == 'b' || p[1] == 'B' ? "01" : "01234567");
            typed |= len && !p[2 + len];
        }
        typed |= fold_equal(p, ".nan") || fold_equal(p, ".inf");
        /* Timestamp-shaped plain values are not safe string identifiers. */
        typed |= n >= 8 && digit(plain[0]) && digit(plain[1]) && digit(plain[2]) &&
                 digit(plain[3]) && plain[4] == '-' && digit(plain[5]) && strchr(plain + 6, '-');
        free(plain);
        if (typed) return NULL;
    }
    return s;
}

static bool nonblank(const unsigned char *s) {
    while (*s) {
        if (*s == ' ' || (*s >= '\t' && *s <= '\r')) ++s;
        else if (s[0] == 0xc2 && (s[1] == 0x85 || s[1] == 0xa0)) s += 2;
        else if ((s[0] == 0xe1 && s[1] == 0x9a && s[2] == 0x80) ||
                 (s[0] == 0xe2 && s[1] == 0x80 &&
                  ((s[2] >= 0x80 && s[2] <= 0x8a) || s[2] == 0xa8 || s[2] == 0xa9 || s[2] == 0xaf)) ||
                 (s[0] == 0xe2 && s[1] == 0x81 && s[2] == 0x9f) ||
                 (s[0] == 0xe3 && s[1] == 0x80 && s[2] == 0x80)) s += 3;
        else return true;
    }
    return false;
}

static bool policy_entry(yaml_document_t *doc, yaml_node_t *entry, bool *restricted) {
    if (!map(entry)) return false;
    yaml_node_pair_t *pair = entry->data.mapping.pairs.start;
    size_t count = (size_t)(entry->data.mapping.pairs.top - pair);
    *restricted = count != 0;
    if (!count) return true;
    if (count != 1) return false;
    const char *key = text(yaml_document_get_node(doc, pair->key));
    yaml_node_t *agents = yaml_document_get_node(doc, pair->value);
    if (!key || strcmp(key, "agents") || !agents || agents->type != YAML_SEQUENCE_NODE ||
        strcmp((char *)agents->tag, YAML_SEQ_TAG)) return false;
    for (yaml_node_item_t *i = agents->data.sequence.items.start; i < agents->data.sequence.items.top; ++i) {
        const char *agent = policy_string(yaml_document_get_node(doc, *i));
        if (!agent || !nonblank((const unsigned char *)agent)) return false;
    }
    return true;
}

static bool policy_servers(yaml_document_t *doc, yaml_node_t *section, const char *name, bool *denied) {
    if (!map(section)) return false;
    yaml_node_pair_t *pair = section->data.mapping.pairs.start;
    size_t count = (size_t)(section->data.mapping.pairs.top - pair);
    if (!count) return true;
    if (count != 1) return false;
    const char *key = text(yaml_document_get_node(doc, pair->key));
    yaml_node_t *servers = yaml_document_get_node(doc, pair->value);
    if (!key || strcmp(key, "servers") || !map(servers)) return false;
    json_t *seen = json_object();
    if (!seen) return false;
    bool valid = true;
    for (pair = servers->data.mapping.pairs.start; pair < servers->data.mapping.pairs.top; ++pair) {
        const char *server = policy_string(yaml_document_get_node(doc, pair->key));
        bool restricted;
        if (!server || json_object_get(seen, server) || json_object_set(seen, server, json_true()) ||
            !policy_entry(doc, yaml_document_get_node(doc, pair->value), &restricted)) {
            valid = false;
            break;
        }
        if (restricted && !strcmp(server, name)) *denied = true;
    }
    json_decref(seen);
    return valid;
}

static bool policy_document(yaml_document_t *doc, const char *name, bool *denied) {
    yaml_node_t *root = yaml_document_get_root_node(doc);
    if (!root) return true;
    const char *scalar = text(root);
    if (scalar && root->data.scalar.style == YAML_PLAIN_SCALAR_STYLE &&
        (!*scalar || !strcmp(scalar, "~") || fold_equal(scalar, "null"))) return true;
    if (!map(root)) return false;
    bool found = false;
    for (yaml_node_pair_t *pair = root->data.mapping.pairs.start; pair < root->data.mapping.pairs.top; ++pair) {
        const char *key = text(yaml_document_get_node(doc, pair->key));
        /* Never ignore a merge that could introduce a top-level policy. */
        if (!key || !strcmp(key, "<<")) return false;
        if (fold_equal(key, "mcp")) {
            if (found || !policy_servers(doc, yaml_document_get_node(doc, pair->value), name, denied)) return false;
            found = true;
        }
    }
    return true;
}

static bool policy_parse(const unsigned char *bytes, size_t size, const char *name, bool *denied) {
    yaml_parser_t parser;
    yaml_document_t doc;
    if (!yaml_parser_initialize(&parser)) return false;
    yaml_parser_set_input_string(&parser, bytes, size);
    bool valid = yaml_parser_load(&parser, &doc);
    if (valid) {
        valid = policy_document(&doc, name, denied);
        yaml_document_delete(&doc);
    }
    if (valid && !parser.stream_end_produced) {
        valid = yaml_parser_load(&parser, &doc);
        if (valid) {
            valid = !yaml_document_get_root_node(&doc);
            yaml_document_delete(&doc);
        }
    }
    yaml_parser_delete(&parser);
    return valid;
}

static bool policy_read(int fd, const char *name, bool *denied) {
    struct stat st;
    if (fstat(fd, &st) || !S_ISREG(st.st_mode) || st.st_size < 0 || st.st_size > MP_CAP) return false;
    size_t size = (size_t)st.st_size, used = 0;
    unsigned char *bytes = malloc(size + 1);
    if (!bytes) return false;
    bool valid = false;
    while (used <= size) {
        ssize_t n = read(fd, bytes + used, size + 1 - used);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) {
            valid = n == 0 && used == size && policy_parse(bytes, size, name, denied);
            break;
        }
        used += (size_t)n;
    }
    free(bytes);
    return valid;
}

int mp_policy(const char *yaml_path, const char *name, const char **err) {
    const char *failure = "cannot read MCP access policy";
    int fd = -1;
    if (yaml_path && *yaml_path) {
        fd = open(yaml_path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
    } else {
        const char *base = getenv("XDG_CONFIG_HOME"), *suffix = "";
        if (!base || !*base) {
            base = getenv("HOME");
            suffix = "/.config";
        }
        if (!base || !*base) goto fail;
        char path[4096];
        const char *files[] = {"config.yaml", "config.yml"};
        for (size_t i = 0; i < sizeof files / sizeof *files; ++i) {
            int n = snprintf(path, sizeof path, "%s%s/term-llm/%s", base, suffix, files[i]);
            if (n < 0 || (size_t)n >= sizeof path) goto fail;
            struct stat st;
            if (stat(path, &st)) {
                if (errno == ENOENT) continue;
                goto fail;
            }
            if (S_ISDIR(st.st_mode)) continue;
            fd = open(path, O_RDONLY | O_NONBLOCK | O_CLOEXEC | O_NOCTTY);
            if (fd < 0) goto fail;
            break;
        }
        if (fd < 0) return 0;
    }
    if (fd < 0) goto fail;
    bool denied = false;
    bool valid = policy_read(fd, name, &denied);
    close(fd);
    if (!valid) failure = "invalid or unreadable MCP access policy";
    else if (denied) failure = "MCP server requires an authorized trusted agent";
    else return 0;
fail:
    if (err) *err = failure;
    return -1;
}
