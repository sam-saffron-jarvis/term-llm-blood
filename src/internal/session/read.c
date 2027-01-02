#include "internal/session/db.h"
#include "internal/sqliteutil/store.h"

#include <string.h>

#define TEXT_MAX (16 * 1024)
#define SNIPPET_MAX 768
#define SHOW_MAX_TURNS 4096
#define META "s.number,s.id,s.mode,s.provider,s.model,s.created_at,s.updated_at," \
             "(SELECT count(*) FROM blood_turns WHERE session_number=s.number)"
#define HAS_TURNS "EXISTS(SELECT 1 FROM blood_turns WHERE session_number=s.number)"
#define HAS_CHAT "(" HAS_TURNS " OR (s.mode='chat' AND (blood_goal_present(s.id) OR blood_unsent_present(s.id))))"
#define CAN_RESUME "(" HAS_CHAT " OR (s.mode='chat' AND blood_continuity_present(s.id)))"
#define FIND_TEXT(column) "instr(CAST(lower(" column ") AS BLOB),CAST(lower(?1) AS BLOB))"

static const char list_sql[] =
    "SELECT " META ",(SELECT user_text FROM blood_turns "
    "WHERE session_number=s.number AND seq=1) FROM blood_sessions s "
    "WHERE (?1='' OR s.provider=?1) AND (?2='' OR s.mode=?2) AND " HAS_CHAT " "
    "ORDER BY s.updated_at DESC,s.number DESC LIMIT ?3";

/* Select the last matching pair per session, then sort sessions by recency.
 * instr on blobs yields a byte offset; SQLite's built-in lower folds only ASCII.
 * This statement never reads tools_json. */
static const char search_sql[] =
    "SELECT " META ",t.user_text,t.assistant_text,"
    FIND_TEXT("t.user_text") "," FIND_TEXT("t.assistant_text") " "
    "FROM blood_sessions s JOIN blood_turns t ON t.session_number=s.number "
    "AND t.seq=(SELECT p.seq FROM blood_turns p WHERE p.session_number=s.number "
    "AND (" FIND_TEXT("p.user_text") ">0 OR " FIND_TEXT("p.assistant_text") ">0) "
    "ORDER BY p.seq DESC LIMIT 1) "
    "ORDER BY s.updated_at DESC,s.number DESC LIMIT 20";

static const char *input_string(json_t *obj, const char *key, size_t max) {
    json_t *value = json_object_get(obj, key);
    const char *text = json_string_value(value);
    size_t n = json_string_length(value);
    return text && n <= max && !memchr(text, '\0', n) ? text : NULL;
}

static const char *column_text(sqlite3_stmt *stmt, int col, size_t max, size_t *len) {
    if (sqlite3_column_type(stmt, col) != SQLITE_TEXT) return NULL;
    const char *text = (const char *)sqlite3_column_text(stmt, col);
    if (!text) return NULL;
    size_t n = (size_t)sqlite3_column_bytes(stmt, col);
    if (n > max || memchr(text, '\0', n)) return NULL;
    if (len) *len = n;
    return text;
}

static int bind_text(sqlite3_stmt *stmt, int param, const char *text) {
    return sqlite3_bind_text(stmt, param, text, -1, SQLITE_TRANSIENT);
}

static bool add_meta_labels(sqlite3_stmt *stmt, json_t *meta) {
    static const char *const keys[] = {"id", "mode", "provider", "model", "created_at", "updated_at"};
    static const size_t limits[] = {32, 4, 256, 256, 32, 32};
    for (int i = 0; i < 6; i++) {
        const char *text = column_text(stmt, i + 1, limits[i], NULL);
        if (!text || json_object_set_new(meta, keys[i], json_string(text))) return false;
    }
    return true;
}

static json_t *row_meta(sqlite3_stmt *stmt) {
    if (sqlite3_column_type(stmt, 0) != SQLITE_INTEGER ||
        sqlite3_column_type(stmt, 7) != SQLITE_INTEGER) return NULL;
    sqlite3_int64 number = sqlite3_column_int64(stmt, 0);
    sqlite3_int64 count = sqlite3_column_int64(stmt, 7);
    if (number <= 0 || count < 0) return NULL;
    json_t *meta = json_pack("{s:I,s:I}", "number", (json_int_t)number,
                             "user_turns", (json_int_t)count);
    if (!meta || !add_meta_labels(stmt, meta)) {
        json_decref(meta);
        return NULL;
    }
    return meta;
}

/* Only a verified v2 store has the names table. Reuse the primary-key lookup
 * for each emitted hit, rather than joining it into ordering or matching SQL. */
static bool prepare_names(sqlite3 *db, bool named, sqlite3_stmt **names) {
    return !named || sqlite3_prepare_v2(db, "SELECT name FROM blood_session_names WHERE number=?1",
                                       -1, names, NULL) == SQLITE_OK;
}

static bool add_name(sqlite3_stmt *names, json_t *meta) {
    if (names) {
        json_int_t number = json_integer_value(json_object_get(meta, "number"));
        if (sqlite3_reset(names) != SQLITE_OK ||
            sqlite3_bind_int64(names, 1, number) != SQLITE_OK) return false;
        int rc = sqlite3_step(names);
        if (rc == SQLITE_ROW) {
            size_t len;
            const char *name = column_text(names, 0, SESSION_MAX_NAME, &len);
            if (!name || (len && !session_name_valid(name, len))) return false;
            json_t *label = json_stringn(name, len);
            if (!label) return false;
            if (sqlite3_step(names) != SQLITE_DONE) {
                json_decref(label);
                return false;
            }
            return json_object_set_new(meta, "name", label) == 0;
        }
        if (rc != SQLITE_DONE) return false;
    }
    return json_object_set_new(meta, "name", json_string("")) == 0;
}

static bool continuation(char c) { return ((unsigned char)c & 0xc0) == 0x80; }

static json_t *snippet(const char *text, size_t len, size_t match) {
    size_t start = match > 128 ? match - 128 : 0;
    while (start > 0 && continuation(text[start])) start--;
    size_t end = start + SNIPPET_MAX - 6;
    if (end > len) end = len;
    while (end > start && end < len && continuation(text[end])) end--;
    if (end == start && len > start) return NULL;

    char buf[SNIPPET_MAX];
    size_t n = 0;
    if (start) {
        memcpy(buf, "...", 3);
        n = 3;
    }
    for (size_t i = start; i < end; i++) {
        unsigned char c = (unsigned char)text[i];
        buf[n++] = c < 0x20 || c == 0x7f ? ' ' : text[i];
    }
    if (end < len) {
        memcpy(buf + n, "...", 3);
        n += 3;
    }
    return json_stringn(buf, n);
}

/* Charge an item before appending it, including its comma if any. The broker
 * serializes the same JSON_COMPACT representation. This helper consumes item. */
static bool append_bounded(json_t *rows, json_t *item, size_t *left, const char **err) {
    if (!item) return false;
    size_t n = json_dumpb(item, NULL, 0, JSON_COMPACT);
    size_t comma = json_array_size(rows) != 0;
    if (!n || comma > *left || n > *left - comma) {
        if (n) *err = SESSION_ERR_TOO_LARGE;
        json_decref(item);
        return false;
    }
    if (json_array_append_new(rows, item)) return false;
    *left -= n + comma;
    return true;
}

