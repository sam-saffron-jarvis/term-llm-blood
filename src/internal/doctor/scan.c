#include "internal/doctor/config.h"
#include <stdio.h>

#include "internal/config/scalar_tokens.inc"

extern uint64_t term_config_scalar_candidate(const uint8_t *path, size_t len);

static uint64_t doctor_status(doctor_buf *out, const char *status) {
    size_t n = strlen(status);
    if (n > out->cap) return 0;
    memcpy(out->data, status, n);
    return n;
}

static uint64_t doctor_yaml_line(doctor_buf *out, size_t line) {
    char status[40];
    int n = snprintf(status, sizeof status, "YAML\t%zu\n", line + 1);
    if (n < 0 || (size_t)n >= sizeof status) return 0;
    return doctor_status(out, status);
}

static uint64_t doctor_yaml_error(doctor_buf *out, const yaml_parser_t *parser) {
    if (parser->error == YAML_MEMORY_ERROR) return 0;
    return doctor_yaml_line(out, parser->problem_mark.line);
}

/* YAML preflight does not expose libyaml's error mark. Probe scanner errors
 * only after a rejected preflight, without composing an unsupported input. */
static uint64_t doctor_preflight_error(doctor_buf *out, const char *data, size_t len) {
    if (memchr(data, '\0', len)) return doctor_status(out, "INVALID\n");
    yaml_parser_t parser;
    if (!yaml_parser_initialize(&parser)) return 0;
    yaml_parser_set_input_string(&parser, (const unsigned char *)data, len);

    enum { TOKEN_LIMIT = 128 * 1024, DEPTH_LIMIT = 64 }; // Match YAML preflight bounds.
    uint64_t result = 0;
    size_t depth = 0, flow_depth = 0;
    bool started = false, ended = false;
    for (size_t i = 0; i < TOKEN_LIMIT; ++i) {
        yaml_token_t token;
        if (!yaml_parser_scan(&parser, &token)) {
            result = doctor_yaml_error(out, &parser);
            goto done;
        }
        const yaml_token_type_t type = token.type;
        const size_t line = token.start_mark.line;
        bool allowed = !ended || type == YAML_STREAM_END_TOKEN;
        if (allowed) {
            switch (type) {
            case YAML_STREAM_START_TOKEN:
                allowed = token.data.stream_start.encoding == YAML_UTF8_ENCODING;
                break;
            case YAML_STREAM_END_TOKEN:
                break;
            case YAML_DOCUMENT_START_TOKEN:
                allowed = !started && depth == 0;
                started = true;
                break;
            case YAML_DOCUMENT_END_TOKEN:
                allowed = started && depth == 0;
                ended = true;
                break;
            case YAML_ALIAS_TOKEN: case YAML_ANCHOR_TOKEN: case YAML_TAG_TOKEN:
            case YAML_VERSION_DIRECTIVE_TOKEN: case YAML_TAG_DIRECTIVE_TOKEN:
            case YAML_NO_TOKEN:
                allowed = false;
                break;
            case YAML_FLOW_SEQUENCE_START_TOKEN: case YAML_FLOW_MAPPING_START_TOKEN:
                ++flow_depth;
                /* fall through */
            case YAML_BLOCK_SEQUENCE_START_TOKEN: case YAML_BLOCK_MAPPING_START_TOKEN:
                started = true;
                allowed = ++depth <= DEPTH_LIMIT;
                break;
            case YAML_FLOW_SEQUENCE_END_TOKEN: case YAML_FLOW_MAPPING_END_TOKEN:
                if (!flow_depth) { allowed = false; break; }
                --flow_depth;
                /* fall through */
            case YAML_BLOCK_END_TOKEN:
                if (depth) --depth;
                else allowed = false;
                break;
            default:
                started = true;
                break;
            }
        }
        if (type == YAML_SCALAR_TOKEN) {
            volatile yaml_char_t *value = token.data.scalar.value;
            for (size_t j = 0; j < token.data.scalar.length; ++j) value[j] = 0;
        }
        yaml_token_delete(&token);
        if (!allowed) break;
        if (type == YAML_STREAM_END_TOKEN) {
            // A scanner can reach EOF without rejecting an unclosed flow collection.
            if (flow_depth) {
                result = doctor_yaml_line(out, line);
                goto done;
            }
            break;
        }
    }
    result = doctor_status(out, "INVALID\n");
done:
    yaml_parser_delete(&parser);
    return result;
}

static uint64_t doctor_scan_document(doctor_buf *out, const char *data, size_t len) {
    if (len > CONFIG_SCALAR_LIMIT) return doctor_status(out, "INVALID\n");
    if (!config_scalar_tokens(data, len)) return doctor_preflight_error(out, data, len);

    yaml_parser_t parser;
    if (!yaml_parser_initialize(&parser)) return 0;
    yaml_parser_set_input_string(&parser, (const unsigned char *)data, len);

    uint64_t result;
    yaml_document_t doc;
    if (!yaml_parser_load(&parser, &doc)) {
        result = doctor_yaml_error(out, &parser);
    } else {
        yaml_node_t *root = yaml_document_get_root_node(&doc);
        if (!root) {
            result = doctor_status(out, "OK\n");
        } else if (root->type != YAML_MAPPING_NODE) {
            result = doctor_status(out, "INVALID\n");
        } else {
            yaml_document_t tail;
            if (!yaml_parser_load(&parser, &tail)) {
                result = doctor_yaml_error(out, &parser);
            } else {
                bool eof = !yaml_document_get_root_node(&tail);
                yaml_document_delete(&tail);
                if (!eof) {
                    result = doctor_status(out, "INVALID\n");
                } else {
                    out->used = doctor_status(out, "OK\n");
                    if (!out->used) {
                        result = 0;
                    } else if (doctor_keys(&doc, root, 0, out)) {
                        result = out->used;
                    } else {
                        memset(out->data, 0, out->used);
                        result = doctor_status(out, "INVALID\n");
                    }
                }
            }
        }
        yaml_document_delete(&doc);
    }
    yaml_parser_delete(&parser);
    return result;
}

uint64_t term_doctor_scan(const uint8_t *path, size_t len, uint8_t *out, size_t cap) {
    char filename[4096];
    if (!out || !cap) return 0;
    doctor_buf buffer = { .data = out, .cap = cap };
    if (!path || !len || len >= sizeof filename || memchr(path, '\0', len))
        return doctor_status(&buffer, "READ\n");

    const uint64_t candidate = term_config_scalar_candidate(path, len);
    if (!candidate) return doctor_status(&buffer, "MISSING\n");
    if (candidate != 1) return doctor_status(&buffer, "READ\n");

    memcpy(filename, path, len);
    filename[len] = '\0';
    const char *data;
    size_t size;
    config_scalar_file *file = config_scalar_begin(filename, false, &data, &size);
    if (!file) return doctor_status(&buffer, "READ\n");
    uint64_t result = doctor_scan_document(&buffer, data, size);
    config_scalar_end(file);
    return result;
}
