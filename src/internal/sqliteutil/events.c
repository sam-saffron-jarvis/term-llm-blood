#include "internal/sqliteutil/store.h"

int db_events_view(sqlite3 *db) {
    // Keep n as the canonical insertion-order ID; js_list adds it to the response.
    // json_set preserves explicit JSON null, unlike json_patch.
    return db_exec(
        db, "CREATE TEMP VIEW events(n,run,doc) AS "
            "SELECT id,run_id,CASE WHEN json_valid(data) THEN json_set(doc,'$.data',json(data)) "
            "ELSE doc END FROM ("
            "SELECT id,run_id,data,json_patch("
            "json_object('run_id',run_id,'event_type',event_type,'created_at',db_timestamp(created_at)),"
            "CASE WHEN message IS NULL OR message='' THEN '{}' "
            "ELSE json_object('message',message) END) AS doc FROM main.job_run_events_v2);"
            // Trigger target names must be unqualified in SQLite. The canonical table assigns the ID.
            "CREATE TEMP TRIGGER db_events_insert INSTEAD OF INSERT ON temp.events BEGIN "
            "INSERT INTO job_run_events_v2(run_id,event_type,message,data,created_at) "
            "VALUES(NEW.run,json_extract(NEW.doc,'$.event_type'),"
            "json_extract(NEW.doc,'$.message'),NEW.doc -> '$.data',"
            "json_extract(NEW.doc,'$.created_at')); END;");
}