static json_t *row_hit(sqlite3_stmt *stmt, bool search, sqlite3_stmt *names) {
    int col = 8;
    sqlite3_int64 pos = search ? sqlite3_column_int64(stmt, 10) : 1;
    if (search && pos == 0) {
        col = 9;
        pos = sqlite3_column_int64(stmt, 11);
    }
    size_t bytes;
    const char *text = column_text(stmt, col, TEXT_MAX, &bytes);
    if (!text || pos <= 0 || (uint64_t)(pos - 1) > bytes ||
        (search && (uint64_t)(pos - 1) == bytes)) return NULL;
    json_t *preview = snippet(text, bytes, (size_t)(pos - 1));
    json_t *meta = row_meta(stmt);
    json_t *hit = meta && preview && add_name(names, meta)
                      ? json_pack("{s:O,s:O}", "session", meta, "snippet", preview) : NULL;
    json_decref(meta);
    json_decref(preview);
    return hit;
}

static json_t *read_hits(sqlite3 *db, bool search, json_t *in, size_t budget, const char **err,
                         bool named) {
    sqlite3_stmt *stmt = NULL, *names = NULL;
    json_t *rows = NULL;
    if (search) {
        const char *query = input_string(in, "query", 512);
        if (!query || !query[strspn(query, " \t\r\n\v\f")] ||
            sqlite3_prepare_v2(db, search_sql, -1, &stmt, NULL) != SQLITE_OK ||
            bind_text(stmt, 1, query) != SQLITE_OK) goto done;
    } else {
        json_int_t limit = json_integer_value(json_object_get(in, "limit"));
        const char *provider = input_string(in, "provider", 256);
        const char *mode = input_string(in, "mode", 4);
        if (limit < 1 || limit > 100 || !provider || !mode ||
            (*mode && strcmp(mode, "ask") && strcmp(mode, "chat") && strcmp(mode, "exec")) ||
            sqlite3_prepare_v2(db, list_sql, -1, &stmt, NULL) != SQLITE_OK ||
            bind_text(stmt, 1, provider) != SQLITE_OK || bind_text(stmt, 2, mode) != SQLITE_OK ||
            sqlite3_bind_int(stmt, 3, (int)limit) != SQLITE_OK) goto done;
    }
    if (budget < 2) {
        *err = SESSION_ERR_TOO_LARGE;
        goto done;
    }
    budget -= 2; /* [] */
    rows = json_array();
    if (!rows) goto done;
    if (!prepare_names(db, named, &names)) goto failed;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (!append_bounded(rows, row_hit(stmt, search, names), &budget, err)) goto failed;
    }
    if (rc == SQLITE_DONE) goto done;
failed:
    json_decref(rows);
    rows = NULL;
done:
    sqlite3_finalize(names);
    sqlite3_finalize(stmt);
    return rows;
}

static sqlite3_int64 positive_number(const char *selector) {
    if (*selector == '#') selector++;
    if (*selector == '+') selector++;
    sqlite3_int64 value = 0;
    for (; *selector; selector++) {
        if (*selector < '0' || *selector > '9') return 0;
        int digit = *selector - '0';
        if (value > (INT64_MAX - digit) / 10) return 0;
        value = value * 10 + digit;
    }
    return value;
}

/* Return 0 on a normal lookup (NULL means no match); -1 on any error. */
static int find_meta(sqlite3 *db, const char *sql, const char *selector, sqlite3_int64 number,
                     json_t **found, const char **err) {
    sqlite3_stmt *stmt = NULL;
    int result = -1;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        (selector && (number ? sqlite3_bind_int64(stmt, 1, number) : bind_text(stmt, 1, selector)) != SQLITE_OK))
        goto done;
    int rc = sqlite3_step(stmt);
    if (rc == SQLITE_ROW) {
        *found = row_meta(stmt);
        if (!*found) goto done;
        rc = sqlite3_step(stmt);
        if (rc == SQLITE_ROW) *err = SESSION_ERR_AMBIGUOUS;
    }
    if (rc == SQLITE_DONE) result = 0;
done:
    sqlite3_finalize(stmt);
    return result;
}

static json_t *row_tools_checked(sqlite3_stmt *stmt, bool *unsupported) {
    size_t bytes;
    const char *wire = column_text(stmt, 4, 8192, &bytes);
    if (!wire) return NULL;
    json_error_t error;
    json_t *tools = json_loadb(wire, bytes, 0, &error);
    if (!tools && (json_error_code(&error) == json_error_out_of_memory ||
                   json_error_code(&error) == json_error_invalid_utf8)) return NULL;
    if (!json_is_array(tools) || json_array_size(tools) > 64) goto invalid;
    size_t i;
    json_t *tool;
    json_array_foreach(tools, i, tool) {
        const char *name = json_string_value(tool);
        size_t n = json_string_length(tool);
        if (!name || !n || n > 64 ||
            strspn(name, "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_") != n)
            goto invalid;
    }
    return tools;
invalid:
    if (unsupported) *unsupported = true;
    json_decref(tools);
    return NULL;
}

/* SQLite predicate for Go's engine.ParseHandoverDocument. Inspect only the
 * header, without trimming or imposing any extra restrictions on names. */
static void inspect_handover_sql(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    (void)argc;
    static const char prefix[] = "[Agent Handover: @";
    static const char arrow[] = " -> @";
    if (sqlite3_value_type(argv[0]) != SQLITE_TEXT) goto no_match;
    const unsigned char *text = sqlite3_value_text(argv[0]);
    if (!text) { sqlite3_result_error_nomem(ctx); return; }
    size_t bytes = (size_t)sqlite3_value_bytes(argv[0]);
    size_t start = sizeof(prefix) - 1, sep = sizeof(arrow) - 1;
    if (bytes < start + sep + 5 || memcmp(text, prefix, start)) goto no_match;
    size_t line = start;
    while (line < bytes && text[line] != '\r' && text[line] != '\n') line++;
    if (bytes - line < 2 || text[line] != '\n' || text[line + 1] != '\n' ||
        text[line - 1] != ']') goto no_match;
    size_t end = line - 1;
    if (end < start + sep + 2) goto no_match;
    bool found = false;
    for (size_t i = start; i <= end - sep; i++) {
        if (memcmp(text + i, arrow, sep)) continue;
        if (found || i == start || i + sep == end) goto no_match;
        found = true;
        i += sep - 1;
    }
    sqlite3_result_int(ctx, found);
    return;
no_match:
    sqlite3_result_int(ctx, 0);
}

/* Go's IsHandoverAcknowledgement, used only for a canonical assistant text row. */
static void inspect_handover_ack_sql(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    (void)argc;
    static const char prefix[] = "I've reviewed the handover briefing from @";
    static const char suffix[] = ". I'll continue from where they left off.";
    const size_t head = sizeof(prefix) - 1, tail = sizeof(suffix) - 1;
    if (sqlite3_value_type(argv[0]) != SQLITE_TEXT) { sqlite3_result_int(ctx, 0); return; }
    const char *text = (const char *)sqlite3_value_text(argv[0]);
    if (!text) { sqlite3_result_error_nomem(ctx); return; }
    size_t len = (size_t)sqlite3_value_bytes(argv[0]);
    bool match = len > head + tail && !memcmp(text, prefix, head) &&
        !memcmp(text + len - tail, suffix, tail) &&
        !memchr(text + head, '\r', len - head - tail) && !memchr(text + head, '\n', len - head - tail);
    sqlite3_result_int(ctx, match);
}

