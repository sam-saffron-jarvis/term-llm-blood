#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "internal/session/migrate/session_migrate.h"
#include "internal/app/proxy/legacyconfig/migrate.h"

#include <jansson.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

/* Frozen DDL from the pinned proxy migrations and schema owners. In
 * particular, the temporary v4 pairing and v5 vault tables are not v17 DDL. */
static const char schema_v3[] =
    "CREATE TABLE accounts (name TEXT PRIMARY KEY, kind TEXT NOT NULL, state TEXT NOT NULL, "
    "generation INTEGER NOT NULL, expires INTEGER NOT NULL, updated INTEGER NOT NULL, data TEXT NOT NULL);"
    "CREATE TABLE money_settings(id INTEGER PRIMARY KEY CHECK(id=1),data TEXT NOT NULL);"
    "INSERT INTO money_settings VALUES(1,'{}');"
    "CREATE TABLE money_history(request_id TEXT PRIMARY KEY,started INTEGER NOT NULL,"
    "caller TEXT NOT NULL,route TEXT NOT NULL,data TEXT NOT NULL);"
    "CREATE INDEX money_history_started ON money_history(started,request_id);";
static const char schema_v4[] =
    "CREATE TABLE connect_requests ("
    " id TEXT PRIMARY KEY, secret_hash TEXT NOT NULL, peer TEXT NOT NULL,"
    " status TEXT NOT NULL, expires INTEGER NOT NULL, retained_until INTEGER NOT NULL,"
    " result_expires INTEGER NOT NULL DEFAULT 0, data TEXT NOT NULL"
    ");"
    "CREATE INDEX connect_requests_peer ON connect_requests(peer,status,expires);"
    "CREATE TABLE connect_managed ("
    " account TEXT PRIMARY KEY, route TEXT UNIQUE NOT NULL, prefix TEXT UNIQUE NOT NULL,"
    " authority TEXT NOT NULL, spec TEXT NOT NULL, request_id TEXT NOT NULL"
    ");";
static const char schema_v5[] =
    "DROP TABLE connect_requests; DROP TABLE connect_managed;"
    "CREATE TABLE claude_vault ("
    " id TEXT PRIMARY KEY, caller TEXT NOT NULL, route TEXT NOT NULL, authority TEXT NOT NULL,"
    " account TEXT NOT NULL, identity INTEGER NOT NULL, generation INTEGER NOT NULL,"
    " access_hash TEXT UNIQUE NOT NULL, refresh_hash TEXT UNIQUE NOT NULL,"
    " state TEXT NOT NULL, expires INTEGER NOT NULL, updated INTEGER NOT NULL, data BLOB NOT NULL"
    ");"
    "CREATE INDEX claude_vault_binding ON claude_vault(caller,route,authority,account,identity);";
static const char schema_v6[] =
    "CREATE UNIQUE INDEX callers_external_id ON callers(external_id) WHERE external_id != '' AND revoked = 0;"
    "CREATE TABLE admin_keys ("
    " id TEXT PRIMARY KEY, name TEXT NOT NULL, hash TEXT UNIQUE NOT NULL,"
    " created INTEGER NOT NULL, last_used INTEGER NOT NULL DEFAULT 0"
    ");";
static const char schema_v7[] =
    "CREATE TABLE claude_shared_enrollment ("
    " account TEXT PRIMARY KEY, caller TEXT NOT NULL, route TEXT NOT NULL,"
    " authority TEXT NOT NULL, expires INTEGER NOT NULL, reserved INTEGER NOT NULL DEFAULT 0"
    ");";

/* The v3 backfill decodes the typed request snapshot, not its whole JSON
 * object. Model the relevant Go struct rules: unknown fields discarded, null
 * leaves scalars at zero, and absent versus zero pointers stay distinguishable.
 * Even a wrongly typed field unused for billing rejects the request snapshot. */
