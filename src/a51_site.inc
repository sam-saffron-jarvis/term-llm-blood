/* libyaml marks count UTF-8 code points, including both bytes of CRLF as
 * separate characters, but exclude the initial stream BOM. Preflight has
 * already checked the encoding. */
static size_t a51_site_bom(const char *data, size_t len) {
    return len >= 3 && !memcmp(data, "\xef\xbb\xbf", 3) ? 3 : 0;
}

static bool a51_site_offset(const char *data, size_t len, yaml_mark_t mark, size_t *offset) {
    size_t at = a51_site_bom(data, len);
    if (mark.index > len - at) return false;
    for (size_t i = 0; i < mark.index; ++i) {
        if (at == len) return false;
        ++at;
        while (at < len && ((unsigned char)data[at] & 0xc0) == 0x80) ++at;
    }
    *offset = at;
    return true;
}

static unsigned char a51_site_lower(unsigned char c) {
    return c >= 'A' && c <= 'Z' ? (unsigned char)(c + ('a' - 'A')) : c;
}

static bool a51_site_case_match(const yaml_node_t *name, const char *part, size_t len) {
    if (name->data.scalar.length != len) return false;
    for (size_t i = 0; i < len; ++i) {
        if (a51_site_lower(name->data.scalar.value[i]) != a51_site_lower((unsigned char)part[i]))
            return false;
    }
    return true;
}

static bool a51_site_line_start(const char *data, size_t at, size_t bom) {
    return at == bom || (at > bom && (data[at - 1] == '\r' || data[at - 1] == '\n')) ||
           (at >= bom + 2 && !memcmp(data + at - 2, "\xc2\x85", 2)) ||
           (at >= bom + 3 && (!memcmp(data + at - 3, "\xe2\x80\xa8", 3) ||
                              !memcmp(data + at - 3, "\xe2\x80\xa9", 3)));
}

static bool a51_site_insert(yaml_document_t *doc, const yaml_node_t *map,
                            const char *data, size_t len, size_t depth, a51_site *site) {
    yaml_node_pair_t *first = map->data.mapping.pairs.start;
    const bool nonempty = first != map->data.mapping.pairs.top;
    size_t at, indent = 0;
    a51_action action;
    if (map->data.mapping.style == YAML_FLOW_MAPPING_STYLE) {
        if (!a51_site_offset(data, len, map->start_mark, &at) || at >= len || data[at] != '{')
            return false;
        ++at;
        action = A51_FLOW;
    } else if (map->data.mapping.style == YAML_BLOCK_MAPPING_STYLE && nonempty) {
        yaml_node_t *name = yaml_document_get_node(doc, first->key);
        if (!name || !a51_site_offset(data, len, name->start_mark, &at) || at >= len) return false;
        indent = name->start_mark.column;
        if (indent > at || !a51_site_line_start(data, at - indent, a51_site_bom(data, len)))
            return false;
        for (size_t i = at - indent; i < at; ++i) {
            if (data[i] != ' ') return false;
        }
        action = A51_BLOCK;
    } else {
        return false;
    }
    *site = (a51_site){.action = action, .start = at, .end = at, .depth = depth,
                       .indent = indent, .nonempty = nonempty};
    return true;
}

static bool a51_site_scalar(const yaml_node_t *node, const char *data, size_t len,
                            size_t depth, a51_site *site) {
    if (node->type != YAML_SCALAR_NODE) return false;
    const yaml_scalar_style_t style = node->data.scalar.style;
    const bool block = style == YAML_LITERAL_SCALAR_STYLE || style == YAML_FOLDED_SCALAR_STYLE;
    if (!block && style != YAML_PLAIN_SCALAR_STYLE && style != YAML_SINGLE_QUOTED_SCALAR_STYLE &&
        style != YAML_DOUBLE_QUOTED_SCALAR_STYLE) return false;

    const char *value = (const char *)node->data.scalar.value;
    const size_t value_len = node->data.scalar.length;
    if (value_len >= sizeof site->value || memchr(value, 0, value_len)) return false;
    /* libyaml composes plain nulls with the scalar's default string tag. */
    if (style == YAML_PLAIN_SCALAR_STYLE && (!value_len || !strcmp(value, "~") ||
        !strcmp(value, "null") || !strcmp(value, "Null") || !strcmp(value, "NULL"))) return false;

    /* Decoding is safe, but these forms have no supported replacement span. */
    if (block || node->start_mark.line != node->end_mark.line) {
        *site = (a51_site){.action = A51_READ_ONLY, .depth = depth};
        memcpy(site->value, value, value_len);
        return true;
    }

    size_t start, end;
    if (!a51_site_offset(data, len, node->start_mark, &start) ||
        !a51_site_offset(data, len, node->end_mark, &end) || start >= end) return false;
    *site = (a51_site){.action = A51_REPLACE, .start = start, .end = end, .depth = depth};
    memcpy(site->value, value, value_len);
    return true;
}

static bool a51_locate(yaml_document_t *doc, const char *data, size_t len,
                       const a51_key *key, a51_site *site) {
    yaml_node_t *node = yaml_document_get_root_node(doc);
    if (!key->count || key->count > sizeof key->part / sizeof key->part[0]) return false;
    for (size_t depth = 0; depth < key->count; ++depth) {
        if (!node || node->type != YAML_MAPPING_NODE) return false;
        const char *part = key->part[depth];
        const size_t part_len = strlen(part);
        int value = 0;
        for (yaml_node_pair_t *p = node->data.mapping.pairs.start;
             p != node->data.mapping.pairs.top; ++p) {
            yaml_node_t *name = yaml_document_get_node(doc, p->key);
            if (!name || name->type != YAML_SCALAR_NODE) return false;
            if (!a51_site_case_match(name, part, part_len)) continue;
            /* Never resolve a case variant or create a case-colliding sibling. */
            if (value || memcmp(name->data.scalar.value, part, part_len)) return false;
            value = p->value;
        }
        if (!value) return a51_site_insert(doc, node, data, len, depth, site);
        node = yaml_document_get_node(doc, value);
    }
    return node && a51_site_scalar(node, data, len, key->count, site);
}