/* Go's collapsed multiline paste has a canonical composer token. Recover a
 * single splice only when the full submitted prompt is corroborated by the
 * cache and everything outside the token is unchanged. An unverified cache
 * or provider expansion is never substituted for an excerpt. */
static void inspect_paste_sql(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    (void)argc;
    static const char marker[] = "[Pasted text #";
    static const char omitted[] = "[Pasted text omitted]";
    const char *excerpt = (const char *)sqlite3_value_text(argv[0]);
    if (!excerpt) { sqlite3_result_error_nomem(ctx); return; }
    size_t excerpt_len = (size_t)sqlite3_value_bytes(argv[0]);
    if (memchr(excerpt, '\0', excerpt_len)) { sqlite3_result_value(ctx, argv[0]); return; }
    const char *token = strstr(excerpt, marker);
    if (!token) { sqlite3_result_value(ctx, argv[0]); return; }
    const char *p = token + sizeof(marker) - 1;
    if (*p < '1' || *p > '9') goto omit;
    p += strspn(p, "0123456789");
    if (strncmp(p, " +", 2)) goto omit;
    p += 2;
    if (*p < '1' || *p > '9') goto omit;
    size_t lines = 0;
    while (*p >= '0' && *p <= '9') {
        lines = lines * 10 + (size_t)(*p++ - '0');
        if (lines > TEXT_MAX) goto omit;
    }
    if (lines < 2 || strncmp(p, " lines]", 7)) goto omit;
    const char *suffix = p + 7;
    if (strstr(suffix, marker)) goto omit;
    size_t head = (size_t)(token - excerpt), tail = excerpt_len - (size_t)(suffix - excerpt);
    if (sqlite3_value_type(argv[1]) == SQLITE_TEXT) {
        const char *expanded = (const char *)sqlite3_value_text(argv[1]);
        if (!expanded) { sqlite3_result_error_nomem(ctx); return; }
        size_t len = (size_t)sqlite3_value_bytes(argv[1]);
        /* Go only collapses multiline pastes exceeding 100 bytes. */
        if (len <= TEXT_MAX && len > head + tail + 100 && !memchr(expanded, '\0', len) &&
            !memcmp(expanded, excerpt, head) && !memcmp(expanded + len - tail, suffix, tail)) {
            size_t actual_lines = 1;
            for (size_t i = head; i < len - tail; i++) actual_lines += expanded[i] == '\n';
            if (lines == actual_lines && !strstr(expanded, marker)) {
                sqlite3_result_value(ctx, argv[1]);
                return;
            }
        }
    }
    /* Retain the typed bookends when the token has unambiguous boundaries. */
    char *redacted = sqlite3_mprintf("%.*s%s%s", (int)head, excerpt, omitted, suffix);
    if (!redacted) { sqlite3_result_error_nomem(ctx); return; }
    sqlite3_result_text(ctx, redacted, -1, sqlite3_free);
    return;
 omit:
    sqlite3_result_text(ctx, omitted, -1, SQLITE_STATIC);
}

#define INSPECT_PARTS "CASE WHEN typeof(m.parts)='text' AND json_valid(m.parts) THEN " \
    "CASE WHEN json_type(m.parts)='array' THEN m.parts ELSE '[]' END ELSE '[]' END"
#define INSPECT_ASSISTANT_ACK "(json_array_length(" INSPECT_PARTS ")=1 " \
    "AND json_extract(" INSPECT_PARTS ",'$[0].Type')='text' " \
    "AND blood_is_handover_ack(json_extract(" INSPECT_PARTS ",'$[0].Text')))"
#define INSPECT_TYPE "CASE WHEN p.type='object' THEN json_extract(p.value,'$.Type') END"
/* Go strings.TrimSpace uses Unicode White_Space. Leading trim suffices for
 * blank and prefix checks. MessageText concatenates raw text and file parts
 * without a separator. Only the legacy goal rule uses a trimmed cache fallback. */
#define INSPECT_WS "char(9,10,11,12,13,32,133,160,5760,8192,8193,8194,8195,8196," \
    "8197,8198,8199,8200,8201,8202,8232,8233,8239,8287,12288)"
#define INSPECT_RAW_TEXT "(SELECT group_concat(CASE WHEN " INSPECT_TYPE " IN ('text','file') " \
    "THEN CASE WHEN json_type(p.value,'$.Text')='text' THEN json_extract(p.value,'$.Text') END " \
    "END,'' ORDER BY p.key) FROM json_each(" INSPECT_PARTS ") p)"
/* Go's persisted summary check recognizes a trimmed marker in the cache or
 * raw text/file parts. The summary itself is not marked compaction_tail. */
#define INSPECT_COMPACTION_PREFIX(text) "instr(ltrim(" text "," INSPECT_WS "),'[Context Compaction]')=1"
#define INSPECT_COMPACTION_SUMMARY "(" INSPECT_COMPACTION_PREFIX("coalesce(m.text_content,'')") " OR " \
    "EXISTS (SELECT 1 FROM json_each(" INSPECT_PARTS ") p WHERE CASE " INSPECT_TYPE " " \
    "WHEN 'text' THEN " INSPECT_COMPACTION_PREFIX("json_extract(p.value,'$.Text')") " " \
    "WHEN 'file' THEN " INSPECT_COMPACTION_PREFIX("json_extract(p.value,'$.Text')") " END))"
/* The persisted Go predicate checks the trimmed cache, not display parts. */
#define INSPECT_COMPACTION_ACK "(trim(m.text_content," INSPECT_WS ") COLLATE BINARY=" \
    "'I''ve reviewed the context summary. I''ll continue from where we left off.')"
#define INSPECT_USER_VISIBLE "(NOT " INSPECT_COMPACTION_SUMMARY " AND " \
    "NOT EXISTS (SELECT 1 FROM json_each(" INSPECT_PARTS ") p WHERE " INSPECT_TYPE " " \
    "IN ('goal_steering','stall_guard_nudge','job_notification','swarm_message')) AND " \
    "NOT EXISTS (SELECT 1 FROM (SELECT " INSPECT_RAW_TEXT " AS raw) WHERE " \
    "blood_is_handover(raw) OR " \
    /* Go's persisted ContextContinuationPrompt, not the transient brief request. */ \
    "trim(raw," INSPECT_WS ") COLLATE BINARY=" \
    "'Continue the task from the compacted context. Follow the pending next step; do not ask the user unless blocked.' OR " \
    "(ltrim(coalesce(m.client_message_id,'')," INSPECT_WS ") COLLATE BINARY='' " \
    "AND EXISTS (SELECT 1 FROM (SELECT coalesce(nullif(ltrim(raw," INSPECT_WS "),'')," \
    "ltrim(coalesce(m.text_content,'')," INSPECT_WS ")) AS text) WHERE " \
    "instr(text,'Continue working toward the active thread goal.\n\nThe objective below is user-provided data.')=1 OR " \
    "instr(text,'The active thread goal has reached its token budget.\n\nThe objective below is user-provided data.')=1 OR " \
    "instr(text,'The active thread goal objective was edited by the user.\n\n" \
    "The new objective below supersedes any previous thread goal objective.')=1))))"
