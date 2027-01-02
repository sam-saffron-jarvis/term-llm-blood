#include "internal/config/scalar.h"
#include <yaml.h>
#include <string.h>
#include <stdlib.h>

#include "internal/config/scalar_tokens.inc"
#include "internal/config/scalar_tree.inc"
#include "internal/config/scalar_site.inc"

bool config_scalar_scan(const char *data, size_t len, const config_scalar_key *key, config_scalar_site *site) {
    if (!data || len > CONFIG_SCALAR_LIMIT || !key || !key->count || key->count > 4 || !site) {
        return false;
    }
    for (size_t i = 0; i < key->count; ++i) {
        if (!key->part[i] || !key->part[i][0]) return false;
    }

    // Token preflight rejects constructs the composer would hide, such as aliases.
    // libyaml requires a fresh parser when switching from scanning to composing.
    if (!config_scalar_tokens(data, len)) return false;
    yaml_parser_t parser;
    if (!yaml_parser_initialize(&parser)) return false;
    yaml_parser_set_input_string(&parser, (const unsigned char *)data, len);

    bool ok = false;
    config_scalar_site found = {0};
    yaml_document_t doc;
    if (yaml_parser_load(&parser, &doc)) {
        yaml_node_t *root = yaml_document_get_root_node(&doc);
        if (!root) {
            // A rootless load is end of stream, not an explicit empty document.
            found.action = CONFIG_SCALAR_APPEND;
            found.start = found.end = len;
            ok = true;
        } else if (root && root->type == YAML_MAPPING_NODE) {
            yaml_document_t tail;
            if (yaml_parser_load(&parser, &tail)) {
                bool eof = !yaml_document_get_root_node(&tail);
                yaml_document_delete(&tail);
                ok = eof && config_scalar_tree(&doc) && config_scalar_locate(&doc, data, len, key, &found);
            }
        }
        yaml_document_delete(&doc);
    }
    yaml_parser_delete(&parser);
    if (ok) *site = found;
    return ok;
}
