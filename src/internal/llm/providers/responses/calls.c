#include "internal/llm/providers/responses/responses.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

static bool is_type(json_t *obj, const char *type) {
    json_t *value = json_object_get(obj, "type");
    size_t len = strlen(type);
    return json_string_length(value) == len &&
           memcmp(json_string_value(value), type, len) == 0;
}

static bool valid_string(json_t *value) {
    size_t len = json_string_length(value);
    return json_is_string(value) && len <= GPT_LIMIT &&
           !memchr(json_string_value(value), '\0', len);
}

static bool valid_identity(json_t *value) {
    return valid_string(value) &&
           json_string_value(value)[strspn(json_string_value(value), " \t\r\n\v\f")] != '\0';
}

static int merge_identity(json_t *call, const char *key, json_t *value) {
    if (!value) return 0;
    if (!valid_identity(value)) return -1;
    json_t *old = json_object_get(call, key);
    if (old) return json_equal(old, value) ? 0 : -1;
    return json_object_set(call, key, value);
}

static json_t *pending_call(Gpt *s, json_int_t index) {
    char key[32];
    snprintf(key, sizeof(key), "%" JSON_INTEGER_FORMAT, index);
    json_t *call = json_object_get(s->calls, key);
    if (!call) {
        call = json_pack("{s:I,s:[],s:i}", "index", index, "parts", "bytes", 0);
        if (!call || json_object_set_new(s->calls, key, call) != 0) return NULL;
    }
    return call;
}

static int add_fragment(json_t *call, json_t *value) {
    if (!valid_string(value)) return -1;
    size_t len = json_string_length(value);
    if (!len || json_object_get(call, "arguments")) return 0;
    size_t bytes = (size_t)json_integer_value(json_object_get(call, "bytes"));
    if (len > GPT_LIMIT - bytes ||
        json_array_append(json_object_get(call, "parts"), value) != 0) return -1;
    return json_object_set_new(call, "bytes", json_integer((json_int_t)(bytes + len)));
}

static int set_arguments(Gpt *s, json_t *call, json_t *value) {
    if (!valid_string(value)) return -1;
    // Match Go FinishCall: empty snapshots do not erase earlier deltas.
    // call_arguments still requires a complete JSON object before dispatch.
    if (s->keep_streamed_arguments && !json_string_length(value)) return 0;
    // Done and completed contain whole snapshots, not additional fragments.
    if (json_object_set(call, "arguments", value) != 0) return -1;
    return json_array_clear(json_object_get(call, "parts"));
}

static int merge_item(Gpt *s, json_int_t index, json_t *item, bool done) {
    json_t *call = pending_call(s, index);
    if (!call || merge_identity(call, "call_id", json_object_get(item, "call_id")) != 0 ||
        merge_identity(call, "item_id", json_object_get(item, "id")) != 0 ||
        merge_identity(call, "name", json_object_get(item, "name")) != 0) return -1;
    json_t *args = json_object_get(item, "arguments");
    if (!args) return 0;
    return done ? set_arguments(s, call, args) : add_fragment(call, args);
}

int gpt_call(Gpt *s, json_t *event) {
    bool added = is_type(event, "response.output_item.added");
    bool item_done = is_type(event, "response.output_item.done");
    bool delta = is_type(event, "response.function_call_arguments.delta");
    bool args_done = is_type(event, "response.function_call_arguments.done");
    json_t *item = json_object_get(event, "item");
    if (added || item_done) {
        if (!is_type(item, "function_call")) return 0;
    } else if (!delta && !args_done) {
        return 0;
    }

    // As in the Go adapter, an omitted output_index defaults to zero.
    json_t *wire_index = json_object_get(event, "output_index");
    json_int_t index = json_integer_value(wire_index);
    if (wire_index && (!json_is_integer(wire_index) || index < 0)) goto bad;
    if (added || item_done) {
        if (merge_item(s, index, item, item_done) != 0) goto bad;
    } else {
        json_t *call = pending_call(s, index);
        if (!call || merge_identity(call, "item_id", json_object_get(event, "item_id")) != 0 ||
            merge_identity(call, "name", json_object_get(event, "name")) != 0) goto bad;
        json_t *args = json_object_get(event, delta ? "delta" : "arguments");
        if ((delta ? add_fragment(call, args) : set_arguments(s, call, args)) != 0) goto bad;
    }
    return 0;

bad:
    s->error = "Invalid ChatGPT tool call";
    return -1;
}

