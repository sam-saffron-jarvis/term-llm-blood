#define _GNU_SOURCE
#include "internal/classify/transport/http.h"
#include "internal/guardian/guardian.h"
#include "internal/llm/factory/provider.h"
#include "internal/llm/providers/responses/responses.h"
#include "internal/tools/local_tools.h"
#include <limits.h>
#include <stdio.h>
#include <sys/stat.h>
#include <time.h>
#include <unistd.h>

// Blood @export entrypoints (src/internal/guardian/control.blood).
// Return codes: 1=ok/allow, 2=deny/unchanged/warned, -1=error, -2=short buffer, 0=trap (fail closed).
extern int32_t term_guardian_action(const uint8_t *req, size_t req_len, uint8_t *out, size_t cap, uint64_t *out_len);
extern int32_t term_guardian_action_equal(const uint8_t *a, size_t a_len, const uint8_t *b, size_t b_len);
extern int32_t term_guardian_compat_body(const uint8_t *msgs, size_t msgs_len, uint8_t *out, size_t cap, uint64_t *out_len);
extern int32_t term_guardian_decision(const uint8_t *content, size_t len, uint8_t *out, size_t cap, uint64_t *out_len);
extern int32_t term_guardian_log(const uint8_t *req, size_t req_len, uint8_t *out, size_t cap, uint64_t *out_len);
extern int32_t term_guardian_setup(const uint8_t *req, size_t req_len, uint8_t *out, size_t cap, uint64_t *out_len);
extern int32_t term_guardian_start(const uint8_t *req, size_t req_len, uint8_t *out, size_t cap, uint64_t *out_len, uint64_t *reply_len);
extern int32_t term_guardian_unattended(const uint8_t *name, size_t len);

// Single foreground CLI state holder: config snapshot (with secrets, never
// serialized whole to Blood), active target metadata, pending validated call,
// and canonical proposed action bytes.
static json_t *config, *pending;
static char *proposed, *policy, *active_provider, *active_model, *classify_log_path;
static bool active_ready, delegated, has_classify, unattended, log_warned;
static char err_buf[256];

static const char *copy_err(const uint8_t *out, uint64_t len, const char *fallback) {
    if (!out || !len || len >= sizeof err_buf) return fallback;
    memcpy(err_buf, out, (size_t)len);
    err_buf[len] = '\0';
    return err_buf;
}

void guardian_abort(void) {
    guardian_pop();
    json_decref(pending); pending = NULL;
    free(proposed); proposed = NULL;
}

void guardian_close(void) {
    guardian_abort();
    free(policy); policy = NULL;
    free(active_provider); active_provider = NULL;
    free(active_model); active_model = NULL;
    free(classify_log_path); classify_log_path = NULL;
    active_ready = delegated = has_classify = unattended = false;
}

void guardian_snapshot(json_t *root) {
    guardian_close();
    json_decref(config); config = json_incref(root);
    classify_snapshot(root);
}

// --- Explicit non-secret config allowlist for Blood (Security Invariant #5) ---

enum { F_STR, F_OPT_STR, F_ENABLED, F_TIMEOUT, F_CONF, F_STRLIST, F_ALLOWED };

static bool public_ascii_blank(const char *s, size_t n) {
    for (size_t i = 0; i < n; ++i) {
        unsigned char c = (unsigned char)s[i];
        if (c != ' ' && (c < '\t' || c > '\r')) return false;
    }
    return true;
}

