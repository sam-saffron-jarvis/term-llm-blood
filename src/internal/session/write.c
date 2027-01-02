#include "internal/session/db.h"

#include <stdlib.h>
#include <string.h>

#define SESSION_TIMESTAMP "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
#define SESSION_ID "strftime('%Y%m%d-%H%M%S','now') || '-' || lower(hex(randomblob(8)))"
#define SESSION_MAX_TRANSCRIPT (16 * 1024)
#define SESSION_MAX_METADATA 256
#define SESSION_MAX_TOOLS 64
#define SESSION_MAX_TOOL_NAME 64

static const char *save_string(json_t *value, size_t cap) {
    if (!json_is_string(value)) return NULL;
    size_t len = json_string_length(value);
    const char *text = json_string_value(value);
    if (len > cap || memchr(text, '\0', len)) return NULL;
    return text;
}

static bool single_line(const char *text) {
    for (const unsigned char *p = (const unsigned char *)text; *p; ++p) {
        if (*p < 0x20 || *p == 0x7f) return false;
    }
    return true;
}

static bool save_id_valid(const char *id) {
    if (!*id) return true;
    if (strlen(id) != 32) return false;
    for (size_t i = 0; i < 32; ++i) {
        char c = id[i];
        if (i == 8 || i == 15) {
            if (c != '-') return false;
        } else if (!(c >= '0' && c <= '9') && !(i >= 16 && c >= 'a' && c <= 'f')) {
            return false;
        }
    }
    return true;
}

static bool save_tools_valid(json_t *tools) {
    if (!json_is_array(tools) || json_array_size(tools) > SESSION_MAX_TOOLS) return false;
    size_t index;
    json_t *value;
    json_array_foreach(tools, index, value) {
        const char *name = save_string(value, SESSION_MAX_TOOL_NAME);
        if (!name || !*name) return false;
        for (const char *p = name; *p; ++p) {
            char c = *p;
            if (!(c >= 'A' && c <= 'Z') && !(c >= 'a' && c <= 'z') &&
                !(c >= '0' && c <= '9') && c != '_') return false;
        }
    }
    return true;
}

// Both branches reserve or select a number inside the broker's transaction.
// UPDATE uses the full ID and never falls back to INSERT, even on a miss.
static json_t *save_session_row(sqlite3 *db, const char *id, const char *mode,
                                const char *provider, const char *model, bool update_provider,
                                sqlite3_int64 *number, const char **err) {
    static const char create_sql[] =
        "INSERT INTO blood_sessions(number,id,mode,provider,model,created_at,updated_at) "
        "SELECT n+1," SESSION_ID ",?1,?3,?2," SESSION_TIMESTAMP "," SESSION_TIMESTAMP " "
        "FROM (SELECT COALESCE(MAX(number),0) AS n FROM blood_sessions) "
        "WHERE n BETWEEN 0 AND 9223372036854775806 RETURNING number,id";
    static const char append_sql[] =
        "UPDATE blood_sessions SET model=?2,provider=coalesce(?3,provider),updated_at=" SESSION_TIMESTAMP " "
        "WHERE id=?1 AND number>0 RETURNING number,id";
    bool create = !*id;
    const char *create_stmt = create_sql;
    if(sqlite3_table_column_metadata(db,"temp","blood_sessions","number",NULL,NULL,NULL,NULL,NULL)==SQLITE_OK)
        create_stmt="INSERT INTO blood_sessions(number,id,mode,provider,model,created_at,updated_at) "
            "SELECT n+1," SESSION_ID ",?1,?3,?2," SESSION_TIMESTAMP "," SESSION_TIMESTAMP " FROM (SELECT coalesce(max(number),0) AS n FROM main.sessions) WHERE n BETWEEN 0 AND 9223372036854775806 RETURNING number,id";
    sqlite3_stmt *stmt = NULL;
    json_t *reply = NULL;
    if (sqlite3_prepare_v2(db, create ? create_stmt : append_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, create ? mode : id, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 2, model, -1, SQLITE_STATIC) != SQLITE_OK ||
        (create || update_provider ? sqlite3_bind_text(stmt, 3, provider, -1, SQLITE_STATIC)
                                  : sqlite3_bind_null(stmt, 3)) != SQLITE_OK) goto done;
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) {
        if (!create && rc == SQLITE_DONE) *err = SESSION_ERR_NOT_FOUND;
        goto done;
    }
    *number = sqlite3_column_int64(stmt, 0);
    const unsigned char *saved_id = sqlite3_column_text(stmt, 1);
    if (*number <= 0 || !saved_id) goto done;
    reply = json_pack("{s:I,s:s}", "number", (json_int_t)*number, "id", (const char *)saved_id);
    if (sqlite3_step(stmt) != SQLITE_DONE) {
        json_decref(reply);
        reply = NULL;
    }
 done:
    if (sqlite3_finalize(stmt) != SQLITE_OK) {
        json_decref(reply);
        reply = NULL;
    }
    return reply;
}

