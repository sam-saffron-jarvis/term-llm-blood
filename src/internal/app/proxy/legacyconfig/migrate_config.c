#include "internal/app/proxy/legacyconfig/migrate_config.h"
#include "internal/session/migrate/session_migrate.h"
#include "internal/app/proxy/legacyconfig/migration_presets.h"
#include "internal/app/proxy/legacyconfig/migrate.h"
#include "internal/app/proxy/legacyconfig/migration_providers.h"
#include "internal/app/proxy/legacyconfig/migration_validate.h"

#include <jansson.h>
#include <stdlib.h>
#include <string.h>

static int finish(sqlite3_stmt *stmt, int rc) {
    int end = sqlite3_finalize(stmt);
    return rc ? rc : end;
}

/* Read only the persisted JSON. No legacy file configuration or external
 * state participates in an offline migration. Reject ambiguous JSON keys. */
static int read_json(sqlite3 *db, const char *sql, json_t **out) {
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &q, NULL);
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_ROW && sqlite3_column_type(q, 0) == SQLITE_TEXT) {
            const char *text = (const char *)sqlite3_column_text(q, 0);
            if (text) {
                json_error_t error;
                *out = json_loadb(text, (size_t)sqlite3_column_bytes(q, 0),
                                  JSON_REJECT_DUPLICATES | JSON_DECODE_ANY, &error);
                rc = *out ? SQLITE_OK : json_error_code(&error) == json_error_out_of_memory
                                            ? SQLITE_NOMEM : SQLITE_CORRUPT;
            } else {
                rc = SQLITE_NOMEM;
            }
        } else if (rc == SQLITE_DONE || rc == SQLITE_ROW) {
            rc = SQLITE_CORRUPT;
        }
    }
    return finish(q, rc);
}

static int write_json(sqlite3 *db, const char *sql, const json_t *data) {
    char *encoded = json_dumps(data, JSON_COMPACT | JSON_SORT_KEYS | JSON_ENCODE_ANY);
    if (!encoded)
        return SQLITE_NOMEM;
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &q, NULL);
    if (!rc)
        rc = sqlite3_bind_text(q, 1, encoded, -1, SQLITE_STATIC);
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_DONE)
            rc = SQLITE_OK;
    }
    rc = finish(q, rc);
    free(encoded);
    return rc;
}

static int account_kinds(sqlite3 *db, json_t *kinds) {
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, "SELECT name,kind FROM main.accounts", -1, &q, NULL);
    if (rc)
        return finish(q, rc);
    while ((rc = sqlite3_step(q)) == SQLITE_ROW) {
        if (sqlite3_column_type(q, 0) != SQLITE_TEXT || sqlite3_column_type(q, 1) != SQLITE_TEXT) {
            rc = SQLITE_CORRUPT;
            break;
        }
        const char *name = (const char *)sqlite3_column_text(q, 0);
        int name_len = sqlite3_column_bytes(q, 0);
        const char *kind = (const char *)sqlite3_column_text(q, 1);
        int kind_len = sqlite3_column_bytes(q, 1);
        if (!name || !kind) {
            rc = SQLITE_NOMEM;
            break;
        }
        if (memchr(name, 0, (size_t)name_len) || memchr(kind, 0, (size_t)kind_len) ||
            json_object_get(kinds, name)) {
            rc = SQLITE_CORRUPT;
            break;
        }
        json_t *value = json_stringn(kind, (size_t)kind_len);
        if (!value || json_object_set_new(kinds, name, value)) {
            rc = SQLITE_ERROR;
            break;
        }
    }
    return finish(q, rc == SQLITE_DONE ? SQLITE_OK : rc);
}

static int missing(const json_t *value) {
    return !value || json_is_null(value);
}

typedef int (*check_json)(const json_t *);
typedef struct {
    const char *name;
    check_json check;
} Field;

static int string_value(const json_t *v) { return json_is_string(v); }
static int integer_value(const json_t *v) { return json_is_integer(v); }
static int boolean_value(const json_t *v) { return json_is_boolean(v); }

