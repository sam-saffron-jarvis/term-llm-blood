#include "internal/doctor/config.h"
#include <stdio.h>
#include "internal/config/scalar_tree.inc"

/* libyaml has already decoded the key, including any YAML escapes. Check
 * code points rather than source bytes so escapes cannot inject controls. */
static bool doctor_safe_key(const yaml_node_t *key) {
    const yaml_char_t *s = key->data.scalar.value;
    size_t n = key->data.scalar.length;
    for (size_t i = 0; i < n;) {
        uint32_t cp = s[i++], min = 0;
        unsigned tail = 0;
        if (cp >= 0xc2 && cp <= 0xdf) {
            cp &= 0x1f;
            tail = 1;
            min = 0x80;
        } else if (cp >= 0xe0 && cp <= 0xef) {
            cp &= 0x0f;
            tail = 2;
            min = 0x800;
        } else if (cp >= 0xf0 && cp <= 0xf4) {
            cp &= 0x07;
            tail = 3;
            min = 0x10000;
        } else if (cp >= 0x80) {
            return false;
        }
        if (tail > n - i) return false;
        for (; tail; --tail) {
            if ((s[i] & 0xc0) != 0x80) return false;
            cp = (cp << 6) | (s[i++] & 0x3f);
        }
        if (cp < min || cp > 0x10ffff || (cp >= 0xd800 && cp <= 0xdfff) ||
            cp < 0x20 || (cp >= 0x7f && cp <= 0x9f) ||
            cp == 0x061c || cp == 0x200e || cp == 0x200f ||
            (cp >= 0x2028 && cp <= 0x202e) || (cp >= 0x2066 && cp <= 0x206f)) {
            return false;
        }
    }
    return true;
}

static bool doctor_plain_null(const yaml_node_t *node) {
    if (node->data.scalar.style != YAML_PLAIN_SCALAR_STYLE) return false;
    size_t len = node->data.scalar.length;
    const yaml_char_t *s = node->data.scalar.value;
    return len == 0 || (len == 1 && s[0] == '~') ||
           (len == 4 && (memcmp(s, "null", 4) == 0 || memcmp(s, "Null", 4) == 0 ||
                        memcmp(s, "NULL", 4) == 0));
}

static bool doctor_is_absent(const yaml_document_t *doc, const yaml_node_t *node,
                          const uint8_t *absent) {
    size_t index = (size_t)(node - doc->nodes.start);
    return (absent[index / 8] & (1u << (index % 8))) != 0;
}

/* Classify values bottom-up during the key safety pass. Preflight and config_scalar_tree
 * have already established that the document is a bounded, alias-free tree. */
static bool doctor_check_keys(yaml_document_t *doc, const yaml_node_t *node,
                           uint8_t *absent) {
    bool missing = false;
    if (node->type == YAML_MAPPING_NODE) {
        missing = true;
        for (const yaml_node_pair_t *p = node->data.mapping.pairs.start;
             p != node->data.mapping.pairs.top; ++p) {
            const yaml_node_t *value = yaml_document_get_node(doc, p->value);
            if (!doctor_safe_key(yaml_document_get_node(doc, p->key)) ||
                !doctor_check_keys(doc, value, absent)) return false;
            if (!doctor_is_absent(doc, value, absent)) missing = false;
        }
    } else if (node->type == YAML_SEQUENCE_NODE) {
        // A sequence is retained, but keys anywhere inside it must still be safe.
        for (const yaml_node_item_t *p = node->data.sequence.items.start;
             p != node->data.sequence.items.top; ++p) {
            if (!doctor_check_keys(doc, yaml_document_get_node(doc, *p), absent)) return false;
        }
    } else {
        missing = doctor_plain_null(node);
    }
    if (missing) {
        size_t index = (size_t)(node - doc->nodes.start);
        absent[index / 8] |= 1u << (index % 8);
    }
    return true;
}

static bool doctor_emit_keys(yaml_document_t *doc, const yaml_node_t *map,
                          size_t depth, const uint8_t *absent, doctor_buf *out) {
    if (depth >= CONFIG_SCALAR_TREE_MAX_DEPTH) return false;
    for (const yaml_node_pair_t *p = map->data.mapping.pairs.start;
         p != map->data.mapping.pairs.top; ++p) {
        const yaml_node_t *key = yaml_document_get_node(doc, p->key);
        const yaml_node_t *value = yaml_document_get_node(doc, p->value);
        size_t len = key->data.scalar.length;
        char prefix[64];
        int count = snprintf(prefix, sizeof(prefix), "%s%zu\t%zu\t",
                             doctor_is_absent(doc, value, absent) ? "-" : "", depth,
                             key->start_mark.line + 1);
        if (count < 0 || (size_t)count >= sizeof(prefix)) return false;
        size_t head = (size_t)count;
        size_t avail = out->cap - out->used;
        if (head > avail || len >= avail - head) return false;
        memcpy(out->data + out->used, prefix, head);
        out->used += head;
        memcpy(out->data + out->used, key->data.scalar.value, len);
        out->used += len;
        out->data[out->used++] = '\n';

        if (value->type == YAML_MAPPING_NODE &&
            !doctor_emit_keys(doc, value, depth + 1, absent, out)) {
            return false;
        }
    }
    return true;
}

bool doctor_keys(yaml_document_t *doc, yaml_node_t *map, size_t depth, doctor_buf *out) {
    // Scanner preflight has excluded aliases before composing this document.
    if (!doc || map != yaml_document_get_root_node(doc) || !out || !out->data ||
        out->used > out->cap || !config_scalar_tree(doc)) return false;

    uint8_t absent[(CONFIG_SCALAR_TREE_MAX_NODES + 7) / 8] = {0};
    return doctor_check_keys(doc, map, absent) && doctor_emit_keys(doc, map, depth, absent, out);
}