enum value_type { STRING, INTEGER, BOOLEAN, NUMBER, OBJECT, LIST, STRING_MAP };
enum presence { REQUIRED, REQUIRED_POINTER, OMIT_ZERO, OPTIONAL };
struct field {
    const char *name;
    enum value_type type;
    enum presence presence;
    const struct field *children;
};
#define REQ(n, t) {#n, t, REQUIRED, NULL}
#define PTR(n, t) {#n, t, REQUIRED_POINTER, NULL}
#define OMIT(n, t) {#n, t, OMIT_ZERO, NULL}
#define OPT(n, t) {#n, t, OPTIONAL, NULL}
#define SUB(n, p, f) {#n, OBJECT, p, f}
#define ARR(n, f) {#n, LIST, OPTIONAL, f}
#define END {NULL, 0, 0, NULL}

static const struct field rate_fields[] = {
    REQ(provider, STRING), REQ(model, STRING), REQ(tier, STRING), REQ(currency, STRING),
    REQ(source, STRING), REQ(asof, STRING), PTR(input_micros_per_million, INTEGER),
    PTR(output_micros_per_million, INTEGER), OPT(cache_read_micros_per_million, INTEGER),
    OPT(cache_write_micros_per_million, INTEGER), OPT(cache_write_1h_micros_per_million, INTEGER), END
};
static const struct field equivalent_fields[] = {
    REQ(kind, STRING), OMIT(model, STRING), OPT(amount_micros, INTEGER), OMIT(currency, STRING),
    OMIT(source, STRING), OMIT(asof, STRING), OMIT(reason, STRING), SUB(rate, OPTIONAL, rate_fields), END
};
static const struct field unit_fields[] = {
    REQ(unit, STRING), REQ(quantity, INTEGER), REQ(amount_micros, INTEGER), END
};
static const struct field money_fields[] = {
    SUB(api_equivalent, OPTIONAL, equivalent_fields), SUB(rate, OPTIONAL, rate_fields),
    SUB(unit_price, OPTIONAL, unit_fields), REQ(billing, STRING), REQ(kind, STRING),
    OPT(amount_micros, INTEGER), OMIT(currency, STRING), OMIT(source, STRING), OMIT(asof, STRING),
    OMIT(reason, STRING), END
};
static const struct field usage_fields[] = {
    REQ(input, INTEGER), REQ(cached_input, INTEGER), REQ(cache_write, INTEGER), REQ(output, INTEGER),
    REQ(reasoning, INTEGER), REQ(total, INTEGER), REQ(model, STRING), REQ(tier, STRING),
    REQ(ambiguous, BOOLEAN), REQ(source, STRING), REQ(turns, INTEGER), OPT(cache_write_1h, INTEGER),
    OPT(venice_cost_micros, INTEGER), OPT(copilot_nano_aiu, INTEGER), OPT(exa_cost_micros, INTEGER),
    OMIT(lyria_completed, BOOLEAN), END
};
static const struct field observed_fields[] = {
    SUB(usage, REQUIRED, usage_fields), REQ(protocol, STRING), END
};
static const struct field choice_fields[] = { REQ(index, INTEGER), REQ(reason, STRING), END };
static const struct field interaction_fields[] = {
    OPT(text_blocks, INTEGER), OPT(audio_blocks, INTEGER), OPT(inline_audio_bytes, INTEGER),
    OPT(audio_mime_type, STRING), OPT(error_count, INTEGER), END
};
static const struct field response_fields[] = {
    OPT(state, STRING), OPT(status, STRING), OPT(finish, STRING), OPT(incomplete_reason, STRING),
    ARR(choices, choice_fields), OPT(cache_write_5m, INTEGER), OPT(cache_write_1h, INTEGER),
    OPT(web_search_requests, INTEGER), OPT(web_fetch_requests, INTEGER),
    SUB(interaction, OPTIONAL, interaction_fields), END
};
static const struct field request_meta_fields[] = {
    OPT(state, STRING), OPT(protocol, STRING), OPT(model, STRING), OPT(reasoning_effort, STRING),
    OPT(reasoning_mode, STRING), OPT(reasoning_context, STRING), OPT(reasoning_summary, STRING),
    OPT(thinking_mode, STRING), OPT(thinking_budget, INTEGER), OPT(thinking_budget_mode, STRING),
    OPT(output_limit, INTEGER), OPT(output_limit_mode, STRING), OPT(service_tier, STRING),
    OPT(temperature, NUMBER), OPT(top_p, NUMBER), OPT(stream, BOOLEAN), OPT(background, BOOLEAN),
    OPT(verbosity, STRING), OPT(tool_choice, STRING), OPT(parallel_tools, BOOLEAN),
    OPT(declared_tools, INTEGER), OPT(multi_agent, BOOLEAN), OPT(agent_limit, INTEGER),
    OPT(cache_mode, STRING), OPT(cache_ttl, STRING), END
};
static const struct field request_fields[] = {
    OPT(relay_path, BOOLEAN), OPT(relay, BOOLEAN), OPT(rule, STRING), OPT(client_values, STRING_MAP),
    OPT(upstream, STRING), SUB(response_meta, OPTIONAL, response_fields),
    SUB(request_meta, OPTIONAL, request_meta_fields), SUB(usage, OPTIONAL, observed_fields),
    SUB(money, OPTIONAL, money_fields), OPT(speed_tier_basis, STRING), OPT(provider, STRING),
    OPT(provider_id, STRING), OPT(app, STRING), OPT(id, STRING), OPT(seq, INTEGER),
    OPT(started, INTEGER), OPT(ended, INTEGER), OPT(caller_id, STRING), OPT(caller_name, STRING),
    OPT(tag, STRING), OPT(route, STRING), OPT(revision, INTEGER), OPT(method, STRING), OPT(path, STRING),
    OPT(local_prefix, STRING), OPT(peer, STRING), OPT(status, INTEGER), OPT(outcome, STRING),
    OPT(sent, INTEGER), OPT(received, INTEGER), OPT(header_ms, INTEGER), OPT(first_byte_ms, INTEGER),
    OPT(total_ms, INTEGER), OPT(upstream_id, STRING), OPT(websocket_connection_id, STRING), END
};
#undef REQ
#undef PTR
#undef OMIT
#undef OPT
#undef SUB
#undef ARR
#undef END