/* Go's decoder folds struct-field names. Reject a noncanonical spelling of a
 * recognized key rather than silently end up with two interpretations of an
 * allow rule or route binding. Unrecognized fields remain opaque. */
static int fields(const json_t *value, const Field *shape) {
    if (missing(value))
        return 1;
    if (!json_is_object(value))
        return 0;
    const char *key;
    json_t *item;
    json_object_foreach((json_t *)value, key, item) {
        for (const Field *f = shape; f->name; ++f) {
            if (!migration_equal_fold(key, f->name))
                continue;
            if (strcmp(key, f->name) != 0 ||
                (f->check && !missing(item) && !f->check(item)))
                return 0;
            break;
        }
    }
    return 1;
}

static int array_of(const json_t *value, check_json check) {
    if (!json_is_array(value))
        return 0;
    size_t i;
    json_t *item;
    json_array_foreach((json_t *)value, i, item) {
        if (!missing(item) && !check(item))
            return 0;
    }
    return 1;
}

static int map_of(const json_t *value, check_json check) {
    if (!json_is_object(value))
        return 0;
    const char *key;
    json_t *item;
    json_object_foreach((json_t *)value, key, item) {
        (void)key;
        if (!missing(item) && !check(item))
            return 0;
    }
    return 1;
}

#define STR(name) {name, string_value}
#define INT(name) {name, integer_value}
#define BOOL(name) {name, boolean_value}
#define CHECK(name, fn) {name, fn}
#define SKIP(name) {name, NULL}
#define END {NULL, NULL}

static int strings(const json_t *a) { return array_of(a, string_value); }

static int auth(const json_t *o) {
    static const Field shape[] = {STR("header"), STR("prefix"), END};
    return fields(o, shape);
}

static int header(const json_t *o) {
    static const Field shape[] = {STR("exchange"), STR("secret"), STR("prefix"), STR("value"), END};
    return fields(o, shape);
}

static int headers(const json_t *o) { return map_of(o, header); }

static int rule(const json_t *o) {
    static const Field shape[] = {
        STR("path_prefix"), STR("upstream"), CHECK("caller_auth", auth),
        CHECK("set_headers", headers), CHECK("allow", strings), END};
    return fields(o, shape);
}

static int rules(const json_t *a) { return array_of(a, rule); }

static int route(const json_t *o) {
    static const Field shape[] = {
        STR("billing"), STR("account"), STR("redirects"), STR("usage"), STR("name"),
        STR("provider"), SKIP("profile"), STR("local_prefix"), STR("upstream"), STR("model"),
        STR("request_id_header"), BOOL("websocket"), BOOL("enabled"), BOOL("allow_insecure_http"),
        INT("rate_limit_per_minute"), CHECK("client_values", strings), CHECK("allow", strings),
        CHECK("rules", rules), CHECK("caller_auth", auth), CHECK("set_headers", headers), END};
    /* The old profile payload, if any, is replaced/removed by v9. */
    return fields(o, shape);
}

static int routes(const json_t *a) { return array_of(a, route); }

static int account(const json_t *o) {
    static const Field shape[] = {STR("kind"), STR("file"), END};
    return fields(o, shape);
}

static int accounts(const json_t *o) { return map_of(o, account); }

static int secret_ref(const json_t *o) {
    static const Field shape[] = {STR("file"), STR("stored"), STR("format"), SKIP("origin"), END};
    return fields(o, shape);
}

static int secret_refs(const json_t *o) { return map_of(o, secret_ref); }

static int sign_field(const json_t *o) {
    static const Field shape[] = {STR("field"), END};
    return fields(o, shape);
}

static int signing(const json_t *o) {
    static const Field shape[] = {
        STR("algorithm"), STR("key_field"), CHECK("kid", sign_field), END};
    return fields(o, shape);
}

static int claims(const json_t *o) {
    static const Field shape[] = {STR("iss"), STR("iss_field"), STR("aud"), STR("sub"), STR("scope"), END};
    return fields(o, shape);
}