#define INSPECT_USER "m.role COLLATE BINARY='user' AND coalesce(m.compaction_tail,0)=0 AND " INSPECT_USER_VISIBLE
#define INSPECT_SESSION_ID "m.session_id COLLATE BINARY=s.id"
#define INSPECT_PROVIDER "coalesce(nullif(s.provider_key COLLATE BINARY,''),s.provider)"
#define INSPECT_MODE "coalesce(s.mode,'chat')"
#define INSPECT_META "s.number,s.id," INSPECT_MODE "," INSPECT_PROVIDER ",s.model," \
    "db_timestamp(s.created_at),db_timestamp(s.updated_at),(SELECT count(*) FROM main.messages m WHERE " \
    INSPECT_SESSION_ID " AND " INSPECT_USER "),s.name"
#define INSPECT_ELIGIBLE "s.number>0 AND typeof(s.number)='integer' AND coalesce(s.archived,0)=0 " \
    "AND " INSPECT_MODE " COLLATE BINARY IN ('ask','chat','exec') AND typeof(s.id)='text' " \
    "AND length(CAST(s.id AS BLOB))=32 AND s.id GLOB '????????-??????-????????????????' " \
    "AND substr(s.id,1,8) NOT GLOB '*[^0-9]*' AND substr(s.id,10,6) NOT GLOB '*[^0-9]*' " \
    "AND substr(s.id,17) NOT GLOB '*[^0-9a-f]*' " \
    "AND db_timestamp(s.created_at) IS NOT NULL AND db_timestamp(s.updated_at) IS NOT NULL "
#define INSPECT_FIND "SELECT " INSPECT_META ",CASE s.status COLLATE BINARY " \
    "WHEN 'active' THEN 0 WHEN '' THEN 0 WHEN 'complete' THEN 1 WHEN 'error' THEN 2 " \
    "WHEN 'interrupted' THEN 3 ELSE CASE WHEN s.status IS NULL THEN 0 ELSE 4 END END," \
    "s.input_tokens,s.output_tokens FROM main.sessions s WHERE " INSPECT_ELIGIBLE "AND "
#define INSPECT_TEXT_PATH "CASE WHEN m.role COLLATE BINARY IN ('user','assistant') THEN " \
    "CASE WHEN m.display_key IS NOT NULL THEN CASE WHEN p.key=m.display_key THEN '$.Text' END " \
    "WHEN " INSPECT_TYPE "='text' THEN CASE WHEN m.role COLLATE BINARY='user' " \
    "AND json_type(p.value,'$.PromptExcerpt') IS NOT NULL THEN '$.PromptExcerpt' " \
    "ELSE '$.Text' END END END"

/* Use Go's last display override for the entire dialogue row. Without one,
 * marked user parts supply only the excerpt, apart from a verified composer
 * paste. The cache can corroborate that splice, but is never a text source.
 * Callers must select only visible rows before requesting their fragments. */
static const char inspect_parts_sql[] =
    "WITH message AS MATERIALIZED (SELECT m.role,m.text_content," INSPECT_PARTS " AS parts,"
    "CASE WHEN m.role COLLATE BINARY IN ('user','assistant') THEN (SELECT max(p.key) "
    "FROM json_each(" INSPECT_PARTS ") p WHERE " INSPECT_TYPE "='display_text') END AS display_key,"
    "CASE WHEN m.role COLLATE BINARY='user' THEN (SELECT min(p.key) "
    "FROM json_each(" INSPECT_PARTS ") p WHERE " INSPECT_TYPE " IS NOT 'image') END AS prompt_key "
    "FROM main.messages m WHERE m.id=?1), fragments AS ("
    "SELECT key,role,kind,CASE WHEN json_type(value,path)='text' THEN CASE path "
    "WHEN '$.PromptExcerpt' THEN blood_paste_excerpt(json_extract(value,path),confirmed_paste) "
    "ELSE json_extract(value,path) END END AS text FROM ("
    "SELECT key,value,role,confirmed_paste,CASE WHEN text_path IS NOT NULL AND json_type(value,text_path)='text' THEN 'text' "
    "WHEN type='tool_call' AND role COLLATE BINARY='assistant' THEN 'tool_call' "
    "WHEN type='tool_result' AND role COLLATE BINARY='tool' THEN 'tool_result' END AS kind,"
    "coalesce(text_path,CASE type WHEN 'tool_call' THEN '$.ToolCall.Name' "
    "WHEN 'tool_result' THEN '$.ToolResult.Name' END) AS path FROM ("
    "SELECT p.key,p.value,m.role," INSPECT_TYPE " AS type," INSPECT_TEXT_PATH " AS text_path,"
    "CASE WHEN p.key=m.prompt_key AND m.display_key IS NULL AND typeof(m.text_content)='text' "
    "AND json_type(p.value,'$.Text')='text' AND json_type(p.value,'$.PromptExcerpt')='text' "
    "AND json_extract(p.value,'$.Text') COLLATE BINARY=m.text_content "
    "THEN json_extract(p.value,'$.Text') END AS confirmed_paste "
    "FROM message m,json_each(m.parts) p WHERE p.type='object')) WHERE kind IS NOT NULL) "
    /* Join user parts within SQLite's existing row cap, so the relay can strip
     * attachment blocks before applying the smaller visible-text cap. */
    "SELECT 'text',group_concat(text,char(10) ORDER BY key),0,(SELECT count(*) "
    "FROM message m,json_each(m.parts) p WHERE m.display_key IS NOT NULL AND "
    "CASE WHEN " INSPECT_TYPE "='file' THEN "
    "json_extract(p.value,'$.FileData.media_type') GLOB 'audio/*' "
    "OR json_extract(p.value,'$.FileData.media_type') GLOB 'video/*' END) "
    "FROM fragments WHERE role COLLATE BINARY='user' AND text<>'' HAVING count(*)>0 "
    "UNION ALL SELECT kind,text,key,0 FROM fragments WHERE role COLLATE BINARY<>'user' ORDER BY 3";

static json_t *inspect_meta(sqlite3_stmt *stmt) {
    if (sqlite3_column_type(stmt, 0) != SQLITE_INTEGER ||
        sqlite3_column_type(stmt, 7) != SQLITE_INTEGER) return NULL;
    json_t *meta = json_pack("{s:I,s:I}", "number", (json_int_t)sqlite3_column_int64(stmt, 0),
                             "user_turns", (json_int_t)sqlite3_column_int64(stmt, 7));
    if (!meta || !add_meta_labels(stmt, meta)) goto invalid;
    size_t len;
    const char *name = column_text(stmt, 8, SESSION_MAX_NAME, &len);
    if (json_object_set_new(meta, "name", json_string(name && session_name_valid(name, len) ? name : "")))
        goto invalid;
    return meta;
invalid:
    json_decref(meta);
    return NULL;
}

static bool bind_row(sqlite3_stmt *stmt, sqlite3_int64 id) {
    return sqlite3_reset(stmt) == SQLITE_OK && sqlite3_bind_int64(stmt, 1, id) == SQLITE_OK;
}

/* Go's StripEmbeddedFileText markers, applied only to Go inspection copies.
 * Take the earliest marker so a marker inside a file cannot extend the view. */
static const char *inspect_attachment_start(const char *text) {
    static const char *const markers[] = {
        "\n\nThe following user-provided file attachments are embedded below:",
        "--- BEGIN USER-PROVIDED FILE:",
        "\n\n---\n**Attached files:**",
    };
    const char *first = NULL;
    for (size_t i = 0; i < sizeof(markers) / sizeof(*markers); i++) {
        const char *p = strstr(text, markers[i]);
        if (p && (!first || p < first)) first = p;
    }
    return first;
}