static json_t *copy_field(json_t *v, int kind) {
    if (!v) return NULL;
    if (kind == F_ENABLED) return json_boolean(json_is_true(v));
    if (json_is_null(v)) return (kind == F_STR) ? json_false() : json_null();
    if (kind == F_STR || kind == F_OPT_STR)
        return json_is_string(v) ? json_stringn(json_string_value(v), json_string_length(v)) : json_false();
    if (kind == F_TIMEOUT) {
        if (json_is_integer(v)) return json_integer(json_integer_value(v));
        return json_is_string(v) ? json_stringn(json_string_value(v), json_string_length(v)) : json_false();
    }
    if (kind == F_CONF) {
        if (json_is_integer(v)) return json_integer(json_integer_value(v));
        if (json_is_real(v)) return json_real(json_real_value(v));
        return json_is_string(v) ? json_stringn(json_string_value(v), json_string_length(v)) : json_false();
    }
    if (!json_is_array(v)) return json_false();
    size_t count = json_array_size(v);
    bool bounded = (kind == F_ALLOWED);
    if (bounded && count > 4096) return json_false();
    json_t *arr = json_array();
    if (!arr) return NULL;
    for (size_t i = 0; i < count; ++i) {
        json_t *item = json_array_get(v, i);
        if (!json_is_string(item)) { json_decref(arr); return json_false(); }
        const char *s = json_string_value(item);
        size_t n = json_string_length(item);
        if (bounded && (n > 8192 || memchr(s, 0, n))) { json_decref(arr); return json_false(); }
        if (json_array_append_new(arr, json_stringn(s, n))) { json_decref(arr); return NULL; }
    }
    return arr;
}

typedef struct { const char *key; int kind; } AllowField;

static bool copy_allow_fields(json_t *src, json_t *dst, const AllowField *fields, size_t count) {
    for (size_t i = 0; i < count; ++i) {
        json_t *v = json_object_get(src, fields[i].key);
        if (!v) continue;
        json_t *c = copy_field(v, fields[i].kind);
        if (!c || json_object_set_new(dst, fields[i].key, c)) { json_decref(c); return false; }
    }
    return true;
}

static json_t *project_obj(json_t *src, bool allow_null, const AllowField *fields, size_t count) {
    if (!src) return NULL;
    if (allow_null && json_is_null(src)) return json_null();
    if (!json_is_object(src)) return json_false();
    json_t *dst = json_object();
    if (!dst || !copy_allow_fields(src, dst, fields, count)) { json_decref(dst); return NULL; }
    return dst;
}

static bool set_projected(json_t *dst, const char *key, json_t *src, json_t *val) {
    if (!src) return true;
    return val && json_object_set_new(dst, key, val) == 0;
}

static json_t *project_map(json_t *src, bool allow_null_map, bool allow_null_entry,
                           const AllowField *fields, size_t count) {
    if (!src) return NULL;
    if (allow_null_map && json_is_null(src)) return json_null();
    if (!json_is_object(src)) return json_false();
    json_t *dst = json_object();
    if (!dst) return NULL;
    const char *k; json_t *entry;
    json_object_foreach(src, k, entry) {
        json_t *pe = project_obj(entry, allow_null_entry, fields, count);
        if (!pe || json_object_set_new(dst, k, pe)) { json_decref(pe); json_decref(dst); return NULL; }
    }
    return dst;
}