static int exchange(const json_t *o) {
    static const Field shape[] = {
        STR("type"), STR("secret"), STR("token_url"), STR("allowed_origin"), STR("scope"),
        INT("assertion_lifetime_seconds"), CHECK("signing", signing), CHECK("claims", claims), END};
    return fields(o, shape);
}

static int exchanges(const json_t *o) { return map_of(o, exchange); }

static int budget(const json_t *o) {
    static const Field shape[] = {STR("currency"), INT("limit_micros"), END};
    return fields(o, shape);
}

static int rate(const json_t *o) {
    static const Field shape[] = {
        STR("provider"), STR("model"), STR("tier"), STR("currency"), STR("source"), STR("asof"),
        INT("input_micros_per_million"), INT("output_micros_per_million"),
        INT("cache_read_micros_per_million"), INT("cache_write_micros_per_million"),
        INT("cache_write_1h_micros_per_million"), END};
    return fields(o, shape);
}

static int rates(const json_t *a) { return array_of(a, rate); }

static int money(const json_t *o) {
    static const Field shape[] = {STR("timezone"), CHECK("budget", budget), CHECK("rates", rates), END};
    return fields(o, shape);
}

static int config_types(const json_t *o) {
    static const Field shape[] = {
        CHECK("exchanges", exchanges), CHECK("accounts", accounts), CHECK("money", money),
        CHECK("routes", routes), CHECK("secrets", secret_refs), CHECK("strip_request_headers", strings),
        SKIP("providers"), SKIP("defaults"), END};
    return json_is_object(o) && fields(o, shape);
}

/* Only rewrite a live operator rate key. Prices, other settings and historical
 * request/spend data are not consulted or used as a basis for new grants. */
static int rename_rates(json_t *settings, int *changed) {
    static const Field settings_shape[] = {SKIP("rates"), END};
    static const Field rate_shape[] = {STR("provider"), END};
    *changed = 0;
    if (!fields(settings, settings_shape))
        return SQLITE_CORRUPT;
    json_t *list = json_object_get(settings, "rates");
    if (missing(list))
        return SQLITE_OK;
    if (!json_is_array(list))
        return SQLITE_CORRUPT;
    int old = 0, occupied = 0;
    size_t i;
    json_t *item;
    json_array_foreach(list, i, item) {
        if (!fields(item, rate_shape))
            return SQLITE_CORRUPT;
        const char *provider = json_string_value(json_object_get(item, "provider"));
        if (provider) {
            old |= strcmp(provider, "claude-code") == 0;
            occupied |= strcmp(provider, "claude-bin") == 0;
        }
    }
    if (!old)
        return SQLITE_OK;
    if (occupied)
        return SQLITE_CONSTRAINT;
    json_array_foreach(list, i, item) {
        const char *provider = json_string_value(json_object_get(item, "provider"));
        if (provider && !strcmp(provider, "claude-code") &&
            json_object_set_new(item, "provider", json_string("claude-bin")))
            return SQLITE_NOMEM;
    }
    *changed = 1;
    return SQLITE_OK;
}

/* Both stored money documents use RawMessage for rate fields. Only change
 * the provider string, never extract opaque numeric values as SQL scalars. */
static int rewrite_rates(sqlite3 *db, int embedded) {
    const char *update = embedded
        ? "UPDATE main.configuration SET data=json_set(data,?1,json("
        : "UPDATE main.money_settings SET data=json_set(data,?1,json(";
    const char *rates =
        " (SELECT json_group_array(json(v)) FROM (SELECT CASE"
        "   WHEN json_extract(r.value,'$.provider')='claude-code'"
        "   THEN json_set(r.value,'$.provider','claude-bin') ELSE coalesce(r.value,'null') END AS v"
        "   FROM json_each(data,?1) r ORDER BY r.key)))) WHERE id=1";
    char *sql = sqlite3_mprintf("%s%s", update, rates);
    if (!sql)
        return SQLITE_NOMEM;
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, sql, -1, &q, NULL);
    sqlite3_free(sql);
    if (!rc)
        rc = sqlite3_bind_text(q, 1, embedded ? "$.money.rates" : "$.rates", -1, SQLITE_STATIC);
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_DONE)
            rc = SQLITE_OK;
    }
    return finish(q, rc);
}