/* Zero values for non-pointer scalar fields in the pinned structs. */
static json_t *zero_value(const struct field *field) {
    if (field->type == STRING)
        return json_string("");
    if (field->type == BOOLEAN)
        return json_false();
    return json_integer(0);
}

static int type_matches(json_t *value, enum value_type type) {
    switch (type) {
    case STRING: return json_is_string(value);
    case INTEGER: return json_is_integer(value);
    case BOOLEAN: return json_is_boolean(value);
    case NUMBER: return json_is_number(value);
    case OBJECT: return json_is_object(value);
    case LIST: return json_is_array(value);
    case STRING_MAP: return json_is_object(value);
    }
    return 0;
}

static int zero(json_t *value, enum value_type type) {
    return (type == STRING && json_string_length(value) == 0) ||
           (type == INTEGER && json_integer_value(value) == 0) ||
           (type == BOOLEAN && json_is_false(value));
}

static int typed_object(json_t *input, const struct field *fields, json_t **out);

static int typed_value(json_t *value, const struct field *field, json_t **out) {
    *out = NULL;
    if (!value || json_is_null(value)) {
        if (field->presence == REQUIRED_POINTER) {
            *out = json_null();
            return SQLITE_OK;
        }
        if (field->presence != REQUIRED)
            return SQLITE_OK;
        if (field->type != OBJECT) {
            *out = zero_value(field);
            return *out ? SQLITE_OK : SQLITE_NOMEM;
        }
    } else if (!type_matches(value, field->type)) {
        return SQLITE_MISMATCH;
    }
    if (field->type == OBJECT)
        return typed_object(value, field->children, out);
    if (field->type == LIST) {
        /* Only diagnostic choices use arrays here. Validate elements; their
         * enclosing diagnostic object is never emitted into money history. */
        size_t i;
        json_t *item;
        json_array_foreach(value, i, item) {
            json_t *checked = NULL;
            int rc = typed_object(item, field->children, &checked);
            json_decref(checked);
            if (rc)
                return rc;
        }
    } else if (field->type == STRING_MAP) {
        const char *key;
        json_t *item;
        json_object_foreach(value, key, item) {
            if (!json_is_string(item) && !json_is_null(item))
                return SQLITE_MISMATCH;
        }
    } else if (field->presence != OMIT_ZERO || !zero(value, field->type)) {
        *out = json_incref(value);
    }
    return SQLITE_OK;
}

