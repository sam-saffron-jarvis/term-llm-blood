#define _GNU_SOURCE
#include "internal/agents/profile/tool_dispatch.h"
#include "internal/agents/profile/memory_schema.h"
#include "internal/agents/profile/script_runner.h"
#include "internal/agents/profile/tool_schema.h"
#include "internal/agents/profile/installed_profile_session.h"
#include "internal/tools/local_tools.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#define INSTALLED_PROFILE_MAX_TOOLS 32u
#define PROFILE_HISTORY_RESULT_MAX (128u * 1024u)

// All entries are derived from the trusted profile/session envelope at open;
// model arguments never participate in script, environment, or database selection.
static json_t *scope, *defs_by_name, *selected;
static struct {
    char *name, *exact;
    ProfileScriptRunner *script;
} pending;

static const char *text(const json_t *obj, const char *key) {
    json_t *v = json_object_get(obj, key);
    const char *s = json_string_value(v);
    return s && strlen(s) == json_string_length(v) ? s : NULL;
}

void profile_host_forget(void) {
    free(pending.name);
    free(pending.exact);
    if (pending.script) profile_runner_free(pending.script);
    memset(&pending, 0, sizeof pending);
}

void profile_host_close(void) {
    profile_host_forget();
    json_decref(selected); selected = NULL;
    json_decref(defs_by_name); defs_by_name = NULL;
    json_decref(scope); scope = NULL;
}

static bool terminal(int mode) {
    return mode == 0 && isatty(STDIN_FILENO) && isatty(STDOUT_FILENO) && isatty(STDERR_FILENO);
}

static bool reserved(const char *name, const json_t *catalog) {
    static const char *const other[] = {
        "memory_recall", "memory_inspect", "session_search", "session_read",
        "spawn_script", "wait_script", "cancel_script", "swarm_run", "search_skills",
        "activate_skill", "read_skill_resource", "web_search", "show_image"
    };
    for (size_t i = 0; i < sizeof other / sizeof other[0]; ++i)
        if (!strcmp(name, other[i])) return true;
    size_t i;
    json_t *def;
    json_array_foreach(catalog, i, def) {
        const char *candidate = text(json_object_get(def, "function"), "name");
        if (candidate && !strcmp(name, candidate)) return true;
    }
    return false;
}

static bool add_definition(const char *name, json_t *definition, json_t *custom) {
    json_t *fn = json_object_get(definition, "function");
    const char *entry_name = text(fn, "name");
    const char *type = text(definition, "type");
    if (!type || strcmp(type, "function") || !entry_name || strcmp(entry_name, name) ||
        json_object_get(defs_by_name, name) || profile_schema_check(json_object_get(fn, "parameters")))
        return false;
    json_t *item = json_pack("{s:O}", "definition", definition);
    bool ok = item && (!custom || !json_object_set(item, "custom", custom)) &&
              !json_object_set(defs_by_name, name, item);
    json_decref(item);
    return ok;
}

bool profile_host_open(json_t *grant, const json_t *builtin_catalog, int mode, const char **err) {
    profile_host_close();
    if (!grant) return true;
    const char *root = text(grant, "root"), *key = text(grant, "key"), *db = text(grant, "sessions");
    json_t *custom = json_object_get(grant, "custom"), *sessions = json_object_get(grant, "session_tools");
    if (!terminal(mode) || !json_is_object(grant) || json_object_size(grant) != 5 ||
        !root || root[0] != '/' || !key || !*key || strlen(key) > 255 || !strcmp(key, ".") ||
        !strcmp(key, "..") || strpbrk(key, "/\\") || !db ||
        !json_is_array(custom) || json_array_size(custom) > INSTALLED_PROFILE_MAX_TOOLS ||
        !json_is_array(sessions) || json_array_size(sessions) > 2 ||
        (json_array_size(sessions) ? db[0] != '/' : *db != '\0')) goto fail;
    defs_by_name = json_object();
    selected = json_object();
    if (!defs_by_name || !selected) goto fail;
    size_t i;
    json_t *tool;
    json_array_foreach(custom, i, tool) {
        const char *name = text(tool, "name"), *desc = text(tool, "description"), *script = text(tool, "script");
        json_t *schema = json_object_get(tool, "schema"), *env = json_object_get(tool, "env");
        json_t *timeout = json_object_get(tool, "timeout_seconds");
        if (!json_is_object(tool) || json_object_size(tool) != 6 ||
            !name || strlen(name) > 64 || tool_validate_name(json_object_get(tool, "name"), NULL) ||
            reserved(name, builtin_catalog) || !desc || !*desc || strlen(desc) > 4096 || !script || !*script ||
            !json_is_integer(timeout) || json_integer_value(timeout) < 1 ||
            json_integer_value(timeout) > PROFILE_RUNNER_TIMEOUT_MAX || !json_is_object(schema) ||
            !profile_script_decl_valid(key, name, script, env, (int)json_integer_value(timeout)) ||
            (!strcmp(name, "memory_write") && !profile_memory_declaration(key, script, env, schema))) goto fail;
        json_t *def = json_pack("{s:s,s:{s:s,s:s,s:O}}", "type", "function", "function",
            "name", name, "description", desc, "parameters", schema);
        bool ok = def && add_definition(name, def, tool);
        json_decref(def);
        if (!ok) goto fail;
    }
    json_array_foreach(sessions, i, tool) {
        const char *name = json_string_value(tool);
        if (!name || strlen(name) != json_string_length(tool) ||
            (strcmp(name, "session_search") && strcmp(name, "session_read"))) goto fail;
        json_t *def = profile_history_spec(name);
        bool ok = def && add_definition(name, def, NULL);
        json_decref(def);
        if (!ok) goto fail;
    }
    scope = json_incref(grant);
    return true;
fail:
    profile_host_close();
    *err = "Invalid installed profile tool grant or unsupported schema";
    return false;
}