/* The separately persisted money settings are raw JSON objects in Go.
 * Use SQLite's JSON-preserving rewrite so opaque number tokens are not
 * constrained to a C integer or rounded by a binary float. */
static int rename_live_rates(sqlite3 *db) {
    static const char classify[] =
        "SELECT CASE"
        " WHEN typeof(data)<>'text' OR NOT json_valid(data) THEN -1"
        " WHEN json_type(data) NOT IN ('null','object') THEN -1"
        " WHEN (SELECT count(*) FROM json_each(data) WHERE key='rates')>1 THEN -1"
        " WHEN coalesce(json_type(data,'$.rates'),'null') NOT IN ('null','array') THEN -1"
        " WHEN EXISTS(SELECT 1 FROM json_each(data,'$.rates') r WHERE CASE r.type"
        "   WHEN 'null' THEN 0 WHEN 'object' THEN"
        "      (SELECT count(*) FROM json_each(r.value) WHERE key='provider')>1"
        "      OR coalesce(json_type(r.value,'$.provider'),'null') NOT IN ('text','null')"
        "   ELSE 1 END) THEN -1"
        " ELSE coalesce((SELECT max(json_extract(value,'$.provider')='claude-code')"
        "       FROM json_each(data,'$.rates')),0)"
        "   + 2*coalesce((SELECT max(json_extract(value,'$.provider')='claude-bin')"
        "       FROM json_each(data,'$.rates')),0) END"
        " FROM main.money_settings WHERE id=1";
    sqlite3_stmt *q = NULL;
    int rc = sqlite3_prepare_v2(db, classify, -1, &q, NULL);
    int mode = -1;
    if (!rc) {
        rc = sqlite3_step(q);
        if (rc == SQLITE_ROW) {
            mode = sqlite3_column_int(q, 0);
            rc = SQLITE_OK;
        } else if (rc == SQLITE_DONE) {
            rc = SQLITE_CORRUPT;
        }
    }
    rc = finish(q, rc);
    if (rc)
        return rc;
    if (mode < 0)
        return SQLITE_CORRUPT;
    if (mode == 3)
        return SQLITE_CONSTRAINT;
    if (mode != 1)
        return SQLITE_OK;
    return rewrite_rates(db, 0);
}

static int rename_live_routes(sqlite3 *db) {
    int rc = migration_exec(db, "UPDATE main.grants SET route='claude-bin' WHERE route='claude-code';"
                         "UPDATE main.claude_shared_enrollment SET route='claude-bin' WHERE route='claude-code'");
    return rc ? rc : rename_live_rates(db);
}

/* Jansson validates the plan, but its doubles cannot represent arbitrary
 * decimal tokens. Like legacyconfig.Migrate, replace the typed providers and
 * four identity fields only. The rest of each route, secret reference, and
 * the enclosing document come from the original JSON, not a re-encoding.
 * The null profile in a merge patch removes an obsolete unmatched profile. */