// Projects ONLY non-secret fields needed by mode.blood and target.blood.
// API keys, tokens, headers, base URLs, proxy URLs/tokens, and unknown keys never cross.
json_t *guardian_public_config(json_t *root) {
    if (!root) return NULL;
    if (!json_is_object(root)) return json_false();
    json_t *out = json_object();
    if (!out) return NULL;

    static const AllowField f_default[] = {{"default_mode", F_STR}};
    static const AllowField f_mode[] = {{"approval_mode", F_STR}};
    static const AllowField f_root[] = {{"default_provider", F_STR}};
    static const AllowField f_guard[] = {
        {"enabled", F_ENABLED}, {"backend", F_OPT_STR}, {"provider", F_STR},
        {"model", F_STR}, {"timeout_seconds", F_TIMEOUT}, {"policy_path", F_STR},
    };
    static const AllowField f_fb[] = {{"provider", F_OPT_STR}, {"model", F_OPT_STR}, {"log_path", F_OPT_STR}};
    static const AllowField f_gc[] = {{"provider", F_OPT_STR}, {"min_confidence", F_CONF}};
    static const AllowField f_prov[] = {
        {"enabled", F_ENABLED}, {"model", F_STR}, {"fast_provider", F_STR},
        {"fast_model", F_STR}, {"allowed_models", F_ALLOWED},
    };
    static const AllowField f_cl_root[] = {{"default_provider", F_OPT_STR}};
    static const AllowField f_cl_prov[] = {
        {"type", F_OPT_STR}, {"model", F_OPT_STR}, {"images", F_OPT_STR}, {"timeout_seconds", F_TIMEOUT},
    };
    static const AllowField f_proxy[] = {{"providers", F_STRLIST}, {"direct", F_STRLIST}};

    static const char *mode_secs[] = {"chat", "ask", "edit", "exec", "loop"};
    json_t *sec = json_object_get(root, "approval");
    if (!set_projected(out, "approval", sec, project_obj(sec, false, f_default, 1))) goto fail;
    for (size_t i = 0; i < 5; ++i) {
        sec = json_object_get(root, mode_secs[i]);
        if (!set_projected(out, mode_secs[i], sec, project_obj(sec, false, f_mode, 1))) goto fail;
    }
    json_t *serve = json_object_get(root, "serve");
    if (serve) {
        json_t *sd = project_obj(serve, false, f_mode, 1);
        json_t *mcp = json_is_object(serve) ? json_object_get(serve, "mcp") : NULL;
        if (!sd || (mcp && !set_projected(sd, "mcp", mcp, project_obj(mcp, false, f_mode, 1))) ||
            json_object_set_new(out, "serve", sd)) { json_decref(sd); goto fail; }
    }
    if (!copy_allow_fields(root, out, f_root, 1)) goto fail;

    json_t *g = json_object_get(root, "guardian");
    if (g) {
        json_t *gd = project_obj(g, false, f_guard, sizeof(f_guard) / sizeof(f_guard[0]));
        json_t *fb = json_is_object(g) ? json_object_get(g, "fallback") : NULL;
        json_t *gc = json_is_object(g) ? json_object_get(g, "classify") : NULL;
        if (!gd ||
            (fb && !set_projected(gd, "fallback", fb, project_obj(fb, true, f_fb, 3))) ||
            (gc && !set_projected(gd, "classify", gc, project_obj(gc, true, f_gc, 2))) ||
            json_object_set_new(out, "guardian", gd)) { json_decref(gd); goto fail; }
    }
    json_t *provs = json_object_get(root, "providers");
    if (!set_projected(out, "providers", provs, project_map(provs, false, false, f_prov, 5))) goto fail;

    json_t *cl = json_object_get(root, "classify");
    if (cl) {
        json_t *cd = project_obj(cl, true, f_cl_root, 1);
        json_t *cp = json_is_object(cl) ? json_object_get(cl, "providers") : NULL;
        if (!cd || (cp && !set_projected(cd, "providers", cp, project_map(cp, true, true, f_cl_prov, 4))) ||
            json_object_set_new(out, "classify", cd)) { json_decref(cd); goto fail; }
    }
    json_t *px = json_object_get(root, "proxy");
    if (px) {
        json_t *pxd = project_obj(px, true, f_proxy, 2);
        if (!pxd) goto fail;
        if (json_is_object(px)) {
            json_t *url = json_object_get(px, "url");
            int url_state = 0;
            if (url && !json_is_null(url)) {
                const char *us = json_string_value(url);
                size_t un = json_string_length(url);
                url_state = (!us || memchr(us, 0, un)) ? -1 : (public_ascii_blank(us, un) ? 0 : 1);
            }
            if (json_object_set_new(pxd, "url_state", json_integer(url_state))) { json_decref(pxd); goto fail; }
        }
        if (json_object_set_new(out, "proxy", pxd)) { json_decref(pxd); goto fail; }
    }
    return out;
fail:
    json_decref(out);
    return NULL;
}

// --- Narrow C callbacks imported by Blood's GuardianNative service ---

static bool copy_cstr(const uint8_t *bytes, size_t len, char *buf, size_t cap) {
    if ((!bytes && len) || len >= cap || (len && memchr(bytes, 0, len))) return false;
    if (len) memcpy(buf, bytes, len);
    buf[len] = '\0';
    return true;
}

int32_t term_guardian_valid_name(const uint8_t *bytes, size_t len) {
    char buf[256];
    return copy_cstr(bytes, len, buf, sizeof buf) && provider_valid_name(buf) ? 1 : 0;
}

