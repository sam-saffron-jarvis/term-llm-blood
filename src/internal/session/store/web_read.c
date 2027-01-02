#include "internal/sqliteutil/store.h"
#include "internal/session/db.h"
#include <stdlib.h>
#include <string.h>

static const char *column_text(sqlite3_stmt *stmt, int col) {
    return (const char *)sqlite3_column_text(stmt, col);
}

/* Extract visible text from a Go parts JSON array (handling multi-part text,
 * reasoning, and tool_call parts cleanly). */
static int extract_parts(sqlite3_stmt *stmt, int col, char **out_text, size_t *out_len,
                         int *has_tool_call) {
    *out_text = NULL;
    *out_len = 0;
    if (has_tool_call)
        *has_tool_call = 0;
    const char *body = column_text(stmt, col);
    if (!body)
        return -1;
    json_t *parts = json_loadb(body, (size_t)sqlite3_column_bytes(stmt, col),
                               JSON_REJECT_DUPLICATES | JSON_ALLOW_NUL, NULL);
    if (!json_is_array(parts) || json_array_size(parts) == 0) {
        json_decref(parts);
        return -1;
    }
    char *buf = NULL;
    size_t len = 0, cap = 0;
    size_t idx;
    json_t *part;
    json_array_foreach(parts, idx, part) {
        if (!json_is_object(part)) {
            free(buf);
            json_decref(parts);
            return -1;
        }
        const char *type = json_string_value(json_object_get(part, "Type"));
        if (!type)
            continue;
        if (!strcmp(type, "text")) {
            json_t *value = json_object_get(part, "Text");
            if (!json_is_string(value)) {
                free(buf);
                json_decref(parts);
                return -1;
            }
            const char *s = json_string_value(value);
            size_t n = json_string_length(value);
            if (n > 0) {
                size_t sep = len > 0 ? 1 : 0;
                if (len + sep + n + 1 > cap) {
                    size_t next = cap ? cap * 2 : 256;
                    while (next < len + sep + n + 1)
                        next *= 2;
                    char *grown = realloc(buf, next);
                    if (!grown) {
                        free(buf);
                        json_decref(parts);
                        return -1;
                    }
                    buf = grown;
                    cap = next;
                }
                if (sep)
                    buf[len++] = '\n';
                memcpy(buf + len, s, n);
                len += n;
                buf[len] = '\0';
            }
        } else if (!strcmp(type, "tool_call") && has_tool_call) {
            *has_tool_call = 1;
        }
    }
    json_decref(parts);
    if (!buf) {
        buf = calloc(1, 1);
        if (!buf)
            return -1;
    }
    *out_text = buf;
    *out_len = len;
    return 0;
}

static int append_str(char **dst, size_t *dst_len, const char *src, size_t src_len) {
    if (!src_len)
        return 0;
    size_t sep = (*dst_len > 0) ? 1 : 0;
    char *grown = realloc(*dst, *dst_len + sep + src_len + 1);
    if (!grown)
        return -1;
    if (sep)
        grown[(*dst_len)++] = '\n';
    memcpy(grown + *dst_len, src, src_len);
    *dst_len += src_len;
    grown[*dst_len] = '\0';
    *dst = grown;
    return 0;
}