static int write_plan(sqlite3 *db, json_t *doc, int rates_changed) {
    static const char sql[] =
        "UPDATE main.configuration SET data=json_set(json_remove(data,'$.defaults'),"
        " '$.providers',json(?1 -> '$.providers'),"
        " '$.routes',json(CASE WHEN json_type(data,'$.routes')='null' THEN 'null' ELSE"
        "  (SELECT json_group_array(json(v)) FROM ("
        "   SELECT json_patch(r.value,p.value) AS v FROM json_each(data,'$.routes') r"
        "   JOIN json_each(?1,'$.routes') p ON r.key=p.key ORDER BY r.key)) END),"
        " '$.secrets',json(CASE WHEN json_type(data,'$.secrets')='object' THEN"
        "  (SELECT json_group_object(s.key,json_remove(s.value,'$.origin'))"
        "   FROM json_each(data,'$.secrets') s) ELSE 'null' END)) WHERE id=1";
    json_t *changes = json_pack("{s:O,s:[]}", "providers", json_object_get(doc, "providers"), "routes");
    if (!changes)
        return SQLITE_NOMEM;
    size_t i;
    json_t *route;
    int rc = SQLITE_OK;
    json_array_foreach(json_object_get(doc, "routes"), i, route) {
        json_t *profile = json_object_get(route, "profile");
        json_t *patch = json_pack("{s:O,s:O,s:O,s:O}", "name", json_object_get(route, "name"),
                                  "provider", json_object_get(route, "provider"),
                                  "local_prefix", json_object_get(route, "local_prefix"),
                                  "profile", profile ? profile : json_null());
        if (!patch || json_array_append_new(json_object_get(changes, "routes"), patch)) {
            rc = SQLITE_NOMEM;
            break;
        }
    }
    if (!rc)
        rc = write_json(db, sql, changes);
    json_decref(changes);
    if (!rc && rates_changed)
        rc = rewrite_rates(db, 1);
    /* Refuse a missing/misapplied edit, including lost routes or aliases. */
    json_t *stored = NULL;
    if (!rc)
        rc = read_json(db, "SELECT data FROM main.configuration WHERE id=1", &stored);
    if (!rc && !json_equal(doc, stored))
        rc = SQLITE_MISMATCH;
    json_decref(stored);
    return rc;
}

int proxy_migrate_config_v9(sqlite3 *db) {
    if (sqlite3_get_autocommit(db))
        return SQLITE_MISUSE;
    json_t *doc = NULL;
    int rc = read_json(db, "SELECT data FROM main.configuration WHERE id=1", &doc);
    if (!rc && !config_types(doc))
        rc = SQLITE_CORRUPT;
    json_t *kinds = NULL;
    if (!rc) {
        kinds = json_object();
        rc = kinds ? account_kinds(db, kinds) : SQLITE_NOMEM;
    }
    int renamed = 0;
    const char *error = NULL;
    if (!rc)
        rc = proxy_migrate_providers(doc, kinds, &renamed, &error);
    int changed = 0;
    if (!rc && renamed)
        rc = rename_rates(json_object_get(doc, "money"), &changed);
    if (!rc)
        rc = proxy_migration_validate_config(doc);
    if (!rc)
        rc = migration_exec(db, "CREATE TABLE main.secrets_v9 (name TEXT PRIMARY KEY, value TEXT NOT NULL);"
                         "INSERT INTO main.secrets_v9 (name,value) SELECT name,value FROM main.secrets;"
                         "DROP TABLE main.secrets;"
                         "ALTER TABLE main.secrets_v9 RENAME TO secrets");
    /* Preserve revision and migrate only the original account kind. */
    if (!rc)
        rc = write_plan(db, doc, changed);
    if (!rc)
        rc = migration_exec(db, "UPDATE main.accounts SET kind='claude-bin' WHERE kind='claude-code'");
    if (!rc && renamed)
        rc = rename_live_routes(db);
    json_decref(kinds);
    json_decref(doc);
    return rc;
}

int proxy_migrate_config_v11(sqlite3 *db) {
    if (sqlite3_get_autocommit(db))
        return SQLITE_MISUSE;
    json_t *doc = NULL, *patch = NULL;
    int rc = read_json(db, "SELECT data FROM main.configuration WHERE id=1", &doc);
    if (!rc)
        rc = proxy_migration_labels_patch_v11(doc, &patch);
    /* As at v9, apply only the typed patch to original JSON. SQLite keeps
     * untouched numbers as JSON tokens (including nested provider fields).
     * With no changed labels do not rewrite the stored bytes at all. */
    if (!rc && patch)
        rc = write_json(db, "UPDATE main.configuration SET data=json_patch(data,?1) WHERE id=1", patch);
    json_decref(patch);
    json_decref(doc);
    return rc;
}