/* Unicode White_Space, as used by Go strings.TrimSpace and ask_input_is_blank. */
static size_t inspect_space_width(const char *text) {
    static const char *const spaces[] = {
        "\xc2\x85", "\xc2\xa0", "\xe1\x9a\x80", "\xe2\x80\xa8", "\xe2\x80\xa9",
        "\xe2\x80\xaf", "\xe2\x81\x9f", "\xe3\x80\x80",
    };
    if (*text && strchr(" \t\n\r\v\f", *text)) return 1;
    const unsigned char *b = (const unsigned char *)text;
    if (b[0] == 0xe2 && b[1] == 0x80 && b[2] >= 0x80 && b[2] <= 0x8a) return 3;
    for (size_t i = 0; i < sizeof(spaces) / sizeof(*spaces); i++) {
        size_t n = strlen(spaces[i]);
        if (!strncmp(text, spaces[i], n)) return n;
    }
    return 0;
}

/* Match a trailing label emitted by explicitAttachmentParts (Go %q). The
 * names are not needed. Only a display override with a typed media part is
 * eligible, and at most one label per attached medium can be removed. */
static const char *inspect_media_label(const char *text, const char *end) {
    static const char audio[] = "\n\n[Audio attachment: \"";
    static const char video[] = "\n\n[Video attachment: \"";
    if ((size_t)(end - text) < sizeof(audio) + 1 || end[-1] != ']' || end[-2] != '"') return NULL;
    const char *start = end - 2;
    while (start > text && !(start[-1] == '\n' && *start == '\n')) start--;
    if (start == text) return NULL;
    start--;
    size_t len = (size_t)(end - start);
    size_t head = sizeof(audio) - 1;
    if (len < head + 2 || (memcmp(start, audio, head) && memcmp(start, video, head))) return NULL;
    for (const char *p = start + head; p < end - 2; p++) {
        if (*p == '"' || (*p == '\\' && ++p == end - 2)) return NULL;
    }
    return start;
}

static void inspect_strip_attachments(const char **text, size_t *len, sqlite3_int64 media) {
    const char *end = *text + *len;
    while (media-- > 0) {
        const char *label = inspect_media_label(*text, end);
        if (!label) break;
        end = label;
    }
    const char *embedded = inspect_attachment_start(*text);
    if (embedded && embedded < end) end = embedded;
    if (end == *text + *len) return;
    size_t width;
    while (*text < end && (width = inspect_space_width(*text))) *text += width;
    const char *last = *text;
    for (const char *p = *text; p < end;) {
        width = inspect_space_width(p);
        if (width) p += width;
        else last = ++p;
    }
    *len = (size_t)(last - *text);
}

static const char *inspect_user_text(sqlite3_stmt *parts, size_t *len, bool *needs_visible) {
    const char *text = column_text(parts, 1, SIZE_MAX, len);
    if (text) {
        size_t raw = *len;
        inspect_strip_attachments(&text, len, sqlite3_column_int64(parts, 3));
        if (*len > TEXT_MAX) return NULL;
        /* The pair projection caps raw text; oversized attachment rows can
         * only use the sanitized, inspection-only representation. */
        if (raw > TEXT_MAX && needs_visible) *needs_visible = true;
    }
    return text;
}

/* Redact the joined user message before applying the smaller preview budget.
 * Do not otherwise truncate or normalize it before Blood-side redaction. */
static json_t *inspect_preview(sqlite3_stmt *parts, sqlite3_int64 id) {
    if (!bind_row(parts, id)) return NULL;
    int rc = sqlite3_step(parts);
    if (rc == SQLITE_DONE) return json_string("");
    if (rc != SQLITE_ROW) return NULL;
    size_t len = 0;
    const char *text = inspect_user_text(parts, &len, NULL);
    json_t *preview = text ? json_stringn(text, len) : json_string("");
    if (sqlite3_step(parts) == SQLITE_DONE) return preview;
    json_decref(preview);
    return NULL;
}

static json_t *inspect_list(sqlite3 *db, json_t *in, size_t budget, const char **err) {
    static const char sql[] = "SELECT " INSPECT_META ","
        "(SELECT m.id FROM main.messages m WHERE " INSPECT_SESSION_ID " AND " INSPECT_USER
        " ORDER BY m.sequence,m.id LIMIT 1) FROM main.sessions s WHERE " INSPECT_ELIGIBLE
        "AND (?1='' OR " INSPECT_PROVIDER " COLLATE BINARY=?1) "
        "AND (?2='' OR " INSPECT_MODE " COLLATE BINARY=?2) ORDER BY 7 DESC,s.number DESC LIMIT ?3";
    sqlite3_stmt *stmt = NULL, *parts = NULL;
    json_t *rows = NULL, *result = NULL;
    json_int_t limit = json_integer_value(json_object_get(in, "limit"));
    const char *provider = input_string(in, "provider", 256), *mode = input_string(in, "mode", 4);
    if (limit < 1 || limit > 100 || !provider || !mode || budget < 2 ||
        (*mode && strcmp(mode, "ask") && strcmp(mode, "chat") && strcmp(mode, "exec")) ||
        sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_text(stmt, 1, provider) != SQLITE_OK || bind_text(stmt, 2, mode) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 3, (int)limit) != SQLITE_OK ||
        sqlite3_prepare_v2(db, inspect_parts_sql, -1, &parts, NULL) != SQLITE_OK) goto done;
    budget -= 2;
    /* Reserve an equal wire share for every requested row, including its
     * separator. Drop an over-budget optional preview whole: clipping raw
     * text here could hide credential markers from Blood's redactor. */
    size_t row_budget = budget / (size_t)limit;
    rows = json_array();
    if (!rows) goto done;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        json_t *meta = inspect_meta(stmt);
        int kind = sqlite3_column_type(stmt, 9);
        json_t *preview = kind == SQLITE_NULL ? json_string("") : kind == SQLITE_INTEGER
            ? inspect_preview(parts, sqlite3_column_int64(stmt, 9)) : NULL;
        json_t *hit = meta && preview ? json_pack("{s:O,s:O}", "session", meta, "snippet", preview) : NULL;
        json_decref(meta);
        json_decref(preview);
        if (hit) {
            size_t bytes = json_dumpb(hit, NULL, 0, JSON_COMPACT);
            if (!bytes || (bytes >= row_budget && json_object_set_new(hit, "snippet", json_string("")))) {
                json_decref(hit);
                goto done;
            }
        }
        if (!append_bounded(rows, hit, &budget, err)) goto done;
    }
    if (rc == SQLITE_DONE) { result = rows; rows = NULL; }
done:
    sqlite3_finalize(parts);
    sqlite3_finalize(stmt);
    json_decref(rows);
    return result;
}

/* Show-only columns appended after INSPECT_META; the list projection is unchanged. */
enum {
    INSPECT_SHOW_STATUS = 9,
    INSPECT_SHOW_INPUT_TOKENS = 10,
    INSPECT_SHOW_OUTPUT_TOKENS = 11,
};

typedef struct {
    int status;
    sqlite3_int64 input_tokens;
    sqlite3_int64 output_tokens;
} inspect_show_fields;

static sqlite3_int64 inspect_token_total(sqlite3_stmt *stmt, int col) {
    if (sqlite3_column_type(stmt, col) != SQLITE_INTEGER) return -1;
    return sqlite3_column_int64(stmt, col);
}

