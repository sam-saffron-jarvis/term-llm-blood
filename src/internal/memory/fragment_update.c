#include "internal/memory/memory.h"

json_t *mm_update(Mem *m) {
    // Compare UTC seconds and padded fractions separately to retain nanosecond precision.
    static const char update_sql[] =
        "WITH times(old, now) AS ("
        " SELECT db_timestamp(updated_at), ?2 FROM memory_fragments WHERE rowid=?3"
        "), parts(os, ns, ofrac, nfrac) AS ("
        " SELECT substr(old,1,19), substr(now,1,19),"
        " CAST(substr(substr(old,21,max(0,length(old)-21))||'000000000',1,9) AS INTEGER),"
        " CAST(substr(substr(now,21,max(0,length(now)-21))||'000000000',1,9) AS INTEGER)"
        " FROM times"
        ") UPDATE memory_fragments SET content=?1, updated_at=("
        " SELECT CASE WHEN os IS NULL OR ns>os OR (ns=os AND nfrac>ofrac) THEN ?2"
        " WHEN ofrac=999999999 THEN strftime('%Y-%m-%dT%H:%M:%SZ',os,'+1 second')"
        " ELSE os||printf('.%09dZ',ofrac+1) END FROM parts"
        ") WHERE rowid=?3";

    json_t *row = mm_get(m);
    if (!row)
        return NULL;
    json_t *result = NULL;
    const char *path = mm_s(row, "path");
    json_t *content = json_object_get(row, "content");
    size_t len = strlen(m->content);
    if (!mm_safe(path) || strcmp(mm_s(row, "agent"), m->agent) || !json_is_string(content) ||
        (json_string_length(content) == len &&
         !memcmp(json_string_value(content), m->content, len)))
        goto done;

    long long rowid = json_integer_value(json_object_get(row, "rowid"));
    if (mm_run(m,
               "INSERT INTO memory_fts(memory_fts,rowid,id,agent,path,content)"
               " SELECT 'delete',rowid,id,agent,path,content FROM memory_fragments WHERE rowid=?1",
               "l", rowid) ||
        mm_run(m, update_sql, "ssl", m->content, m->now, rowid) ||
        mm_run(m, "DELETE FROM memory_embeddings WHERE fragment_id=?1", "s", mm_s(row, "id")) ||
        mm_run(m,
               "INSERT INTO memory_fts(rowid,id,agent,path,content)"
               " SELECT rowid,id,agent,path,content FROM memory_fragments WHERE rowid=?1",
               "l", rowid))
        goto done;

    // Updating content does not change the primary source or its attribution rows.
    result = json_pack("{s:b}", "ok", 1);
done:
    json_decref(row);
    return result;
}