int32_t term_guardian_valid_model(const uint8_t *bytes, size_t len) {
    char buf[512];
    return copy_cstr(bytes, len, buf, sizeof buf) && provider_valid_model(buf) ? 1 : 0;
}

int32_t term_guardian_has_spec(const uint8_t *bytes, size_t len) {
    char buf[256];
    return copy_cstr(bytes, len, buf, sizeof buf) && provider_spec(buf) != NULL ? 1 : 0;
}

int32_t term_guardian_provider_allowed(const uint8_t *entry_bytes, size_t entry_len,
                                       const uint8_t *model_bytes, size_t model_len) {
    char model[512];
    if (!copy_cstr(model_bytes, model_len, model, sizeof model)) return 0;
    json_t *entry = entry_len ? json_loadb((const char *)entry_bytes, entry_len, JSON_REJECT_DUPLICATES, NULL) : NULL;
    if (entry_len && !entry) return 0;
    int ok = provider_allowed(entry, model);
    json_decref(entry);
    return ok ? 1 : 0;
}

int64_t term_guardian_gpt_base_model(const uint8_t *model_bytes, size_t model_len,
                                     uint8_t *out, size_t out_cap) {
    char model[512];
    if (!out || !copy_cstr(model_bytes, model_len, model, sizeof model)) return -1;
    json_t *wire = gpt_model(model, NULL);
    const char *base = json_string_value(json_object_get(wire, "model"));
    int64_t rc = -1;
    if (base) {
        size_t n = strlen(base);
        if (n <= out_cap) { memcpy(out, base, n); rc = (int64_t)n; }
    }
    json_decref(wire);
    return rc;
}

int32_t term_guardian_resolve_scope(int32_t is_shell, int32_t is_write,
                                    const uint8_t *path_bytes, size_t path_len,
                                    uint8_t *out, size_t out_cap, uint64_t *out_len) {
    *out_len = 0;
    if (!out || (!path_bytes && path_len) || (path_len && memchr(path_bytes, 0, path_len)))
        return -1;
    // Dynamically allocate `path` so paths longer than PATH_MAX reach
    // tool_path/tool_shell_directory and return their exact error string.
    char *path = malloc(path_len + 1);
    const char *err = "guardian could not build the proposed action";
    if (!path) goto fail;
    if (path_len) memcpy(path, path_bytes, path_len);
    path[path_len] = '\0';

    err = NULL;
    char *workdir = getcwd(NULL, 0);
    if (!workdir) {
        free(path);
        err = "guardian could not resolve the current working directory";
        goto fail;
    }
    char *scope = is_shell ? tool_shell_directory(*path ? path : workdir, &err)
                           : tool_path(path, true, is_write != 0, &err);
    if (!scope) {
        free(path);
        free(workdir);
        goto fail;
    }
    if (is_shell && *path) {
        struct stat st;
        if (stat(scope, &st) || !S_ISDIR(st.st_mode)) {
            free(scope); free(workdir); free(path);
            err = "shell working_dir must be an existing directory";
            goto fail;
        }
    }
    free(path);
    size_t wd_len = strlen(workdir), sc_len = strlen(scope);
    size_t need = wd_len + 1 + sc_len;
    if (need > out_cap) {
        free(scope); free(workdir);
        *out_len = (uint64_t)need;
        return -2;
    }
    memcpy(out, workdir, wd_len);
    out[wd_len] = '\0';
    memcpy(out + wd_len + 1, scope, sc_len);
    *out_len = (uint64_t)need;
    free(scope); free(workdir);
    return 1;
fail:
    if (err) {
        size_t n = strlen(err);
        if (n > out_cap) {
            *out_len = (uint64_t)n;
            return -2;
        }
        memcpy(out, err, n);
        *out_len = (uint64_t)n;
    }
    return -1;
}

