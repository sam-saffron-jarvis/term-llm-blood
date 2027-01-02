#include "internal/session/db.h"

#include <stdlib.h>
#include <string.h>

#define MAX_GUIDANCE (128u * 1024u)

static bool legacy_table(sqlite3 *db) {
    return sqlite3_table_column_metadata(db, "main", "blood_session_unsent", "text",
        NULL, NULL, NULL, NULL, NULL) == SQLITE_OK;
}

static const char *input_string(json_t *in, const char *key, size_t max) {
    json_t *value = json_object_get(in, key);
    const char *text = json_string_value(value);
    size_t n = json_string_length(value);
    return text && n > 0 && n <= max && !memchr(text, '\0', n) ? text : NULL;
}

static bool bind_text(sqlite3_stmt *stmt, int index, const char *text) {
    return sqlite3_bind_text(stmt, index, text, -1, SQLITE_TRANSIENT) == SQLITE_OK;
}

static bool write_row(sqlite3 *db, const char *sql, const char *session,
                      const char *text, const char *message) {
    sqlite3_stmt *stmt = NULL;
    bool ok = sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) == SQLITE_OK &&
        bind_text(stmt, 1, session) && (!text || bind_text(stmt, 2, text)) &&
        (!message || bind_text(stmt, 3, message)) && sqlite3_step(stmt) == SQLITE_DONE &&
        sqlite3_changes(db) == 1;
    return sqlite3_finalize(stmt) == SQLITE_OK && ok;
}

static bool put(sqlite3 *db, const char *id, json_t *in, bool go) {
    json_t *entries = json_object_get(in, "entries");
    size_t n = json_array_size(entries);
    if (json_object_size(in) != 2 || !n || n > 16) return false;
    if (!go && !legacy_table(db) &&
        sqlite3_exec(db, SESSION_TABLE_UNSENT, NULL, NULL, NULL) != SQLITE_OK) return false;
    for (size_t i = 0; i < n; i++) {
        json_t *entry = json_array_get(entries, i);
        const char *text = json_string_value(entry);
        size_t len = json_string_length(entry);
        if (!text || !len || len > MAX_GUIDANCE || memchr(text, '\0', len)) return false;
        if (!go) {
            if (!write_row(db, "INSERT INTO main.blood_session_unsent(session_id,text) "
                "SELECT id,?2 FROM main.blood_sessions WHERE id=?1 AND mode='chat'", id, text, NULL)) return false;
            continue;
        }
        if (!write_row(db, "INSERT INTO main.session_steering_sequence(session_id,sequence) "
            "SELECT id,1 FROM main.sessions WHERE id=?1 AND mode='chat' "
            "ON CONFLICT(session_id) DO UPDATE SET sequence=sequence+1", id, NULL, NULL)) return false;
        // The Go reader decodes core.Message, not a provider-wire message.
        json_t *core = json_pack("{s:s,s:[{s:s,s:s}]}", "Role", "user", "Parts", "Type", "text", "Text", text);
        char *wire = core ? json_dumps(core, JSON_COMPACT) : NULL;
        json_decref(core);
        bool ok = wire && write_row(db, "INSERT INTO main.session_pending_steering "
            "(session_id,id,message,display_text,acceptance_sequence,origin,owner_kind) "
            "SELECT ?1,lower(hex(randomblob(16))),?3,?2,sequence,'user','unsent' "
            "FROM main.session_steering_sequence WHERE session_id=?1", id, text, wire);
        free(wire);
        if (!ok) return false;
    }
    return true;
}

static const char go_filter[] =
    " FROM main.session_pending_steering p WHERE p.session_id=?1 AND p.owner_kind='unsent' "
    "AND p.origin NOT IN ('job_notification','swarm_message') AND NOT EXISTS(SELECT 1 FROM main.messages m "
    "WHERE m.session_id=p.session_id AND m.client_message_id=p.id)";

static const char go_select[] =
    "SELECT p.id,CASE WHEN p.display_text<>'' THEN p.display_text ELSE p.attachment_summary END,"
    "p.message,p.attachment_summary";

