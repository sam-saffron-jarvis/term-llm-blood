/* Preflight before loading: libyaml's document API resolves aliases and
 * loses the distinction between implicit and explicit tags. Scanning also
 * bounds collection depth and token count before the composer sees them. */
static bool config_scalar_tokens(const char *data, size_t len) {
    if (!data || len > CONFIG_SCALAR_LIMIT || memchr(data, '\0', len)) return false;

    yaml_parser_t parser;
    if (!yaml_parser_initialize(&parser)) return false;
    /* The scanner validates UTF-8; reject any other detected encoding. */
    yaml_parser_set_input_string(&parser, (const unsigned char *)data, len);

    enum { TOKEN_LIMIT = 128 * 1024, DEPTH_LIMIT = 64 };
    size_t depth = 0;
    bool started = false, ended = false, ok = false;
    for (size_t i = 0; i < TOKEN_LIMIT; ++i) {
        yaml_token_t token;
        if (!yaml_parser_scan(&parser, &token)) break;
        const yaml_token_type_t type = token.type;
        bool allowed = !ended || type == YAML_STREAM_END_TOKEN;
        if (allowed) {
            switch (type) {
            case YAML_STREAM_START_TOKEN:
                allowed = token.data.stream_start.encoding == YAML_UTF8_ENCODING;
                break;
            case YAML_STREAM_END_TOKEN:
                allowed = depth == 0;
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
            case YAML_BLOCK_SEQUENCE_START_TOKEN: case YAML_BLOCK_MAPPING_START_TOKEN:
            case YAML_FLOW_SEQUENCE_START_TOKEN: case YAML_FLOW_MAPPING_START_TOKEN:
                started = true;
                allowed = ++depth <= DEPTH_LIMIT;
                break;
            case YAML_BLOCK_END_TOKEN: case YAML_FLOW_SEQUENCE_END_TOKEN:
            case YAML_FLOW_MAPPING_END_TOKEN:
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
            ok = true;
            break;
        }
    }
    yaml_parser_delete(&parser);
    return ok;
}