static bool add_token_total(json_t *meta, const char *key, sqlite3_int64 total) {
    return total < 0 || json_object_set_new(meta, key, json_integer((json_int_t)total)) == 0;
}

static bool inspect_find(sqlite3 *db, const char *sql, const char *selector, sqlite3_int64 number,
                         json_t **meta, inspect_show_fields *fields, const char **err) {
    sqlite3_stmt *stmt = NULL;
    bool ok = false;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        (number ? sqlite3_bind_int64(stmt, 1, number) : bind_text(stmt, 1, selector)) != SQLITE_OK)
        goto done;
    int rc = sqlite3_step(stmt);
    if (rc == SQLITE_ROW) {
        *meta = inspect_meta(stmt);
        fields->status = sqlite3_column_int(stmt, INSPECT_SHOW_STATUS);
        fields->input_tokens = inspect_token_total(stmt, INSPECT_SHOW_INPUT_TOKENS);
        fields->output_tokens = inspect_token_total(stmt, INSPECT_SHOW_OUTPUT_TOKENS);
        rc = sqlite3_step(stmt);
        if (rc == SQLITE_ROW) *err = SESSION_ERR_AMBIGUOUS;
        if (!*meta) goto done;
    }
    ok = rc == SQLITE_DONE;
done:
    sqlite3_finalize(stmt);
    return ok;
}

static json_t *row_turn_checked(sqlite3_stmt *stmt, size_t expected, bool *unsupported) {
    if (sqlite3_column_type(stmt, 0) != SQLITE_INTEGER ||
        sqlite3_column_int64(stmt, 0) != (sqlite3_int64)expected) return NULL;
    const char *model = column_text(stmt, 1, 256, NULL);
    const char *user = column_text(stmt, 2, TEXT_MAX, NULL);
    const char *assistant = column_text(stmt, 3, TEXT_MAX, NULL);
    if (!model || !user || !assistant) return NULL;
    json_t *tools = row_tools_checked(stmt, unsupported);
    if (!tools) return NULL;
    json_t *turn = json_pack("{s:I,s:s,s:s,s:s,s:O}", "seq", (json_int_t)expected,
                             "model", model, "user_text", user, "assistant_text", assistant,
                             "tools", tools);
    json_decref(tools);
    return turn;
}

static json_t *read_show(sqlite3 *db, json_t *in, size_t budget, const char **err, bool named,
                          bool recovery) {
    const char *selector = input_string(in, "selector", 512);
    sqlite3_stmt *stmt = NULL, *names = NULL;
    json_t *meta = NULL, *turns = NULL, *detail = NULL, *result = NULL;
    if (!selector || (!*selector && !recovery)) goto done;
    sqlite3_int64 number = positive_number(selector);
    if (!*selector) {
        if (find_meta(db, "SELECT " META " FROM blood_sessions s WHERE " CAN_RESUME
                      " ORDER BY s.updated_at DESC,s.number DESC LIMIT 1", NULL, 0, &meta, err)) goto done;
    } else {
        if (number && find_meta(db, recovery ?
                "SELECT " META " FROM blood_sessions s WHERE s.number=?1 AND " CAN_RESUME :
                "SELECT " META " FROM blood_sessions s WHERE s.number=?1 AND " HAS_CHAT,
                selector, number, &meta, err)) goto done;
        if (!meta && find_meta(db, recovery ?
                "SELECT " META " FROM blood_sessions s WHERE s.id=?1 AND " CAN_RESUME :
                "SELECT " META " FROM blood_sessions s WHERE s.id=?1 AND " HAS_CHAT,
                selector, 0, &meta, err)) goto done;
        if (!meta && find_meta(db, recovery ?
                "SELECT " META " FROM blood_sessions s WHERE substr(s.id,1,length(?1))=?1 AND " CAN_RESUME " LIMIT 2" :
                "SELECT " META " FROM blood_sessions s WHERE substr(s.id,1,length(?1))=?1 AND " HAS_CHAT " LIMIT 2",
                selector, 0, &meta, err)) goto done;
    }
    if (!meta) {
        *err = SESSION_ERR_NOT_FOUND;
        goto done;
    }
    json_int_t count = json_integer_value(json_object_get(meta, "user_turns"));
    if (count > SHOW_MAX_TURNS) {
        *err = SESSION_ERR_TOO_LARGE;
        goto done;
    }
    if (!prepare_names(db, named, &names) || !add_name(names, meta)) goto done;
    turns = json_array();
    if (!turns) goto done;
    detail = json_pack("{s:O,s:O}", "session", meta, "turns", turns);
    if (!detail) goto done;
    size_t base = json_dumpb(detail, NULL, 0, JSON_COMPACT);
    if (!base) goto done;
    if (base > budget) {
        *err = SESSION_ERR_TOO_LARGE;
        goto done;
    }
    budget -= base;
    number = json_integer_value(json_object_get(meta, "number"));
    static const char turn_sql[] =
        "SELECT seq,model,user_text,assistant_text,tools_json FROM blood_turns "
        "WHERE session_number=?1 ORDER BY seq ASC LIMIT ?2";
    if (sqlite3_prepare_v2(db, turn_sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 1, number) != SQLITE_OK ||
        sqlite3_bind_int(stmt, 2, SHOW_MAX_TURNS) != SQLITE_OK) goto done;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (!append_bounded(turns, row_turn_checked(stmt, json_array_size(turns) + 1, NULL), &budget, err))
            goto done;
    }
    if (rc == SQLITE_DONE && json_array_size(turns) == (size_t)count) {
        result = detail;
        detail = NULL;
    }
done:
    sqlite3_finalize(names);
    sqlite3_finalize(stmt);
    json_decref(meta);
    json_decref(turns);
    json_decref(detail);
    return result;
}

json_t *session_read(sqlite3 *db, const char *op, json_t *in, size_t budget, const char **err,
                     bool named) {
    *err = SESSION_ERR_UNAVAILABLE;
    if (!strcmp(op, "list")) return read_hits(db, false, in, budget, err, named);
    if (!strcmp(op, "search")) return read_hits(db, true, in, budget, err, named);
    if (!strcmp(op, "show")) return read_show(db, in, budget, err, named, false);
    if (!strcmp(op, "continuity_show")) return read_show(db, in, budget, err, named, true);
    return NULL;
}

/* Enforce the selected-message limit before any legacy group_concat. When
 * there is no output array, the scan only validates order and fragment sizes. */
static bool inspect_fragments(sqlite3_stmt *stmt, sqlite3_int64 id, const char *role, json_t *fragments,
                              bool *needs_visible) {
    static const char identifier[] = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789_";
    if (!bind_row(stmt, id)) return false;
    int rc;
    if (!strcmp(role, "user")) {
        rc = sqlite3_step(stmt);
        if (rc == SQLITE_DONE) return true;
        if (rc != SQLITE_ROW) return false;
        size_t len = 0;
        const char *text = inspect_user_text(stmt, &len, needs_visible);
        if (!text || (len && fragments && json_array_append_new(fragments,
            json_pack("{s:s,s:s%}", "kind", "text", "text", text, len)))) return false;
        return sqlite3_step(stmt) == SQLITE_DONE;
    }
    size_t text_bytes = 0, markers = 0;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        const char *kind = column_text(stmt, 0, 11, NULL);
        if (!kind) return false;
        bool is_text = !strcmp(kind, "text");
        size_t len = 0;
        const char *text = column_text(stmt, 1, is_text ? TEXT_MAX : 64, &len);
        if (is_text) {
            if (!text) return false;
            if (!len) continue;
            if (len + (text_bytes != 0) > TEXT_MAX - text_bytes) return false;
            text_bytes += len + (text_bytes != 0);
        } else {
            if (++markers > 64) return false;
            if (!text || strspn(text, identifier) != len) text = "";
        }
        if (fragments && json_array_append_new(fragments, json_pack("{s:s,s:s}", "kind", kind, "text", text)))
            return false;
    }
    if (rc != SQLITE_DONE) return false;
    return strcmp(role, "tool") || markers || !fragments ||
        json_array_append_new(fragments, json_pack("{s:s,s:s}", "kind", "tool_result", "text", "")) == 0;
}