json_t *db_web_read(sqlite3 *db, const char *selector) {
    static const char session_sql[] =
        "SELECT id,number,COALESCE(NULLIF(provider_key,''),provider),model,"
        "COALESCE(NULLIF(name,''),NULLIF(generated_short_title,''),summary,''),"
        "CAST(round(unixepoch(db_timestamp(created_at),'subsec')*1000) AS INTEGER),"
        "CAST(round(unixepoch(db_timestamp(updated_at),'subsec')*1000) AS INTEGER),"
        "COALESCE(compaction_seq,0),COALESCE(reasoning_effort,'') "
        "FROM main.sessions WHERE COALESCE(archived,0)=0 AND parent_id IS NULL "
        "AND (id=?1 OR CAST(number AS TEXT)=?1) ORDER BY (id=?1) DESC LIMIT 1";
    static const char message_sql[] =
        "SELECT role,parts,COALESCE(client_message_id,''),COALESCE(response_id,''),"
        "CAST(round(unixepoch(db_timestamp(created_at),'subsec')*1000) AS INTEGER) "
        "FROM main.messages WHERE session_id=?1 AND sequence>=?2 "
        "AND COALESCE(compaction_tail,0)=0 "
        "AND NOT (role='system' AND sequence=0) "
        "AND NOT " SESSION_START_ROW("main.messages") " ORDER BY sequence,id";
    sqlite3_stmt *stmt = NULL;
    json_t *chat = NULL, *client = NULL, *marker = NULL;
    char *u_text = NULL, *a_text = NULL, *last_resp = NULL;
    size_t u_len = 0, a_len = 0;
    int has_user = 0, has_assistant = 0, pending_tool = 0;
    json_int_t at = 0;
    sqlite3_int64 comp_seq = 0;
    if (!db || !selector || !*selector)
        return NULL;
    if (sqlite3_prepare_v2(db, session_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, selector, -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_step(stmt) != SQLITE_ROW || sqlite3_column_int64(stmt, 1) < 1 ||
        sqlite3_column_type(stmt, 5) == SQLITE_NULL || sqlite3_column_int64(stmt, 5) < 0 ||
        sqlite3_column_type(stmt, 6) == SQLITE_NULL || sqlite3_column_int64(stmt, 6) < 0)
        goto fail;
    comp_seq = sqlite3_column_int64(stmt, 7);
    chat = json_pack("{s:s,s:I,s:s,s:s,s:s,s:I,s:I,s:s,s:[]}", "id", column_text(stmt, 0), "number",
                     (json_int_t)sqlite3_column_int64(stmt, 1), "provider", column_text(stmt, 2),
                     "model", column_text(stmt, 3), "title", column_text(stmt, 4), "created",
                     (json_int_t)sqlite3_column_int64(stmt, 5), "updated",
                     (json_int_t)sqlite3_column_int64(stmt, 6), "effort", column_text(stmt, 8), "turns");
    sqlite3_finalize(stmt);
    stmt = NULL;
    if (!chat || sqlite3_prepare_v2(db, message_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_text(stmt, 1, js_text(chat, "id"), -1, SQLITE_TRANSIENT) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 2, comp_seq) != SQLITE_OK)
        goto fail;
    json_t *turns = json_object_get(chat, "turns");
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *role = column_text(stmt, 0);
        if (!role)
            goto fail;
        if (!strcmp(role, "event")) {
            char *piece = NULL;
            size_t length = 0;
            if (has_user && !has_assistant && extract_parts(stmt, 1, &piece, &length, NULL) == 0) {
                json_t *event = json_loadb(piece, length, 0, NULL);
                const char *status = js_text(event, "status");
                const char *type = js_text(event, "type");
                if (type && !strcmp(type, "model_swap") && (!status || !*status || !strcmp(status, "succeeded"))) {
                    json_decref(marker);
                    marker = json_stringn(piece, length);
                    const char *rid = column_text(stmt, 3);
                    if (rid && *rid) {
                        free(last_resp);
                        last_resp = strdup(rid);
                    }
                }
                json_decref(event);
                free(piece);
            }
            continue;
        }
        if (!strcmp(role, "system") || !strcmp(role, "developer"))
            continue;
        if (!strcmp(role, "user")) {
            if (has_user) {
                if ((!has_assistant && !marker) || pending_tool)
                    goto fail;
                json_t *turn = json_pack("{s:s#,s:s#,s:O,s:s,s:I}", "user", u_text ? u_text : "",
                                         u_len, "answer", a_text ? a_text : "", a_len, "client",
                                         client, "response", last_resp ? last_resp : "", "at", at);
                if (turn && marker) {
                    json_object_set(turn, "marker", marker);
                    json_object_set_new(turn, "pending_answer", json_boolean(!has_assistant));
                }
                if (!turn || json_array_append_new(turns, turn)) {
                    json_decref(turn);
                    goto fail;
                }
                free(u_text); u_text = NULL; u_len = 0;
                free(a_text); a_text = NULL; a_len = 0;
                free(last_resp); last_resp = NULL;
                json_decref(client); client = NULL;
                json_decref(marker); marker = NULL;
                has_assistant = 0;
                pending_tool = 0;
            }
            if (sqlite3_column_type(stmt, 4) == SQLITE_NULL || sqlite3_column_int64(stmt, 4) < 0)
                goto fail;
            if (extract_parts(stmt, 1, &u_text, &u_len, NULL) != 0)
                goto fail;
            const char *cid = column_text(stmt, 2);
            client = cid ? json_stringn(cid, (size_t)sqlite3_column_bytes(stmt, 2)) : json_string("");
            if (!client)
                goto fail;
            at = (json_int_t)sqlite3_column_int64(stmt, 4);
            has_user = 1;
        } else if (!strcmp(role, "assistant")) {
            if (!has_user)
                goto fail;
            char *piece = NULL;
            size_t plen = 0;
            int saw_tc = 0;
            if (extract_parts(stmt, 1, &piece, &plen, &saw_tc) != 0)
                goto fail;
            int ok = append_str(&a_text, &a_len, piece, plen) == 0;
            free(piece);
            if (!ok)
                goto fail;
            const char *rid = column_text(stmt, 3);
            if (rid && *rid) {
                free(last_resp);
                last_resp = strdup(rid);
                if (!last_resp)
                    goto fail;
            }
            if (saw_tc)
                pending_tool = 1;
            else {
                has_assistant = 1;
                pending_tool = 0;
            }
        } else if (!strcmp(role, "tool")) {
            if (!has_user)
                goto fail;
            pending_tool = 0;
        }
    }
    if (rc != SQLITE_DONE)
        goto fail;
    if (has_user) {
        if ((!has_assistant && !marker) || pending_tool)
            goto fail;
        json_t *turn = json_pack("{s:s#,s:s#,s:O,s:s,s:I}", "user", u_text ? u_text : "", u_len,
                                 "answer", a_text ? a_text : "", a_len, "client", client,
                                 "response", last_resp ? last_resp : "", "at", at);
        if (turn && marker) {
            json_object_set(turn, "marker", marker);
            json_object_set_new(turn, "pending_answer", json_boolean(!has_assistant));
        }
        if (!turn || json_array_append_new(turns, turn)) {
            json_decref(turn);
            goto fail;
        }
    }
    sqlite3_finalize(stmt);
    free(u_text);
    free(a_text);
    free(last_resp);
    json_decref(client);
    json_decref(marker);
    return chat;

fail:
    sqlite3_finalize(stmt);
    free(u_text);
    free(a_text);
    free(last_resp);
    json_decref(client);
    json_decref(chat);
    return NULL;
}