static bool save_turn_row(sqlite3 *db, sqlite3_int64 number, const char *model,
                          const char *user, const char *answer, const char *tools_json,
                          sqlite3_int64 input_tokens, sqlite3_int64 output_tokens, bool usage_measured) {
    static const char sql[] =
        "INSERT INTO blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) "
        "SELECT ?1,n+1,?2,?3,?4,?5 FROM (SELECT COALESCE(MAX(seq),0) AS n "
        "FROM blood_turns WHERE session_number=?1) WHERE n BETWEEN 0 AND 9223372036854775806";
    static const char projected_sql[] =
        "INSERT INTO temp.blood_turns(session_number,seq,model,user_text,assistant_text,tools_json,"
        "input_tokens,output_tokens,usage_measured) SELECT ?1,n+1,?2,?3,?4,?5,?6,?7,?8 "
        "FROM (SELECT COALESCE(MAX(seq),0) AS n FROM temp.blood_turns WHERE session_number=?1) "
        "WHERE n BETWEEN 0 AND 9223372036854775806";
    bool projected = sqlite3_table_column_metadata(db, "temp", "blood_sessions", "number",
                                                   NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, projected ? projected_sql : sql, -1, &stmt, NULL) == SQLITE_OK &&
              sqlite3_bind_int64(stmt, 1, number) == SQLITE_OK &&
              sqlite3_bind_text(stmt, 2, model, -1, SQLITE_STATIC) == SQLITE_OK &&
              sqlite3_bind_text(stmt, 3, user, -1, SQLITE_STATIC) == SQLITE_OK &&
              sqlite3_bind_text(stmt, 4, answer, -1, SQLITE_STATIC) == SQLITE_OK &&
              sqlite3_bind_text(stmt, 5, tools_json, -1, SQLITE_STATIC) == SQLITE_OK &&
              (!projected || (sqlite3_bind_int64(stmt, 6, input_tokens) == SQLITE_OK &&
                              sqlite3_bind_int64(stmt, 7, output_tokens) == SQLITE_OK &&
                              sqlite3_bind_int(stmt, 8, usage_measured) == SQLITE_OK)) &&
              sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes(db) == 1;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

json_t *session_reserve_write(sqlite3 *db, json_t *in, const char **err) {
    *err = "invalid session save";
    const char *provider = save_string(json_object_get(in, "provider"), SESSION_MAX_METADATA);
    const char *model = save_string(json_object_get(in, "model"), SESSION_MAX_METADATA);
    if (!provider || !*provider || !single_line(provider) || !model || !*model || !single_line(model))
        return NULL;
    *err = "cannot save session";
    if (sqlite3_get_autocommit(db)) return NULL;
    sqlite3_int64 number = 0;
    return save_session_row(db, "", "chat", provider, model, false, &number, err);
}

#define SESSION_MAX_GOAL (48 * 1024)

static bool legacy_goals(sqlite3 *db) {
    return sqlite3_table_column_metadata(db, "main", "blood_session_goals", "goal",
                                         NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
}

json_t *session_goal_read(sqlite3 *db, const char *id, bool go) {
    if (!id || !*id || !save_id_valid(id)) return NULL;
    const char *sql = go ? "SELECT goal FROM main.sessions WHERE id=?1 AND mode='chat'" :
        (legacy_goals(db) ? "SELECT g.goal FROM main.blood_sessions s LEFT JOIN main.blood_session_goals g "
                           "USING(number) WHERE s.id=?1 AND s.mode='chat'" :
                           "SELECT NULL FROM main.blood_sessions WHERE id=?1 AND mode='chat'");
    json_t *result = NULL;
    sqlite3_stmt *stmt = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_ROW) {
        const char *value = (const char *)sqlite3_column_text(stmt, 0);
        size_t len = (size_t)sqlite3_column_bytes(stmt, 0);
        if (len <= SESSION_MAX_GOAL && (!value || !memchr(value, '\0', len)))
            result = json_pack("{s:s}", "goal", value ? value : "");
    }
    if (sqlite3_finalize(stmt) == SQLITE_OK) return result;
    json_decref(result);
    return NULL;
}

void session_goal_present(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    (void)argc;
    sqlite3 *db = sqlite3_context_db_handle(ctx);
    const char *id = (const char *)sqlite3_value_text(args[0]);
    json_t *record = session_goal_read(db, id, sqlite3_user_data(ctx) != NULL);
    const char *value = json_string_value(json_object_get(record, "goal"));
    json_t *goal = value && *value ? json_loads(value, JSON_REJECT_DUPLICATES, NULL) : NULL;
    sqlite3_result_int(ctx, json_string_length(json_object_get(goal, "objective")) > 0);
    json_decref(goal);
    json_decref(record);
}

json_t *session_goal_write(sqlite3 *db, json_t *in, bool go) {
    if (sqlite3_get_autocommit(db) || json_object_size(in) != 3) return NULL;
    const char *id = save_string(json_object_get(in, "id"), 32);
    const char *expected = save_string(json_object_get(in, "expected"), SESSION_MAX_GOAL);
    const char *goal = save_string(json_object_get(in, "goal"), SESSION_MAX_GOAL);
    if (!id || !*id || !save_id_valid(id) || !expected || !goal) return NULL;
    json_t *parsed = *goal ? json_loads(goal, JSON_REJECT_DUPLICATES, NULL) : NULL;
    bool valid = !*goal || json_string_length(json_object_get(parsed, "objective")) > 0;
    json_decref(parsed);
    if (!valid) return NULL;
    /* Do not overwrite another frontend's edit between reading and saving. */
    json_t *current = session_goal_read(db, id, go);
    const char *wire = json_string_value(json_object_get(current, "goal"));
    bool changed = wire && strcmp(wire, expected) == 0;
    json_decref(current);
    if (!changed) return NULL;
    const char *sql = "UPDATE main.sessions SET goal=?2,updated_at=" SESSION_TIMESTAMP " WHERE id=?1";
    if (!go) {
        if (!legacy_goals(db)) {
            if (!*goal) return json_object();
            if (sqlite3_exec(db, SESSION_TABLE_GOALS, NULL, NULL, NULL) != SQLITE_OK) return NULL;
        }
        sql = *goal ? "INSERT INTO main.blood_session_goals(number,goal) "
                      "SELECT number,?2 FROM main.blood_sessions WHERE id=?1 "
                      "ON CONFLICT(number) DO UPDATE SET goal=excluded.goal" :
                      "DELETE FROM main.blood_session_goals WHERE number="
                      "(SELECT number FROM main.blood_sessions WHERE id=?1)";
    }
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        (go || *goal ? sqlite3_bind_text(stmt, 2, *goal ? goal : NULL, -1, SQLITE_STATIC) == SQLITE_OK : true) &&
        sqlite3_step(stmt) == SQLITE_DONE;
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok) return NULL;
    return json_object();
}