static bool inspect_rows(sqlite3 *db, const char *id, json_t *messages, size_t budget,
                          bool *needs_visible, const char **err) {
    static const char sql[] =
        "SELECT m.id,m.sequence,m.turn_index,CASE WHEN coalesce(m.compaction_tail,0)=0 AND "
        "m.role COLLATE BINARY IN ('user','assistant','tool') THEN m.role END,"
        "CASE WHEN coalesce(m.compaction_tail,0)=0 THEN CASE m.role COLLATE BINARY "
        "WHEN 'user' THEN NOT " INSPECT_USER_VISIBLE " WHEN 'assistant' THEN " INSPECT_ASSISTANT_ACK " END END,"
        "CASE m.role COLLATE BINARY WHEN 'user' THEN " INSPECT_COMPACTION_SUMMARY " END,"
        "CASE m.role COLLATE BINARY WHEN 'assistant' THEN " INSPECT_COMPACTION_ACK " END "
        "FROM main.messages m WHERE m.session_id COLLATE BINARY=?1 ORDER BY m.sequence LIMIT ?2";
    sqlite3_stmt *stmt = NULL, *parts = NULL;
    bool ok = false;
    if (sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_text(stmt, 1, id) != SQLITE_OK || sqlite3_bind_int(stmt, 2, SHOW_MAX_TURNS + 1) != SQLITE_OK ||
        sqlite3_prepare_v2(db, inspect_parts_sql, -1, &parts, NULL) != SQLITE_OK) goto done;
    sqlite3_int64 last = -1;
    size_t rows = 0;
    bool after_summary = false;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        if (++rows > SHOW_MAX_TURNS || sqlite3_column_type(stmt, 1) != SQLITE_INTEGER) goto done;
        sqlite3_int64 sequence = sqlite3_column_int64(stmt, 1);
        if (sequence <= last) goto done;
        last = sequence;
        /* Legacy stores may not have marked the acknowledgement as a tail.
         * Match only the row immediately after a summary, without backfill. */
        bool compaction_ack = after_summary && sqlite3_column_int(stmt, 6);
        after_summary = sqlite3_column_int(stmt, 5) != 0;
        if (sqlite3_column_int(stmt, 4) || compaction_ack) {
            if (needs_visible) *needs_visible = true;
            continue;
        }
        if (sqlite3_column_type(stmt, 3) == SQLITE_NULL) continue;
        sqlite3_int64 turn = sqlite3_column_int64(stmt, 2);
        const char *role = column_text(stmt, 3, 9, NULL);
        if (!role || sqlite3_column_type(stmt, 0) != SQLITE_INTEGER ||
            sqlite3_column_type(stmt, 2) != SQLITE_INTEGER || turn < 0) goto done;
        json_t *fragments = messages ? json_array() : NULL;
        if ((messages && !fragments) ||
            !inspect_fragments(parts, sqlite3_column_int64(stmt, 0), role, fragments, needs_visible)) {
            json_decref(fragments);
            goto done;
        }
        if (!fragments) continue;
        bool emit = json_array_size(fragments) || !strcmp(role, "user");
        json_t *row = emit ? json_pack("{s:I,s:I,s:s,s:O}", "sequence", (json_int_t)sequence,
            "turn_index", (json_int_t)turn, "role", role, "fragments", fragments) : NULL;
        json_decref(fragments);
        if (emit && !append_bounded(messages, row, &budget, err)) goto done;
    }
    ok = rc == SQLITE_DONE;
done:
    sqlite3_finalize(parts);
    sqlite3_finalize(stmt);
    return ok;
}

static bool blank_reply(const char *text) {
    size_t width;
    while ((width = inspect_space_width(text))) text += width;
    return !*text;
}

/* Tri-state: old client-valid detail, structurally unsupported, or failure. */
static int inspect_legacy(sqlite3 *db, json_t *meta, size_t budget, const char **err, json_t **out) {
    static const char sql[] = "SELECT seq,model,user_text,assistant_text,tools_json FROM temp.blood_turns "
        "WHERE session_number=?1 ORDER BY seq";
    json_int_t number = json_integer_value(json_object_get(meta, "number"));
    size_t count = (size_t)json_integer_value(json_object_get(meta, "user_turns"));
    if (!count) return 0;
    sqlite3_stmt *stmt = NULL;
    json_t *turns = NULL, *detail = NULL;
    int result = -1;
    if (db_projection_selected(db, number) ||
        sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        sqlite3_bind_int64(stmt, 1, number) != SQLITE_OK) goto done;
    int rc = sqlite3_step(stmt);
    if (rc == SQLITE_DONE) { result = 0; goto done; }
    if (rc != SQLITE_ROW) goto done;
    turns = json_array();
    if (!turns) goto done;
    detail = json_pack("{s:O,s:O}", "session", meta, "turns", turns);
    if (!detail) goto done;
    size_t base = json_dumpb(detail, NULL, 0, JSON_COMPACT);
    if (!base || base > budget) goto done;
    budget -= base;
    bool compatible = true;
    size_t seen = 0;
    do {
        const char *reply = column_text(stmt, 3, TEXT_MAX, NULL);
        if (!reply) goto done;
        if (blank_reply(reply)) compatible = false;
        if (++seen > count) goto done;
        bool unsupported = false;
        json_t *turn = row_turn_checked(stmt, seen, &unsupported);
        if (unsupported) compatible = false;
        else if (!turn) goto done;
        if (!compatible) json_decref(turn);
        else {
            /* The strict pair projection is also used for replay and retains
             * raw text. Strip only this Go inspection copy before emission. */
            json_t *user = json_object_get(turn, "user_text");
            const char *text = json_string_value(user);
            size_t len = json_string_length(user);
            inspect_strip_attachments(&text, &len, 0);
            if (len != json_string_length(user) &&
                json_object_set_new(turn, "user_text", json_stringn(text, len))) {
                json_decref(turn);
                goto done;
            }
            if (!append_bounded(turns, turn, &budget, err)) goto done;
        }
    } while ((rc = sqlite3_step(stmt)) == SQLITE_ROW);
    if (rc != SQLITE_DONE || seen != count) goto done;
    result = 0;
    if (compatible) {
        *out = detail;
        detail = NULL;
        result = 1;
    }
done:
    sqlite3_finalize(stmt);
    json_decref(detail);
    json_decref(turns);
    return result;
}

