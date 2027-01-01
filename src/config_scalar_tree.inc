/* Included only by config_scalar_yaml.c. Token validation has already ruled out all
 * aliases and explicit tags, so the composed document is a tree. */
#include <stdlib.h>
#include <string.h>

#define CONFIG_SCALAR_TREE_MAX_DEPTH 64u
#define CONFIG_SCALAR_TREE_MAX_NODES 65536u

static unsigned config_scalar_tree_digit(char c) {
    if (c >= '0' && c <= '9') return (unsigned)(c - '0');
    if (c >= 'a' && c <= 'f') return (unsigned)(c - 'a') + 10;
    if (c >= 'A' && c <= 'F') return (unsigned)(c - 'A') + 10;
    return 16;
}

static const char *config_scalar_tree_digits(const char *s, unsigned base, bool *any) {
    *any = false;
    while (*s == '_' || config_scalar_tree_digit(*s) < base) {
        if (*s != '_') *any = true;
        ++s;
    }
    return s;
}

/* The composer assigns even implicitly typed scalars YAML_STR_TAG. Do not
 * admit plain nulls, core booleans or numbers as string keys. */
static bool config_scalar_tree_plain_string(const char *s) {
    static const char *const other_types[] = {
        "", "~", "null", "Null", "NULL", "true", "True", "TRUE", "false", "False", "FALSE",
        ".nan", ".NaN", ".NAN",
    };
    for (size_t i = 0; i < sizeof(other_types) / sizeof(*other_types); ++i) {
        if (strcmp(s, other_types[i]) == 0) return false;
    }
    if (*s == '+' || *s == '-') ++s;
    if (strcmp(s, ".inf") == 0 || strcmp(s, ".Inf") == 0 || strcmp(s, ".INF") == 0) {
        return false;
    }
    if (*s != '.' && config_scalar_tree_digit(*s) >= 10) return true;
    if (s[0] == '0') {
        unsigned base = 0;
        switch (s[1]) {
        case 'b': case 'B': base = 2; break;
        case 'o': case 'O': base = 8; break;
        case 'x': case 'X': base = 16; break;
        }
        if (base) {
            bool digits;
            const char *end = config_scalar_tree_digits(s + 2, base, &digits);
            return !digits || *end != '\0';
        }
    }
    bool digits;
    s = config_scalar_tree_digits(s, 10, &digits);
    if (*s == '.') {
        bool fraction;
        s = config_scalar_tree_digits(s + 1, 10, &fraction);
        digits = digits || fraction;
    }
    if (!digits) return true;
    if (*s == 'e' || *s == 'E') {
        ++s;
        if (*s == '+' || *s == '-') ++s;
        s = config_scalar_tree_digits(s, 10, &digits);
        if (!digits) return true;
    }
    return *s != '\0';
}

static bool config_scalar_tree_key(const yaml_node_t *node) {
    if (!node || node->type != YAML_SCALAR_NODE || node->start_mark.line != node->end_mark.line) {
        return false;
    }
    size_t n = node->data.scalar.length;
    const char *s = (const char *)node->data.scalar.value;
    if (n > 4096 || memchr(s, '\0', n) || strcmp(s, "<<") == 0) return false;
    switch (node->data.scalar.style) {
    case YAML_SINGLE_QUOTED_SCALAR_STYLE:
    case YAML_DOUBLE_QUOTED_SCALAR_STYLE:
        return true;
    case YAML_PLAIN_SCALAR_STYLE:
        return config_scalar_tree_plain_string(s);
    default:
        return false;
    }
}

static int config_scalar_tree_cmp_keys(const void *left, const void *right) {
    return strcmp(*(const char *const *)left, *(const char *const *)right);
}

static bool config_scalar_tree_map_keys(yaml_document_t *doc, const yaml_node_pair_t *first,
                             const yaml_node_pair_t *last) {
    if (first == last) return true;
    size_t count = (size_t)(last - first);
    const char **keys = count > 1 ? malloc(count * sizeof(*keys)) : NULL;
    if (count > 1 && !keys) return false;
    bool valid = true;
    for (size_t i = 0; i < count; ++i) {
        const yaml_node_t *node = yaml_document_get_node(doc, first[i].key);
        if (!config_scalar_tree_key(node)) {
            valid = false;
            break;
        }
        if (keys) keys[i] = (const char *)node->data.scalar.value;
    }
    if (valid && keys) {
        qsort(keys, count, sizeof(*keys), config_scalar_tree_cmp_keys);
        for (size_t i = 1; i < count; ++i) {
            if (strcmp(keys[i - 1], keys[i]) == 0) {
                valid = false;
                break;
            }
        }
    }
    free(keys);
    return valid;
}

static bool config_scalar_tree_node(yaml_document_t *doc, const yaml_node_t *node, unsigned depth) {
    if (!node) return false;
    if (node->type == YAML_SCALAR_NODE) {
        return !memchr(node->data.scalar.value, '\0', node->data.scalar.length);
    }
    if (depth >= CONFIG_SCALAR_TREE_MAX_DEPTH) return false;
    if (node->type == YAML_SEQUENCE_NODE) {
        for (const yaml_node_item_t *i = node->data.sequence.items.start;
             i != node->data.sequence.items.top; ++i) {
            if (!config_scalar_tree_node(doc, yaml_document_get_node(doc, *i), depth + 1)) return false;
        }
        return true;
    }
    if (node->type == YAML_MAPPING_NODE) {
        const yaml_node_pair_t *first = node->data.mapping.pairs.start;
        const yaml_node_pair_t *last = node->data.mapping.pairs.top;
        if (!config_scalar_tree_map_keys(doc, first, last)) return false;
        for (const yaml_node_pair_t *p = first; p != last; ++p) {
            if (!config_scalar_tree_node(doc, yaml_document_get_node(doc, p->value), depth + 1)) return false;
        }
        return true;
    }
    return false;
}

static bool config_scalar_tree(yaml_document_t *doc) {
    const yaml_node_t *root = yaml_document_get_root_node(doc);
    return root && root->type == YAML_MAPPING_NODE &&
           (size_t)(doc->nodes.top - doc->nodes.start) <= CONFIG_SCALAR_TREE_MAX_NODES &&
           config_scalar_tree_node(doc, root, 0);
}