// Recheck the exact completed-count boundary under BEGIN IMMEDIATE. In
// particular an ordinary editor or a second prepared append cannot slip an
// intervening turn between the journal check and this transcript write.
static bool append_at(sqlite3 *db, const char *id, const char *provider, const char *model,
                      sqlite3_int64 expected) {
#define APPEND_AT_SQL \
        "SELECT 1 FROM blood_sessions s WHERE s.id=?1 AND s.mode='chat' " \
        "AND s.provider=?2 AND s.model=?3 AND (SELECT count(*)=?4 AND " \
        "count(CASE WHEN typeof(seq)<>'integer' OR seq NOT BETWEEN 1 AND ?4 THEN 1 END)=0 " \
        "FROM blood_turns WHERE session_number=s.number)"
    static const char sql[] = APPEND_AT_SQL;
    static const char projected_sql[] = APPEND_AT_SQL
        " AND EXISTS(SELECT 1 FROM main.sessions g WHERE g.id=s.id AND g.user_turns=?4 "
        "AND g.transcript_rev=2*?4+(SELECT count(*) FROM main.messages m WHERE m.session_id=g.id AND "
        SESSION_REFUSAL_ROW("m") ") AND g.provider=g.provider_key AND g.provider=?2)";
#undef APPEND_AT_SQL
    bool projected = sqlite3_table_column_metadata(db, "temp", "blood_sessions", "number",
                                                   NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, projected ? projected_sql : sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, provider, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 3, model, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_int64(stmt, 4, expected) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_ROW &&
        sqlite3_step(stmt) == SQLITE_DONE;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

json_t *session_write(sqlite3 *db, json_t *in, const char **err) {
    *err = "invalid session save";
    json_t *expected = json_object_get(in, "expected_turns");
    json_t *start = json_object_get(in, "conversation_start");
    if (!json_is_object(in) || json_object_size(in) != (size_t)((expected ? 13 : 12) + (start != NULL) +
            (json_object_get(in, "model_switch") != NULL))) return NULL;
    const char *id = save_string(json_object_get(in, "id"), 32);
    const char *mode = save_string(json_object_get(in, "mode"), 4);
    const char *provider = save_string(json_object_get(in, "provider"), SESSION_MAX_METADATA);
    const char *model = save_string(json_object_get(in, "model"), SESSION_MAX_METADATA);
    const char *user = save_string(json_object_get(in, "user_text"), SESSION_MAX_TRANSCRIPT);
    const char *answer = save_string(json_object_get(in, "assistant_text"), SESSION_MAX_TRANSCRIPT);
    json_t *tools = json_object_get(in, "tools");
    json_t *update_provider = json_object_get(in, "update_provider");
    json_t *input = json_object_get(in, "input_tokens");
    json_t *output = json_object_get(in, "output_tokens");
    json_t *measured = json_object_get(in, "usage_measured");
    if (!json_is_integer(input) || !json_is_integer(output) || !json_is_boolean(measured)) return NULL;
    sqlite3_int64 input_tokens = json_integer_value(input);
    sqlite3_int64 output_tokens = json_integer_value(output);
    bool usage_measured = json_is_true(measured);
    if (input_tokens < 0 || output_tokens < 0 ||
        (!usage_measured && (input_tokens != 0 || output_tokens != 0))) return NULL;
    if (!id || !save_id_valid(id) || !mode || (strcmp(mode, "ask") && strcmp(mode, "chat")) ||
        !provider || !*provider || !single_line(provider) || !model || !single_line(model) ||
        !user || !answer || !*answer || !save_tools_valid(tools) || !json_is_boolean(update_provider) ||
        (json_is_true(update_provider) && (!*id || strcmp(mode, "chat")))) return NULL;

    *err = "cannot save session";
    if (sqlite3_get_autocommit(db)) return NULL;
    if (expected) {
        const char *raw = json_string_value(json_object_get(in, "model_switch"));
        json_t *marker = raw ? json_loads(raw, JSON_REJECT_DUPLICATES, NULL) : NULL;
        const char *from_provider = marker ? json_string_value(json_object_get(marker, "from_provider")) : provider;
        const char *from_model = marker ? json_string_value(json_object_get(marker, "from_model")) : model;
        /* The journal lock already checked the exact marker against both routes. */
        bool ok = json_is_integer(expected) && json_integer_value(expected) >= 0 && *id && !strcmp(mode, "chat") &&
            (raw ? marker && json_is_true(update_provider) && from_provider && from_model : !json_is_true(update_provider)) &&
            append_at(db, id, from_provider, from_model, json_integer_value(expected));
        json_decref(marker);
        if (!ok) return NULL;
    }
    char *tools_json = json_dumps(tools, JSON_COMPACT);
    if (!tools_json) return NULL;
    sqlite3_int64 number = 0;
    json_t *reply = save_session_row(db, id, mode, provider, model, json_is_true(update_provider), &number, err);
    if (reply && !save_turn_row(db, number, model, user, answer, tools_json,
                                input_tokens, output_tokens, usage_measured)) {
        json_decref(reply);
        reply = NULL;
    }
    free(tools_json);
    if (reply) *err = NULL;
    return reply;
}

static bool branch_metadata(sqlite3_stmt *stmt, int column, char *out) {
    if (sqlite3_column_type(stmt, column) != SQLITE_TEXT) return false;
    const char *text = (const char *)sqlite3_column_text(stmt, column);
    if (!text) return false;
    size_t len = (size_t)sqlite3_column_bytes(stmt, column);
    if (len > SESSION_MAX_METADATA || memchr(text, '\0', len) || !single_line(text)) return false;
    memcpy(out, text, len + 1);
    return true;
}

static bool branch_copy_prefix(sqlite3 *db, sqlite3_int64 source, sqlite3_int64 child,
                               sqlite3_int64 through) {
    static const char sql[] =
        "INSERT INTO blood_turns(session_number,seq,model,user_text,assistant_text,tools_json) "
        "SELECT ?1,seq,model,user_text,assistant_text,tools_json FROM blood_turns "
        "WHERE session_number=?2 AND seq BETWEEN 1 AND ?3";
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
              sqlite3_bind_int64(stmt, 1, child) == SQLITE_OK &&
              sqlite3_bind_int64(stmt, 2, source) == SQLITE_OK &&
              sqlite3_bind_int64(stmt, 3, through) == SQLITE_OK &&
              sqlite3_step(stmt) == SQLITE_DONE && sqlite3_changes64(db) == through;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

json_t *session_branch_write(sqlite3 *db, json_t *in, const char **err) {
    *err = "invalid session branch";
    json_t *owner = json_object_get(in, "agent");
    bool operational = owner != NULL;
    if (!json_is_object(in) || json_object_size(in) != (operational ? 3 : 2)) return NULL;
    const char *id = save_string(json_object_get(in, "source_id"), 32);
    json_t *anchor = json_object_get(in, "through");
    if (!id || !*id || !save_id_valid(id) || !json_is_integer(anchor)) return NULL;
    sqlite3_int64 through = json_integer_value(anchor);
    if (through < 0) return NULL;

    *err = "cannot branch session";
    if (sqlite3_get_autocommit(db)) return NULL;
    // The unique (session_number, seq) key makes this an exact contiguous prefix
    // once all sequences in the range are integers and the count equals through.
    static const char sql[] =
        "SELECT s.number,s.provider,CASE WHEN ?2=0 THEN s.model ELSE t.model END FROM blood_sessions s "
        "LEFT JOIN blood_turns t ON t.session_number=s.number AND t.seq=?2 "
        "WHERE s.id=?1 AND s.number>0 AND (?2=0 OR t.seq IS NOT NULL) "
        "AND (?3=0 OR s.mode='chat') AND (SELECT count(*)=?2 "
        "AND count(CASE WHEN typeof(seq)<>'integer' THEN 1 END)=0 FROM blood_turns "
        "WHERE session_number=s.number AND seq BETWEEN 1 AND ?2)";
    sqlite3_stmt *stmt = NULL;
    sqlite3_int64 source = 0, child = 0;
    char provider[SESSION_MAX_METADATA + 1], model[SESSION_MAX_METADATA + 1];
    bool found = false;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 2, through) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 3, operational) != SQLITE_OK) goto done;
    int rc = sqlite3_step(stmt);
    if (rc != SQLITE_ROW) {
        if (rc == SQLITE_DONE) *err = SESSION_ERR_NOT_FOUND;
        goto done;
    }
    source = sqlite3_column_int64(stmt, 0);
    found = branch_metadata(stmt, 1, provider) && *provider && branch_metadata(stmt, 2, model) &&
            sqlite3_step(stmt) == SQLITE_DONE;
 done:
    if (sqlite3_finalize(stmt) != SQLITE_OK || !found) return NULL;
    json_t *reply = save_session_row(db, "", "chat", provider, model, false, &child, err);
    if (reply && !branch_copy_prefix(db, source, child, through)) {
        json_decref(reply);
        return NULL;
    }
    if (reply) *err = NULL;
    return reply;
}