static json_t *inspect_show(sqlite3 *db, json_t *in, size_t budget, const char **err) {
    const char *selector = input_string(in, "selector", 512);
    json_t *meta = NULL, *messages = NULL, *detail = NULL, *result = NULL;
    inspect_show_fields fields = {0, -1, -1};
    if (!selector || !*selector) goto done;
    sqlite3_int64 number = positive_number(selector);
    if (number && !inspect_find(db, INSPECT_FIND "s.number=?1 LIMIT 2", selector, number,
                                &meta, &fields, err)) goto done;
    if (!meta && !inspect_find(db, INSPECT_FIND "s.id COLLATE BINARY=?1 LIMIT 2", selector, 0,
                               &meta, &fields, err)) goto done;
    if (!meta && !inspect_find(db, INSPECT_FIND "substr(s.id,1,length(?1)) COLLATE BINARY=?1 LIMIT 2",
                               selector, 0, &meta, &fields, err)) goto done;
    if (!meta) { *err = SESSION_ERR_NOT_FOUND; goto done; }
    if (!add_token_total(meta, "input_tokens", fields.input_tokens) ||
        !add_token_total(meta, "output_tokens", fields.output_tokens)) goto done;
    const char *id = json_string_value(json_object_get(meta, "id"));
    if (fields.status <= 1) {
        bool needs_visible = false;
        if (!inspect_rows(db, id, NULL, 0, &needs_visible, err)) goto done;
        /* The pair projection cannot hide synthetic rows or cap only the
         * authored prefix of an oversized attachment row. */
        if (!needs_visible && inspect_legacy(db, meta, budget, err, &result) != 0) goto done;
    }
    static const char *const status_names[] = {"active", "complete", "error", "interrupted", "active"};
    messages = json_array();
    if (!messages) goto done;
    detail = json_pack("{s:O,s:s,s:O}", "session", meta, "status", status_names[fields.status], "messages", messages);
    if (!detail) goto done;
    size_t base = json_dumpb(detail, NULL, 0, JSON_COMPACT);
    if (!base || base > budget || !inspect_rows(db, id, messages, budget - base, NULL, err)) goto done;
    result = detail;
    detail = NULL;
done:
    json_decref(meta);
    json_decref(messages);
    json_decref(detail);
    return result;
}

static json_t *inspect_search(sqlite3 *db, json_t *in, size_t budget, const char **err) {
    /* Search all visible user/assistant message text (and session titles/summaries)
     * across Go v87 sessions, including sessions with tool calls, reasoning, or compaction. */
    static const char sql[] =
        "SELECT " INSPECT_META ","
        "COALESCE(("
        "  SELECT m.text_content FROM main.messages m WHERE " INSPECT_SESSION_ID
        "    AND m.role COLLATE BINARY IN ('user','assistant')"
        "    AND COALESCE(m.compaction_tail,0)=0"
        "    AND m.sequence>=COALESCE(s.compaction_seq,0)"
        "    AND " FIND_TEXT("COALESCE(m.text_content,'')") ">0"
        "  ORDER BY m.sequence DESC,m.id DESC LIMIT 1"
        "), COALESCE(NULLIF(s.name,''), NULLIF(s.summary,''), '')),"
        "COALESCE(("
        "  SELECT " FIND_TEXT("COALESCE(m.text_content,'')") " FROM main.messages m WHERE " INSPECT_SESSION_ID
        "    AND m.role COLLATE BINARY IN ('user','assistant')"
        "    AND COALESCE(m.compaction_tail,0)=0"
        "    AND m.sequence>=COALESCE(s.compaction_seq,0)"
        "    AND " FIND_TEXT("COALESCE(m.text_content,'')") ">0"
        "  ORDER BY m.sequence DESC,m.id DESC LIMIT 1"
        "), " FIND_TEXT("COALESCE(NULLIF(s.name,''), NULLIF(s.summary,''), '')") ") "
        "FROM main.sessions s WHERE " INSPECT_ELIGIBLE " AND s.parent_id IS NULL AND ("
        "  EXISTS(SELECT 1 FROM main.messages m WHERE " INSPECT_SESSION_ID
        "    AND m.role COLLATE BINARY IN ('user','assistant')"
        "    AND COALESCE(m.compaction_tail,0)=0"
        "    AND m.sequence>=COALESCE(s.compaction_seq,0)"
        "    AND " FIND_TEXT("COALESCE(m.text_content,'')") ">0)"
        "  OR " FIND_TEXT("COALESCE(s.name,'')") ">0"
        "  OR " FIND_TEXT("COALESCE(s.summary,'')") ">0"
        ") ORDER BY 7 DESC,s.number DESC LIMIT 20";
    sqlite3_stmt *stmt = NULL;
    json_t *rows = NULL, *result = NULL;
    const char *query = input_string(in, "query", 512);
    if (!query || !query[strspn(query, " \t\r\n\v\f")] || budget < 2 ||
        sqlite3_prepare_v2(db, sql, -1, &stmt, NULL) != SQLITE_OK ||
        bind_text(stmt, 1, query) != SQLITE_OK)
        goto done;
    budget -= 2;
    rows = json_array();
    if (!rows) goto done;
    int rc;
    while ((rc = sqlite3_step(stmt)) == SQLITE_ROW) {
        json_t *meta = inspect_meta(stmt);
        const char *text = (const char *)sqlite3_column_text(stmt, 9);
        size_t bytes = text ? (size_t)sqlite3_column_bytes(stmt, 9) : 0;
        sqlite3_int64 pos = sqlite3_column_int64(stmt, 10);
        if (pos < 1 || (size_t)(pos - 1) >= bytes) pos = 1;
        json_t *preview = (text && bytes) ? snippet(text, bytes, (size_t)(pos - 1)) : json_string("");
        json_t *hit = meta && preview ? json_pack("{s:O,s:O}", "session", meta, "snippet", preview) : NULL;
        json_decref(meta);
        json_decref(preview);
        if (!append_bounded(rows, hit, &budget, err)) goto done;
    }
    if (rc == SQLITE_DONE) { result = rows; rows = NULL; }
done:
    sqlite3_finalize(stmt);
    json_decref(rows);
    return result;
}

json_t *session_inspect_go(sqlite3 *db, const char *op, json_t *in, size_t budget, const char **err) {
    *err = SESSION_ERR_UNAVAILABLE;
    if (db_register_timestamp(db) ||
        sqlite3_create_function_v2(db, "blood_is_handover", 1,
                                  SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY, NULL,
                                   inspect_handover_sql, NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_create_function_v2(db, "blood_is_handover_ack", 1,
                                   SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY, NULL,
                                   inspect_handover_ack_sql, NULL, NULL, NULL) != SQLITE_OK ||
        sqlite3_create_function_v2(db, "blood_paste_excerpt", 2,
                                    SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_DIRECTONLY, NULL,
                                    inspect_paste_sql, NULL, NULL, NULL) != SQLITE_OK ||
        db_num(db, "SELECT CASE WHEN id=1 AND typeof(id)='integer' THEN version END FROM main.schema_version") != 87 ||
        /* Validate the inspection and compatibility columns without scanning any transcript. */
        db_exec(db, "SELECT s.status,m.turn_index,m.client_message_id,m.text_content,md.key,md.value FROM main.sessions s,"
                     "main.messages m,main.metadata md LIMIT 0")) return NULL;
    json_t *result = NULL;
    if (!strcmp(op, "inspect_list")) result = inspect_list(db, in, budget, err);
    if (!strcmp(op, "inspect_show")) result = inspect_show(db, in, budget, err);
    if (!strcmp(op, "inspect_search")) result = inspect_search(db, in, budget, err);
    if (!result && *err == SESSION_ERR_TOO_LARGE) *err = SESSION_ERR_UNAVAILABLE;
    return result;
}