int32_t term_guardian_probe_reviewer(const uint8_t *prov_bytes, size_t prov_len,
                                     const uint8_t *model_bytes, size_t model_len) {
    char prov[256], model[512];
    if (!config || !tool_base || !copy_cstr(prov_bytes, prov_len, prov, sizeof prov) ||
        !copy_cstr(model_bytes, model_len, model, sizeof model)) return 0;
    const char *reason = guardian_push(config, prov, model, tool_config);
    guardian_pop();
    return reason == NULL ? 1 : 0;
}

int32_t term_guardian_select_reviewer(const uint8_t *prov_bytes, size_t prov_len,
                                      const uint8_t *model_bytes, size_t model_len) {
    char prov[256], model[512];
    if (!config || !tool_base || !copy_cstr(prov_bytes, prov_len, prov, sizeof prov) ||
        !copy_cstr(model_bytes, model_len, model, sizeof model)) return 0;
    return guardian_push(config, prov, model, tool_config) == NULL ? 1 : 0;
}

// --- Thin external C entrypoints delegating all logic to Blood ---

int guardian_compat_body(json_t *body) {
    json_t *messages = json_object_get(body, "messages");
    if (!messages) return 0;
    char *in = json_dumps(messages, JSON_ENCODE_ANY | JSON_COMPACT);
    if (!in) return -1;
    size_t in_len = strlen(in), cap = in_len + 256;
    uint8_t *out = malloc(cap);
    if (!out) { free(in); return -1; }
    uint64_t out_len = 0;
    int32_t rc = term_guardian_compat_body((const uint8_t *)in, in_len, out, cap, &out_len);
    free(in);
    int res = -1;
    if (rc == 2) {
        res = 0;
    } else if (rc == 1 && out_len <= cap) {
        json_t *next = json_loadb((const char *)out, (size_t)out_len, JSON_ALLOW_NUL | JSON_REJECT_DUPLICATES, NULL);
        if (next && json_object_set_new(body, "messages", next) == 0) res = 0;
        else json_decref(next);
    }
    free(out);
    return res;
}

static char *setup(json_t *req, const char **err) {
    guardian_close();
    const char *surface = tool_str(req, "surface"), *cli = tool_str(req, "cli");
    if (!config || !surface || !cli) { *err = "cannot verify approval configuration"; return NULL; }
    json_t *pub = guardian_public_config(config);
    if (!pub) { *err = "cannot verify approval configuration"; return NULL; }

    json_t *env = json_pack("{s:b,s:o,s:b,s:s,s:b,s:s,s:b,s:b,s:b,s:b,s:s}",
        "has_config", 1, "config", pub,
        "has_surface", 1, "surface", surface,
        "has_cli", 1, "cli", cli,
        "resume", json_is_true(json_object_get(req, "resume")),
        "needed", json_is_true(json_object_get(req, "needed")),
        "interactive", json_is_true(json_object_get(req, "interactive")),
        "has_tool_base", tool_base != NULL,
        "tool_base", tool_base ? tool_base : "");
    char *encoded = env ? json_dumps(env, JSON_COMPACT) : NULL;
    json_decref(env);
    if (!encoded) { *err = "cannot verify approval configuration"; return NULL; }

    size_t in_len = strlen(encoded), cap = in_len * 2 + 2u * 1024u * 1024u;
    uint8_t *out = malloc(cap);
    if (!out) { free(encoded); *err = "cannot verify approval configuration"; return NULL; }
    uint64_t out_len = 0;
    int32_t rc = term_guardian_setup((const uint8_t *)encoded, in_len, out, cap, &out_len);
    free(encoded);
    if (rc != 1 || out_len > cap) {
        guardian_close();
        *err = rc == -1 ? copy_err(out, out_len, "cannot verify approval configuration")
                        : "cannot verify approval configuration";
        free(out);
        return NULL;
    }

    json_t *res = json_loadb((const char *)out, (size_t)out_len, JSON_REJECT_DUPLICATES, NULL);
    free(out);
    const char *kind = tool_str(res, "kind"), *reply_s = tool_str(res, "reply");
    if (!kind || !reply_s) { json_decref(res); guardian_close(); *err = "cannot verify approval configuration"; return NULL; }

    char *reply = strdup(reply_s);
    if (!reply) { json_decref(res); guardian_close(); return NULL; }
    if (!strcmp(kind, "yolo")) {
        unattended = true;
    } else if (!strcmp(kind, "auto")) {
        const char *p = tool_str(res, "provider"), *m = tool_str(res, "model"),
                   *pol = tool_str(res, "policy"), *lp = tool_str(res, "log_path");
        active_provider = p ? strdup(p) : NULL;
        active_model = m ? strdup(m) : NULL;
        policy = pol ? strdup(pol) : NULL;
        classify_log_path = lp ? strdup(lp) : NULL;
        delegated = json_is_true(json_object_get(res, "delegated"));
        has_classify = json_is_true(json_object_get(res, "has_classify"));
        if (!active_provider || !active_model || !policy || !classify_log_path) {
            free(reply); json_decref(res); guardian_close(); return NULL;
        }
        active_ready = true;
    }
    json_decref(res);
    *err = NULL;
    return reply;
}