bool session_name_valid(const char *name, size_t n) {
    if (!name || !n || n > SESSION_MAX_NAME) return false;
    for (size_t i = 0; i < n;) {
        uint32_t c = (unsigned char)name[i++];
        if (c >= 0x80) {
            size_t rest;
            uint32_t min;
            if (c >= 0xc2 && c <= 0xdf) {
                rest = 1;
                min = 0x80;
                c &= 0x1f;
            } else if (c >= 0xe0 && c <= 0xef) {
                rest = 2;
                min = 0x800;
                c &= 0xf;
            } else if (c >= 0xf0 && c <= 0xf4) {
                rest = 3;
                min = 0x10000;
                c &= 0x7;
            } else {
                return false;
            }
            if (rest > n - i) return false;
            for (size_t j = 0; j < rest; ++j) {
                unsigned char next = (unsigned char)name[i++];
                if ((next & 0xc0) != 0x80) return false;
                c = (c << 6) | (next & 0x3f);
            }
            if (c < min || c > 0x10ffff || (c >= 0xd800 && c <= 0xdfff)) return false;
        }
        // Match the chat editor's control and hidden-character filter.
        if (c < 0x20 || (c >= 0x7f && c <= 0x9f) || c == 0x61c ||
            c == 0x200e || c == 0x200f || (c >= 0x2028 && c <= 0x202e) ||
            (c >= 0x2066 && c <= 0x2069) || c == 0xfeff) return false;
    }
    return true;
}