static json_t *call_arguments(json_t *call, size_t *remaining) {
    json_t *args = json_object_get(call, "arguments");
    size_t size = args ? json_string_length(args) :
                  (size_t)json_integer_value(json_object_get(call, "bytes"));
    if (!size || size > *remaining) return NULL;
    if (args) {
        json_incref(args);
    } else {
        char *bytes = malloc(size);
        if (!bytes) return NULL;
        size_t i, pos = 0;
        json_t *part;
        json_array_foreach(json_object_get(call, "parts"), i, part) {
            size_t len = json_string_length(part);
            memcpy(bytes + pos, json_string_value(part), len);
            pos += len;
        }
        args = json_stringn(bytes, size);
        free(bytes);
        if (!args) return NULL;
    }

    json_t *parsed = json_loadb(json_string_value(args), size, JSON_REJECT_DUPLICATES, NULL);
    bool valid = json_is_object(parsed);
    json_decref(parsed);
    if (!valid) {
        json_decref(args);
        return NULL;
    }
    *remaining -= size;
    return args;
}

static int compare_calls(const void *a, const void *b) {
    json_int_t x = json_integer_value(json_object_get(*(json_t *const *)a, "index"));
    json_int_t y = json_integer_value(json_object_get(*(json_t *const *)b, "index"));
    return (x > y) - (x < y);
}

json_t *gpt_calls(Gpt *s, json_t *response) {
    json_t *result = NULL, *ids = NULL;
    json_t **order = NULL;
    json_t *output = json_object_get(response, "output"), *call;
    size_t i = 0;
    if (output && !json_is_array(output)) goto bad;
    json_array_foreach(output, i, call) {
        if (is_type(call, "function_call") && merge_item(s, (json_int_t)i, call, true) != 0) goto bad;
    }

    result = json_array();
    if (!result) goto bad;
    size_t count = json_object_size(s->calls);
    if (!count) return result;
    if (count > SIZE_MAX / sizeof(*order)) goto bad;
    order = malloc(count * sizeof(*order));
    ids = json_object();
    if (!order || !ids) goto bad;
    i = 0;
    const char *key;
    json_object_foreach(s->calls, key, call) order[i++] = call;
    qsort(order, count, sizeof(*order), compare_calls);

    size_t remaining = GPT_LIMIT;
    for (i = 0; i < count; ++i) {
        call = order[i];
        json_t *id = json_object_get(call, "call_id");
        json_t *name = json_object_get(call, "name");
        if (!valid_identity(id) || !valid_identity(name)) goto bad;
        const char *id_key = json_string_value(id);
        if (json_object_get(ids, id_key) || json_object_set(ids, id_key, json_true()) != 0) goto bad;
        json_t *args = call_arguments(call, &remaining);
        if (!args) goto bad;
        json_int_t index = json_integer_value(json_object_get(call, "index"));
        json_t *entry = json_pack("{s:I,s:O,s:s,s:{s:O,s:O}}", "index", index,
                                  "id", id, "type", "function", "function",
                                  "name", name, "arguments", args);
        json_decref(args);
        if (!entry || json_array_append_new(result, entry) != 0) goto bad;
    }
    free(order);
    json_decref(ids);
    return result;

bad:
    free(order);
    json_decref(ids);
    json_decref(result);
    s->error = "Invalid ChatGPT tool call";
    return NULL;
}