static int typed_object(json_t *input, const struct field *fields, json_t **out) {
    *out = NULL;
    if (input && !json_is_null(input) && !json_is_object(input))
        return SQLITE_MISMATCH;
    json_t *obj = json_object();
    if (!obj)
        return SQLITE_NOMEM;
    for (const struct field *f = fields; f->name; f++) {
        const char *key;
        json_t *value, *checked = NULL;
        int rc = SQLITE_OK, matched = 0;
        /* Like the Go decoder, match tagged names without regard to case.
         * Validate each present spelling even if a subsequent one overrides it. */
        json_object_foreach(input, key, value) {
            if (!migration_equal_fold(key, f->name))
                continue;
            matched = 1;
            json_t *next = NULL;
            rc = typed_value(value, f, &next);
            if (rc)
                break;
            json_decref(checked);
            checked = next;
        }
        if (!rc && !matched)
            rc = typed_value(NULL, f, &checked);
        if (!rc && checked && json_object_set(obj, f->name, checked))
            rc = SQLITE_NOMEM;
        json_decref(checked);
        if (rc) {
            json_decref(obj);
            return rc;
        }
    }
    *out = obj;
    return SQLITE_OK;
}

/* time.Time.MarshalJSON uses RFC3339Nano; UnixMilli yields at most three
 * fractional digits and a zero fraction is omitted. */
static int historical_time(sqlite3_int64 ms, char out[25]) {
    if (ms < -62167219200000LL || ms > 253402300799999LL)
        return SQLITE_MISMATCH;
    int fraction = (int)(ms % 1000);
    time_t sec = (time_t)(ms / 1000);
    if (fraction < 0) {
        sec--;
        fraction += 1000;
    }
    struct tm utc;
    if (!gmtime_r(&sec, &utc) ||
        snprintf(out, 25, "%04d-%02d-%02dT%02d:%02d:%02d", utc.tm_year + 1900, utc.tm_mon + 1,
                 utc.tm_mday, utc.tm_hour, utc.tm_min, utc.tm_sec) != 19)
        return SQLITE_MISMATCH;
    int pos = 19;
    if (fraction) {
        out[pos++] = '.';
        out[pos++] = (char)('0' + fraction / 100);
        out[pos++] = (char)('0' + fraction / 10 % 10);
        out[pos++] = (char)('0' + fraction % 10);
        while (out[pos - 1] == '0')
            --pos;
    }
    out[pos++] = 'Z';
    out[pos] = '\0';
    return SQLITE_OK;
}

static json_t *column_string(sqlite3_stmt *stmt, int col) {
    const unsigned char *str = sqlite3_column_text(stmt, col);
    if (!str)
        return NULL;
    return json_stringn((const char *)str, (size_t)sqlite3_column_bytes(stmt, col));
}

static const char *value_text(json_t *obj, const char *key) {
    const char *str = json_string_value(json_object_get(obj, key));
    return str ? str : "";
}

static int text_is(json_t *obj, const char *key, const char *want) {
    json_t *value = json_object_get(obj, key);
    return json_string_length(value) == strlen(want) && !strcmp(value_text(obj, key), want);
}