static char *start_review(json_t *req, const char **err) {
    guardian_abort();
    json_t *call = json_object_get(req, "call");
    const char *name = tool_str(call, "name");
    if (!name || !policy || !active_ready || json_object_size(call) != 2) return NULL;
    json_t *args = json_object_get(call, "arguments");
    json_t *messages = json_object_get(req, "messages");

    json_t *env = json_pack("{s:s,s:O,s:O,s:s,s:s,s:s,s:b,s:b,s:b}",
        "name", name,
        "args", args ? args : json_null(),
        "messages", messages ? messages : json_null(),
        "provider", active_provider ? active_provider : "",
        "model", active_model ? active_model : "",
        "policy", policy,
        "delegated", delegated,
        "has_classify", has_classify,
        "has_tool_base", tool_base != NULL);
    char *encoded = env ? json_dumps(env, JSON_COMPACT) : NULL;
    json_decref(env);
    if (!encoded) { *err = "Guardian could not review this exact action"; return NULL; }

    size_t in_len = strlen(encoded), cap = in_len * 2 + 2u * 1024u * 1024u;
    uint8_t *out = malloc(cap);
    if (!out) { free(encoded); *err = "Guardian could not review this exact action"; return NULL; }
    uint64_t out_len = 0, reply_len = 0;
    int32_t rc = term_guardian_start((const uint8_t *)encoded, in_len, out, cap, &out_len, &reply_len);
    free(encoded);
    if (rc != 1 || out_len > cap || reply_len > out_len) {
        guardian_pop();
        *err = rc == -1 ? copy_err(out, out_len, "Guardian could not review this exact action")
                        : "Guardian could not review this exact action";
        free(out);
        return NULL;
    }

    size_t act_len = (size_t)(out_len - reply_len);
    char *reply = malloc((size_t)reply_len + 1);
    char *action_json = malloc(act_len + 1);
    if (!reply || !action_json) {
        guardian_pop();
        free(out); free(reply); free(action_json);
        *err = "Guardian could not review this exact action";
        return NULL;
    }
    if (reply_len) memcpy(reply, out, (size_t)reply_len);
    reply[reply_len] = '\0';
    if (act_len) memcpy(action_json, out + reply_len, act_len);
    action_json[act_len] = '\0';
    free(out);
    *err = NULL;
    pending = json_incref(call);
    proposed = action_json;
    return reply;
}

