// Responses stateless tool turns can include provider-only encrypted items.
// Keep those out of all normalized deltas, tool arguments, UI and storage.
// Only the still-active, discovery-bound continuation can consume a record.
static void responses_replay_clear(void) {
    json_decref(pv.grok_items);
    json_decref(pv.grok_pairs);
    pv.grok_items = pv.grok_pairs = NULL;
    pv.grok_bytes = 0;
}

// The shared decoder separately verifies identities and parses arguments.
// Remember only terminal snapshots; an added item alone is not a tool call.
static int responses_replay_save_item(json_t *item, json_int_t index) {
    const char *kind = field(item,"type");
    if (strcmp(kind,"function_call") && strcmp(kind,"reasoning")) return 0;
    if (index < 0 || index >= 1024) return -1;
    const char *status = field(item,"status");
    if (json_object_get(item,"status") && strcmp(status,"completed")) return -1;
    if (!pv.grok_items) pv.grok_items = json_array();
    if (!pv.grok_items) return -1;
    while (json_array_size(pv.grok_items) <= (size_t)index)
        if (json_array_append(pv.grok_items,json_null())) return -1;
    json_t *old = json_array_get(pv.grok_items,index);
    if (!json_is_null(old)) return strcmp(field(old,"type"),kind) ? -1 : 0;
    return json_array_set(pv.grok_items,index,item);
}

int responses_replay_event(json_t *event) {
    const char *kind = field(event,"type");
    if (!strcmp(kind,"response.output_item.done")) {
        json_t *index = json_object_get(event,"output_index");
        if (index && !json_is_integer(index)) return -1;
        return responses_replay_save_item(json_object_get(event,"item"),json_integer_value(index));
    }
    if (!strcmp(kind,"response.completed")) {
        json_t *response = json_object_get(event,"response"), *item;
        json_t *error = json_object_get(response,"error");
        json_t *status = json_object_get(response,"status");
        if ((error && !json_is_null(error)) || (status && strcmp(field(response,"status"),"completed"))) return -1;
        size_t i;
        json_array_foreach(json_object_get(response,"output"),i,item)
            if (responses_replay_save_item(item,i)) return -1;
    }
    return 0;
}

// Anchor each group of preceding reasoning items to a verified call ID.
// No raw output or extension can replace an actual dispatch or local receipt.
int responses_replay_seal(json_t *calls) {
    if (!pv.grok_pairs) pv.grok_pairs = json_object();
    if (!pv.grok_pairs) return -1;
    size_t i, cursor = 0;
    json_t *call;
    json_array_foreach(calls,i,call) {
        size_t index = json_integer_value(json_object_get(call,"index"));
        json_t *item = json_array_get(pv.grok_items,index);
        const char *id = field(call,"id");
        if (strcmp(field(item,"type"),"function_call") || strcmp(field(item,"call_id"),id) ||
            json_object_get(pv.grok_pairs,id) || json_object_size(pv.grok_pairs) >= 1024) return -1;
        json_t *record = json_pack("{s:O,s:[]}","function",json_object_get(call,"function"),"before");
        if (!record || json_object_set_new(pv.grok_pairs,id,record)) return -1;
        for (; cursor < index; ++cursor) {
            json_t *row = json_array_get(pv.grok_items,cursor);
            if (strcmp(field(row,"type"),"reasoning") || !*field(row,"encrypted_content")) continue;
            json_t *summary = json_object_get(row,"summary");
            json_t *reason = json_pack("{s:s,s:s,s:s,s:[]}","type","reasoning","id",field(row,"id"),
                                       "encrypted_content",field(row,"encrypted_content"),"summary");
            if (!reason || json_array_append_new(json_object_get(record,"before"),reason)) return -1;
            if (json_is_array(summary) && json_object_set(reason,"summary",summary)) return -1;
        }
        if (*field(item,"id") && json_object_set(record,"id",json_object_get(item,"id"))) return -1;
        if (*field(item,"status") && json_object_set(record,"status",json_object_get(item,"status"))) return -1;
        size_t bytes = json_dumpb(record,NULL,0,JSON_COMPACT);
        if (!bytes || bytes > GPT_LIMIT - pv.grok_bytes) return -1;
        pv.grok_bytes += bytes;
    }
    return 0;
}

static int responses_replay_attach(json_t *request) {
    if (!pv.grok_pairs) return 0;
    json_t *input = json_object_get(request,"input"), *row, *out = json_array();
    size_t i, count = 0;
    int rc = -1;
    if (!out) return -1;
    json_array_foreach(input,i,row) {
        if (!strcmp(field(row,"type"),"function_call")) {
            json_t *record = json_object_get(pv.grok_pairs,field(row,"call_id"));
            if (record) {
                json_t *fn = json_object_get(record,"function");
                if (!json_equal(json_object_get(fn,"name"),json_object_get(row,"name")) ||
                    !json_equal(json_object_get(fn,"arguments"),json_object_get(row,"arguments")) ||
                    json_array_extend(out,json_object_get(record,"before"))) goto done;
                if (*field(record,"id") && json_object_set(row,"id",json_object_get(record,"id"))) goto done;
                if (*field(record,"status") && json_object_set(row,"status",json_object_get(record,"status"))) goto done;
                count++;
            }
        }
        if (json_array_append(out,row)) goto done;
    }
    if (count == json_object_size(pv.grok_pairs)) rc = json_object_set(request,"input",out);
done:
    json_decref(out);
    return rc;
}
