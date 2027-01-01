#include "internal/llm/factory/provider.h"

// Leave room for the result marker in the parent's 4 MiB buffer.
#define MODEL_OUTPUT_LIMIT (4u * 1024u * 1024u - 1u)
#define MODEL_ID_LIMIT 1024u

static size_t clean_id(json_t *value, int gemini, char checked[MODEL_ID_LIMIT + 1])
{
    const char *id = json_string_value(value);
    size_t len = json_string_length(value);
    if (!id || !len || len > MODEL_ID_LIMIT) return 0;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = (unsigned char)id[i];
        if (c < 0x20 || c == 0x7f) return 0;
    }
    while (len && *id == ' ') { id++; len--; }
    while (len && id[len - 1] == ' ') len--;
    if (gemini && len >= 7 && !memcmp(id, "models/", 7)) {
        id += 7;
        len -= 7;
    }
    memcpy(checked, id, len);
    checked[len] = '\0';
    return len && provider_valid_model(checked) ? len : 0;
}

json_t *provider_models_decode(const char *type, json_t *payload)
{
    int gemini = type && !strcmp(type, "gemini");
    int named = gemini || (type && !strcmp(type, "ollama"));
    int flat = json_is_array(payload);
    json_t *items = flat ? payload : json_object_get(payload, named ? "models" : "data");
    if (!json_is_array(items)) return NULL;

    json_t *ids = json_array(), *seen = json_object(), *item;
    size_t i, bytes = 0;
    if (!ids || !seen) goto fail;
    char key[MODEL_ID_LIMIT + 1];
    json_array_foreach(items, i, item) {
        size_t len = clean_id(flat ? item : json_object_get(item, named ? "name" : "id"),
                              gemini && !flat, key);
        if (!len || json_object_get(seen, key)) continue;
        bytes += len + 1;
        if (bytes > MODEL_OUTPUT_LIMIT || json_object_set(seen, key, json_true()) ||
            json_array_append_new(ids, json_stringn(key, len))) goto fail;
    }
    json_decref(seen);
    return ids;

fail:
    json_decref(seen);
    json_decref(ids);
    return NULL;
}

static char *model_json(const char *name, json_t *ids)
{
    json_t *rows = json_array(), *id;
    if (!rows) return NULL;
    // Go's ModelInfo always emits both price fields. With only IDs available,
    // use the model-list defaults (Gemini marks pricing as unknown).
    int price = name && !strcmp(name, "gemini") ? -1 : 0;
    size_t i, minimum = 2;
    char *out = NULL;
    json_array_foreach(ids, i, id) {
        minimum += sizeof("{\"id\":\"\",\"input_price\":0,\"output_price\":0}") - 1 + json_string_length(id);
        if (minimum >= MODEL_OUTPUT_LIMIT) goto done;
        json_t *row = json_pack("{s:O,s:i,s:i}", "id", id,
                                "input_price", price, "output_price", price);
        if (!row || json_array_append_new(rows, row)) goto done;
    }
    size_t len = json_dumpb(rows, NULL, 0, JSON_INDENT(2));
    if (!len || len >= MODEL_OUTPUT_LIMIT) goto done;
    out = malloc(len + 2);
    if (out) {
        if (json_dumpb(rows, out, len, JSON_INDENT(2)) != len) {
            free(out);
            out = NULL;
        } else {
            out[len] = '\n';
            out[len + 1] = '\0';
        }
    }

done:
    json_decref(rows);
    return out;
}

static char *model_text(const char *name, json_t *ids)
{
    static const char empty[] = "No models found.\n";
    static const char heading[] = "Available models from ";
    static const char guide[] = "\nTo use a model, add to your config:\n  providers:\n    ";
    static const char model[] = ":\n      model: <model-name>\n";
    if (!json_array_size(ids)) {
        char *out = malloc(sizeof(empty));
        if (out) memcpy(out, empty, sizeof(empty));
        return out;
    }
    if (!name || !provider_valid_name(name)) return NULL;
    size_t name_len = strlen(name);
    size_t len = sizeof(heading) - 1 + name_len + 3 + sizeof(guide) - 1 +
                 name_len + sizeof(model) - 1;
    size_t i;
    json_t *id;
    json_array_foreach(ids, i, id) {
        len += json_string_length(id) + 3;
        if (len > MODEL_OUTPUT_LIMIT) return NULL;
    }
    char *out = malloc(len + 1);
    if (!out) return NULL;
    char *p = out;
    memcpy(p, heading, sizeof(heading) - 1); p += sizeof(heading) - 1;
    memcpy(p, name, name_len); p += name_len;
    memcpy(p, ":\n\n", 3); p += 3;
    json_array_foreach(ids, i, id) {
        size_t n = json_string_length(id);
        *p++ = ' '; *p++ = ' ';
        memcpy(p, json_string_value(id), n); p += n;
        *p++ = '\n';
    }
    memcpy(p, guide, sizeof(guide) - 1); p += sizeof(guide) - 1;
    memcpy(p, name, name_len); p += name_len;
    memcpy(p, model, sizeof(model));
    return out;
}

char *provider_model_output(const char *name, json_t *ids, int as_json)
{
    if (!json_is_array(ids)) return NULL;
    // Configured IDs can reach this path without passing through the decoder.
    json_t *clean = provider_models_decode(NULL, ids);
    if (!clean) return NULL;
    char *out = as_json ? model_json(name, clean) : model_text(name, clean);
    json_decref(clean);
    return out;
}