static int free_usage_post(json_t *rec) {
    static const char *const suffixes[] = {
        "/messages/count_tokens", ":countTokens", "/responses/input_tokens", "/moderations"
    };
    const char *path = value_text(rec, "path");
    size_t n = json_string_length(json_object_get(rec, "path"));
    if (n && path[n - 1] == '/')
        n--;
    for (size_t i = 0; i < sizeof suffixes / sizeof *suffixes; i++) {
        size_t len = strlen(suffixes[i]);
        if (len <= n && !memcmp(path + n - len, suffixes[i], len))
            return 1;
    }
    return 0;
}

static int set_optional(json_t *to, json_t *from, const char *name, enum value_type type) {
    json_t *value = json_object_get(from, name);
    return value && !zero(value, type) ? json_object_set(to, name, value) : 0;
}

static int money_snapshot(sqlite3_stmt *stmt, char **out) {
    *out = NULL;
    char date[25];
    if (sqlite3_column_type(stmt, 1) != SQLITE_INTEGER)
        return SQLITE_MISMATCH;
    int rc = historical_time(sqlite3_column_int64(stmt, 1), date);
    if (rc)
        return rc;
    const unsigned char *data = sqlite3_column_text(stmt, 4);
    if (!data)
        return sqlite3_column_type(stmt, 4) == SQLITE_NULL ? SQLITE_MISMATCH : SQLITE_NOMEM;
    json_error_t error;
    json_t *raw = json_loadb((const char *)data, (size_t)sqlite3_column_bytes(stmt, 4),
                            JSON_DECODE_ANY | JSON_ALLOW_NUL, &error);
    json_t *rec = NULL;
    if (!raw)
        rc = json_error_code(&error) == json_error_out_of_memory ? SQLITE_NOMEM : SQLITE_MISMATCH;
    else
        rc = typed_object(raw, request_fields, &rec);
    json_decref(raw);
    if (rc && rc != SQLITE_MISMATCH)
        return rc;

    json_t *caller = column_string(stmt, 2);
    json_t *route = column_string(stmt, 3);
    json_t *provider = json_object_get(rec, "provider");
    json_t *name = json_object_get(rec, "caller_name");
    json_t *app = json_object_get(rec, "app");
    json_t *money = json_incref(json_object_get(rec, "money"));
    if (!money) {
        money = json_pack("{s:s,s:s,s:s}", "billing", "unspecified", "kind",
                          rc ? "unmeasured" : "unspecified", "reason",
                          rc ? "In flight or outcome unknown; usage and any provider charge are not yet known."
                             : "Recorded before billing was configured.");
    }
    json_t *empty = name && app ? NULL : json_string("");
    json_t *row = NULL;
    if (caller && route && money && ((name && app) || empty))
        row = json_pack("{s:s,s:O,s:O,s:O,s:O}", "Started", date, "DeviceID", caller,
                        "Device", name ? name : empty, "App", app ? app : empty,
                        "Provider", json_string_length(provider) ? provider : route);
    json_decref(empty);
    rc = SQLITE_NOMEM;
    if (row && !set_optional(row, rec, "tag", STRING) && !json_object_set(row, "Paused", json_false())) {
        int ok = 1;
        if (text_is(money, "billing", "pay_as_you_go")) {
            json_int_t status = json_integer_value(json_object_get(rec, "status"));
            int unmetered = text_is(money, "kind", "unmeasured") && text_is(rec, "outcome", "complete") &&
                (json_string_length(json_object_get(rec, "websocket_connection_id")) ||
                 (text_is(rec, "method", "POST") && status >= 200 && status < 300 && !free_usage_post(rec)));
            ok = !set_optional(row, rec, "revision", INTEGER) && !set_optional(row, rec, "provider_id", STRING) &&
                 (!unmetered || !json_object_set(row, "unmetered", json_true()));
        }
        json_t *usage = json_object_get(rec, "usage");
        if (ok && !json_object_set(row, "Money", money) && (!usage || !json_object_set(row, "usage", usage))) {
            *out = json_dumps(row, JSON_COMPACT);
            if (*out)
                rc = SQLITE_OK;
        }
    }
    json_decref(row);
    json_decref(money);
    json_decref(route);
    json_decref(caller);
    json_decref(rec);
    return rc;
}