static json_t *list(sqlite3 *db, const char *id, bool go, size_t budget) {
    json_t *rows = json_array();
    if (!rows || (!go && !legacy_table(db))) return rows;
    const char *legacy = "SELECT CAST(sequence AS TEXT),text,NULL,'' FROM main.blood_session_unsent "
                         "WHERE session_id=?1 ORDER BY sequence LIMIT 64";
    char *go_sql = go ? sqlite3_mprintf("%s%s ORDER BY p.acceptance_sequence LIMIT 64", go_select, go_filter) : NULL;
    sqlite3_stmt *stmt = NULL;
    bool ok = false;
    if ((go && !go_sql) || sqlite3_prepare_v2(db, go ? go_sql : legacy, -1, &stmt, NULL) != SQLITE_OK ||
        !bind_text(stmt, 1, id)) goto done;
    int rc;
    size_t used = 2;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *key = (const char *)sqlite3_column_text(stmt, 0);
        const char *text = (const char *)sqlite3_column_text(stmt, 1);
        const char *wire = (const char *)sqlite3_column_text(stmt, 2);
        const char *attachments = (const char *)sqlite3_column_text(stmt, 3);
        bool restorable = !go;
        if (go && wire && attachments && !*attachments) {
            json_t *core = json_loads(wire, JSON_REJECT_DUPLICATES, NULL);
            json_t *parts = json_object_get(core, "Parts");
            const char *role = json_string_value(json_object_get(core, "Role"));
            bool has_text = false, has_other = false;
            size_t index;
            json_t *part;
            json_array_foreach(parts, index, part) {
                const char *type = json_string_value(json_object_get(part, "Type"));
                if (type && !strcmp(type, "text")) has_text = true;
                else if (!type || (strcmp(type, "file") && strcmp(type, "agent_mention"))) has_other = true;
            }
            restorable = role && !strcmp(role, "user") && has_text && !has_other && text && *text;
            json_decref(core);
        }
        if (!key || !text || strlen(key) > 256 || strlen(text) > MAX_GUIDANCE) goto done;
        const size_t need = 256 + 6 * strlen(text);
        if (used + need > budget) { ok = used > 2; goto done; }
        used += need;
        json_t *row = json_pack("{s:s,s:s,s:b}", "id", key, "text", text, "restorable", restorable);
        if (!row || json_array_append_new(rows, row)) goto done;
    }
    ok = rc == SQLITE_DONE;
done:
    sqlite3_free(go_sql);
    if (sqlite3_finalize(stmt) != SQLITE_OK || !ok) { json_decref(rows); return NULL; }
    return rows;
}

json_t *session_unsent(sqlite3 *db, const char *op, json_t *in, bool go, size_t budget) {
    const char *id = input_string(in, "session_id", 256);
    if (!id) return NULL;
    if (!strcmp(op, "unsent_list")) return json_object_size(in) == 1 ? list(db, id, go, budget) : NULL;
    if (!strcmp(op, "unsent_put")) return put(db, id, in, go) ? json_object() : NULL;
    const char *row = input_string(in, "id", 256);
    if (!row || json_object_size(in) != 2 || (!go && !legacy_table(db))) return NULL;
    const char *sql = go ? "DELETE FROM main.session_pending_steering "
        "WHERE session_id=?1 AND id=?2 AND owner_kind='unsent'" :
        "DELETE FROM main.blood_session_unsent WHERE session_id=?1 AND CAST(sequence AS TEXT)=?2";
    return write_row(db, sql, id, row, NULL) ? json_object() : NULL;
}

void session_unsent_present(sqlite3_context *ctx, int argc, sqlite3_value **args) {
    (void)argc;
    sqlite3 *db = sqlite3_context_db_handle(ctx);
    bool go = sqlite3_user_data(ctx) != NULL;
    const char *id = (const char *)sqlite3_value_text(args[0]);
    bool found = false;
    sqlite3_stmt *stmt = NULL;
    char *go_sql = go ? sqlite3_mprintf("SELECT 1%s LIMIT 1", go_filter) : NULL;
    if (id && (go ? go_sql != NULL : legacy_table(db)) && sqlite3_prepare_v2(db,
        go ? go_sql : "SELECT 1 FROM main.blood_session_unsent WHERE session_id=?1 LIMIT 1",
        -1, &stmt, NULL) == SQLITE_OK && bind_text(stmt, 1, id)) found = sqlite3_step(stmt) == SQLITE_ROW;
    sqlite3_finalize(stmt);
    sqlite3_free(go_sql);
    sqlite3_result_int(ctx, found);
}