static sqlite3_int64 rename_touch_session(sqlite3 *db, const char *id, const char **err) {
    static const char sql[] =
        "UPDATE blood_sessions SET updated_at=" SESSION_TIMESTAMP " "
        "WHERE id=?1 AND number>0 RETURNING number";
    sqlite3_stmt *stmt = NULL;
    sqlite3_int64 number = 0;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK) {
        int rc = sqlite3_step(stmt);
        if (rc == SQLITE_DONE) {
            *err = SESSION_ERR_NOT_FOUND;
        } else if (rc == SQLITE_ROW) {
            number = sqlite3_column_int64(stmt, 0);
            if (sqlite3_step(stmt) != SQLITE_DONE) number = 0;
        }
    }
    if (sqlite3_finalize(stmt) != SQLITE_OK) {
        *err = SESSION_ERR_UNAVAILABLE;
        return 0;
    }
    return number;
}

json_t *session_rename_write(sqlite3 *db, json_t *in, const char **err) {
    *err = SESSION_ERR_UNAVAILABLE;
    if (sqlite3_get_autocommit(db) || !json_is_object(in) || json_object_size(in) != 2)
        return NULL;
    const char *id = save_string(json_object_get(in, "id"), 32);
    json_t *value = json_object_get(in, "name");
    const char *name = save_string(value, SESSION_MAX_NAME);
    size_t len = json_string_length(value);
    if (!id || !*id || !save_id_valid(id) || !name || (len && !session_name_valid(name, len)))
        return NULL;

    sqlite3_int64 number = rename_touch_session(db, id, err);
    if (number <= 0) return NULL;
    static const char sql[] =
        "INSERT INTO blood_session_names(number,name) VALUES "
        "(?1,CASE WHEN ?2='' THEN 'session-' || strftime('%s','now') ELSE ?2 END) "
        "ON CONFLICT(number) DO UPDATE SET name=excluded.name RETURNING name";
    sqlite3_stmt *stmt = NULL;
    json_t *reply = NULL;
    bool ok = false;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_int64(stmt, 1, number) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, name, (int)len, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_TEXT) {
        const char *stored = (const char *)sqlite3_column_text(stmt, 0);
        size_t stored_len = (size_t)sqlite3_column_bytes(stmt, 0);
        if (session_name_valid(stored, stored_len)) reply = json_pack("{s:s}", "name", stored);
        ok = sqlite3_step(stmt) == SQLITE_DONE;
    }
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok) {
        json_decref(reply);
        return NULL;
    }
    if (reply) *err = NULL;
    return reply;
}