static int add_money_history(sqlite3 *db) {
    int rc = migration_exec(db, schema_v3);
    sqlite3_stmt *read = NULL, *write = NULL;
    if (!rc)
        rc = sqlite3_prepare_v2(db, "SELECT id,started,caller,route,data FROM requests WHERE seq>0 ORDER BY seq",
                                -1, &read, NULL);
    if (!rc)
        rc = sqlite3_prepare_v2(db, "INSERT INTO money_history(request_id,started,caller,route,data) VALUES(?,?,?,?,?)",
                                -1, &write, NULL);
    /* Streaming is bounded by a single snapshot. The statements touch
     * different tables and the dispatcher has excluded incoming triggers. */
    while (!rc && (rc = sqlite3_step(read)) == SQLITE_ROW) {
        char *snapshot = NULL;
        rc = money_snapshot(read, &snapshot);
        for (int i = 0; !rc && i < 4; i++)
            rc = sqlite3_bind_value(write, i + 1, sqlite3_column_value(read, i));
        if (!rc)
            rc = sqlite3_bind_text(write, 5, snapshot, -1, SQLITE_TRANSIENT);
        if (!rc) {
            rc = sqlite3_step(write);
            if (rc == SQLITE_DONE)
                rc = sqlite3_reset(write);
        }
        free(snapshot);
    }
    if (rc == SQLITE_DONE)
        rc = SQLITE_OK;
    int end_read = sqlite3_finalize(read);
    int end_write = sqlite3_finalize(write);
    return rc ? rc : end_read ? end_read : end_write;
}

static int add_admin_keys(sqlite3 *db) {
    int found;
    int rc = migration_has_column(db, "callers", "created_by", &found);
    if (!rc && !found)
        rc = migration_exec(db, "ALTER TABLE callers ADD COLUMN created_by TEXT NOT NULL DEFAULT ''");
    if (!rc)
        rc = migration_has_column(db, "callers", "external_id", &found);
    if (!rc && !found)
        rc = migration_exec(db, "ALTER TABLE callers ADD COLUMN external_id TEXT NOT NULL DEFAULT ''");
    return rc ? rc : migration_exec(db, schema_v6);
}

int proxy_migrate_accounts(sqlite3 *db, int step) {
    switch (step) {
    case 2:
        /* Origin alone cannot establish the old delegated scope. Do not
         * guess authority or replace these grants; keep callers and history. */
        return migration_exec(db, "ALTER TABLE grants RENAME COLUMN origin TO authority;DELETE FROM grants;");
    case 3: return add_money_history(db);
    case 4: return migration_exec(db, schema_v4);
    case 5: return migration_exec(db, schema_v5);
    case 6: return add_admin_keys(db);
    case 7: return migration_exec(db, schema_v7);
    case 8:
        /* Per-client vault records never become shared account credentials. */
        return migration_exec(db,
            "UPDATE accounts SET state='needs_login', generation=generation+1, expires=0,"
            " data=json_set(json_remove(data,'$.claude_shared_cipher','$.refresh'),"
            " '$.credentials',json_object('mode','shared_vault'), '$.claude_shared_id','ns_'||lower(hex(randomblob(32))),"
            " '$.identity_version',coalesce(json_extract(data,'$.identity_version'),0)+1)"
            " WHERE kind IN ('claude-code','agy-bin') AND"
            " (coalesce(json_extract(data,'$.credentials.mode'),'')!='shared_vault'"
            " OR coalesce(json_extract(data,'$.claude_shared_id'),'')='');"
            "DROP TABLE claude_vault;");
    default: return SQLITE_MISUSE;
    }
}