bool profile_host_has(const char *name) {
    return name && json_object_get(defs_by_name, name);
}

bool profile_host_add(const char *name, json_t *defs, json_t *enabled) {
    json_t *definition = json_object_get(json_object_get(defs_by_name, name), "definition");
    json_t *schema = json_object_get(json_object_get(definition, "function"), "parameters");
    return schema && !json_object_get(enabled, name) && !json_object_get(selected, name) &&
           !json_object_set(enabled, name, schema) && !json_array_append(defs, definition) &&
           !json_object_set(selected, name, json_true());
}

bool profile_host_all_added(void) {
    return json_object_size(defs_by_name) == json_object_size(selected);
}

static char *exact_arguments(const json_t *schema, const char *name, const json_t *args, const char **err) {
    *err = profile_schema_validate(schema, args);
    if (*err) return NULL;
    if (!strcmp(name, "memory_write") && !profile_memory_validate(args)) {
        *err = "Invalid memory write scope or expected SHA";
        return NULL;
    }
    // This spelling is also the exact prompt payload. Escapes preserve every
    // value without admitting control bytes or ambiguous terminal glyphs.
    char *exact = json_dumps(args, JSON_COMPACT | JSON_ENSURE_ASCII);
    if (!exact || strlen(exact) > PROFILE_RUNNER_INPUT_MAX) {
        free(exact);
        *err = "Installed profile arguments exceed the limit";
        return NULL;
    }
    return exact;
}

static char *session_scope_note(void) {
    json_t *label = json_pack("{s:s,s:s}", "session_db", text(scope, "sessions"), "agent", text(scope, "key"));
    char *note = label ? json_dumps(label, JSON_COMPACT | JSON_ENSURE_ASCII) : NULL;
    json_decref(label);
    return note;
}

char *profile_host_call(const char *op, const char *name, const json_t *args,
                    int mode, bool reviewed, const char **err) {
    const char *deny = "Installed profile tool denied: exact terminal approval required";
    bool check = !strcmp(op, "check"), note = !strcmp(op, "profile_note"), take = !strcmp(op, "confirmed");
    if (!take) profile_host_forget();
    if (!scope || !terminal(mode) || reviewed || !json_object_get(selected, name) || (!check && !note && !take)) {
        profile_host_forget();
        *err = deny;
        return NULL;
    }
    json_t *item = json_object_get(defs_by_name, name), *custom = json_object_get(item, "custom");
    json_t *fn = json_object_get(json_object_get(item, "definition"), "function");
    char *exact = exact_arguments(json_object_get(fn, "parameters"), name, args, err);
    if (!exact) {
        profile_host_forget();
        return NULL;
    }
    if (check) {
        free(exact);
        return strdup("profile_confirm");
    }
    if (note) {
        ProfileScriptRunner *runner = NULL;
        char *label = NULL;
        if (custom) {
            const char *script = text(custom, "script");
            int timeout = (int)json_integer_value(json_object_get(custom, "timeout_seconds"));
            runner = profile_runner_pin(text(scope, "root"), text(scope, "key"), name, script,
                json_object_get(custom, "env"), timeout, err);
            if (runner) {
                const char *identity = profile_runner_identity(runner);
                if (identity && asprintf(&label, "Agent: %s\nScript: %s\nSHA-256: %s\nTimeout: %ds",
                        text(scope, "key"), script, identity, timeout) < 0)
                    label = NULL;
            }
        } else label = session_scope_note();
        json_t *preview = label ? json_pack("{s:s,s:s}", "arguments", exact, "scope", label) : NULL;
        free(label);
        char *reply = preview ? json_dumps(preview, JSON_COMPACT) : NULL;
        json_decref(preview);
        if (reply) pending.name = strdup(name);
        if (!reply || !pending.name) {
            if (runner) profile_runner_free(runner);
            free(reply);
            free(exact);
            if (!*err) *err = "Cannot pin installed profile tool for approval";
            return NULL;
        }
        pending.exact = exact;
        pending.script = runner;
        return reply;
    }
    bool approved = pending.name && pending.exact && !strcmp(name, pending.name) &&
                    !strcmp(exact, pending.exact) && (!!pending.script == !!custom);
    free(exact);
    if (!approved) {
        profile_host_forget();
        *err = deny;
        return NULL;
    }
    // Remove the one-shot grant before the operation; no outcome can be retried
    // using the same authorization. The script receives precisely the preview.
    ProfileScriptRunner *runner = pending.script;
    char *approved_args = pending.exact;
    pending.script = NULL;
    pending.exact = NULL;
    profile_host_forget();
    char *result = NULL;
    if (runner) {
        result = profile_runner_call(runner, approved_args, err);
        profile_runner_free(runner);
    } else {
        json_t *receipt = profile_history_run(name, text(scope, "sessions"), text(scope, "key"), args, err);
        if (receipt) {
            result = json_dumps(receipt, JSON_COMPACT | JSON_ENCODE_ANY);
            json_decref(receipt);
            if (!result || strlen(result) > PROFILE_HISTORY_RESULT_MAX) {
                free(result);
                result = NULL;
                *err = "Installed profile session result exceeds the limit";
            }
        }
    }
    free(approved_args);
    return result;
}