static bool valid_start(const char *text) {
    static const char prefix[] = "Conversation started at ";
    static const char suffix[] = ". This timestamp is fixed and does not update during the conversation.";
    if (!text || !single_line(text)) return false;
    size_t n = strlen(text), tail = sizeof(suffix) - 1;
    size_t head = sizeof(prefix) - 1;
    if (n < head + 16 + 2 + 12 + tail || strncmp(text, prefix, head) || strcmp(text + n - tail, suffix))
        return false;
    static const char shape[] = "0000-00-00 00:00 ";
    for (size_t i = 0; i < sizeof(shape) - 1; ++i) {
        char c = text[head + i];
        if (shape[i] == '0' ? (c < '0' || c > '9') : c != shape[i]) return false;
    }
    const char *zone = text + head + sizeof(shape) - 1;
    const char *offset = text + n - tail - 12;
    if (zone == offset || strncmp(offset, " (UTC", 5) || (offset[5] != '+' && offset[5] != '-') ||
        offset[8] != ':' || offset[11] != ')') return false;
    for (int i = 6; i <= 10; ++i)
        if (i != 8 && (offset[i] < '0' || offset[i] > '9')) return false;
    for (const char *p = zone; p < offset; ++p)
        if (!((*p >= 'A' && *p <= 'Z') || (*p >= 'a' && *p <= 'z') ||
              (*p >= '0' && *p <= '9') || *p == '+' || *p == '-')) return false;
    return true;
}