// The only possible execution argument is the original, validated call, not
// a reviewer echo. Transfer ownership once, before any potential side effect.
json_t *guardian_take(json_t *req, const char **err) {
    json_t *call = pending; pending = NULL;
    char *action_bytes = proposed; proposed = NULL;
    guardian_pop();

    json_t *ans_val = json_object_get(req, "answer");
    const char *answer = json_string_value(ans_val);
    size_t ans_len = json_string_length(ans_val);
    uint8_t dec_buf[16384];
    uint64_t dec_len = 0;
    int32_t verdict = (call && action_bytes && answer && strlen(answer) == ans_len)
        ? term_guardian_decision((const uint8_t *)answer, ans_len, dec_buf, sizeof dec_buf, &dec_len)
        : -1;

    if (verdict == 1) {
        const char *name = tool_str(call, "name");
        json_t *args = json_object_get(call, "arguments");
        json_t *areq = json_pack("{s:b,s:s,s:b,s:O}",
            "has_name", name != NULL, "name", name ? name : "",
            "has_args", args != NULL, "args", args ? args : json_null());
        char *areq_s = areq ? json_dumps(areq, JSON_COMPACT) : NULL;
        json_decref(areq);
        size_t cap = areq_s ? strlen(areq_s) * 2 + 131072 : 0;
        uint8_t *now = cap ? malloc(cap) : NULL;
        uint64_t now_len = 0;
        int32_t act_rc = (areq_s && now)
            ? term_guardian_action((const uint8_t *)areq_s, strlen(areq_s), now, cap, &now_len)
            : -1;
        free(areq_s);
        size_t expected_len = strlen(action_bytes);
        bool same = act_rc == 1 && now_len <= cap && (
            ((size_t)now_len == expected_len && memcmp(now, action_bytes, expected_len) == 0) ||
            term_guardian_action_equal(now, (size_t)now_len, (const uint8_t *)action_bytes, expected_len) == 1);
        if (!same) verdict = -1;
        free(now);
    }
    free(action_bytes);
    if (verdict != 1) {
        json_decref(call);
        *err = verdict == 2 ? "Guardian denied action" : "Guardian review failed; action denied";
        return NULL;
    }
    return call;
}

char *guardian_control(const char *op, json_t *req, const char **err) {
    if (!strcmp(op, "guard_setup")) return setup(req, err);
    if (!strcmp(op, "guard_start")) return start_review(req, err);
    if (!strcmp(op, "guard_abort")) { guardian_abort(); return strdup("ok"); }
    if (!strcmp(op, "guard_judge")) {
        json_t *ans_val = json_object_get(req, "answer");
        const char *answer = json_string_value(ans_val);
        size_t ans_len = json_string_length(ans_val);
        uint8_t out[16384];
        uint64_t out_len = 0;
        int32_t rc = (answer && strlen(answer) == ans_len)
            ? term_guardian_decision((const uint8_t *)answer, ans_len, out, sizeof out, &out_len)
            : -1;
        if ((rc == 1 || rc == 2) && out_len <= sizeof out) {
            char *res = malloc((size_t)out_len + 1);
            if (res) { memcpy(res, out, (size_t)out_len); res[out_len] = '\0'; return res; }
        }
        *err = "invalid Guardian verdict";
        return NULL;
    }
    if (!strcmp(op, "guard_policy")) return policy ? strdup(policy) : NULL;
    if (!strcmp(op, "guard_log")) {
        const char *record = tool_str(req, "record");
        if (!record || !has_classify) return NULL;
        const char *home = getenv("HOME"), *xdg = getenv("XDG_DATA_HOME");
        json_t *lreq = json_pack("{s:s,s:s,s:s,s:s,s:I,s:I,s:b}",
            "configured", classify_log_path ? classify_log_path : "",
            "fields", record,
            "home", home ? home : "",
            "xdg", xdg ? xdg : "",
            "now", (json_int_t)time(NULL),
            "path_max", (json_int_t)PATH_MAX,
            "warned", log_warned);
        char *encoded = lreq ? json_dumps(lreq, JSON_COMPACT) : NULL;
        json_decref(lreq);
        if (!encoded) return NULL;
        uint8_t out[512];
        uint64_t out_len = 0;
        int32_t rc = term_guardian_log((const uint8_t *)encoded, strlen(encoded), out, sizeof out, &out_len);
        free(encoded);
        if ((rc == 1 || rc == 2) && out_len <= sizeof out) {
            if (rc == 2) log_warned = true;
            char *res = malloc((size_t)out_len + 1);
            if (res) { memcpy(res, out, (size_t)out_len); res[out_len] = '\0'; return res; }
        }
        return NULL;
    }
    return NULL;
}

bool guardian_unattended(const char *name) {
    return unattended && name && term_guardian_unattended((const uint8_t *)name, strlen(name)) == 1;
}