json_t *session_start_read(sqlite3 *db, const char *id) {
    static const char sql[] =
        "SELECT json_extract(m.parts,'$[1].Text') FROM main.messages m "
        "WHERE m.session_id=?1 AND " SESSION_START_ROW("m")
        " AND coalesce(m.compaction_tail,0)=0 ORDER BY m.sequence LIMIT 1";
    sqlite3_stmt *stmt = NULL;
    json_t *value = NULL;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_step(stmt) == SQLITE_ROW && sqlite3_column_type(stmt, 0) == SQLITE_TEXT &&
        sqlite3_column_bytes(stmt, 0) <= SESSION_MAX_METADATA) {
        const char *text = (const char *)sqlite3_column_text(stmt, 0);
        if (valid_start(text) && strlen(text) == (size_t)sqlite3_column_bytes(stmt, 0)) value = json_string(text);
    }
    sqlite3_finalize(stmt);
    return value;
}

bool session_start_write(sqlite3 *db, json_t *in, json_t *reply, bool branch) {
    static const char sql[] =
        "INSERT INTO main.messages(session_id,role,sequence,parts,text_content) "
        "SELECT s.id,'developer',EXISTS(SELECT 1 FROM main.messages h WHERE h.session_id=s.id "
        "AND h.sequence=0 AND h.role='system'),json_array(json_object('Type','conversation_start','Text',''),"
        "json_object('Type','text','Text',?2)),?2 FROM main.sessions s "
        "WHERE s.id=?1 AND coalesce(s.user_turns,0)=0 AND NOT EXISTS "
        "(SELECT 1 FROM main.messages m WHERE m.session_id=s.id AND " SESSION_START_ROW("m") ")";
    json_t *source = branch ? session_start_read(db, json_string_value(json_object_get(in, "source_id"))) : NULL;
    if (branch && !source) return true;
    const char *start = save_string(branch ? source : json_object_get(in, "conversation_start"), SESSION_MAX_METADATA);
    const char *id = json_string_value(json_object_get(reply, "id"));
    sqlite3_stmt *stmt = NULL;
    bool ok = id && valid_start(start) && sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 1, id, -1, SQLITE_STATIC) == SQLITE_OK &&
        sqlite3_bind_text(stmt, 2, start, -1, SQLITE_STATIC) == SQLITE_OK && sqlite3_step(stmt) == SQLITE_DONE;
    int result = sqlite3_finalize(stmt);
    json_decref(source);
    return ok && result == SQLITE_OK;
}
