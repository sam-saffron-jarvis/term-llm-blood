#include "internal/sqliteutil/store.h"

int db_jobs_view(sqlite3 *db) {
    /* Patch only top-level nulls so nulls inside stored configs are preserved. */
    return db_exec(
        db, "CREATE TEMP VIEW IF NOT EXISTS jobs(rowid,id,doc,due) AS "
            "WITH job_rows AS ("
            " SELECT rowid,id,enabled,runner_type,runner_config,trigger_type,trigger_config,"
            " name,schedule_timezone,concurrency_policy,max_concurrent_runs,retry_policy,"
            " timeout_seconds,misfire_policy,labels,db_timestamp(next_run_at) AS next_at,"
            " db_timestamp(created_at) AS created,db_timestamp(updated_at) AS updated"
            " FROM main.jobs_v2"
            "), projected AS ("
            " SELECT rowid,id,json_object("
            " 'id',id,'name',name,'enabled',json(CASE WHEN enabled THEN 'true' ELSE 'false' END),"
            " 'runner_type',runner_type,'runner_config',json(runner_config),"
            " 'trigger_type',trigger_type,'trigger_config',json(trigger_config),"
            " 'schedule_timezone',schedule_timezone,'concurrency_policy',concurrency_policy,"
            " 'max_concurrent_runs',max_concurrent_runs,'retry_policy',json(retry_policy),"
            " 'timeout_seconds',timeout_seconds,'misfire_policy',misfire_policy,"
            " 'labels',json(labels),'next_run_at',next_at,'created_at',created,'updated_at',updated"
            " ) AS doc, CASE WHEN enabled THEN coalesce(unixepoch(substr(next_at,1,19)),0)"
            " ELSE 0 END AS due FROM job_rows"
            ") SELECT rowid,id,json_patch(doc,(SELECT json_group_object(key,NULL)"
            " FROM json_each(projected.doc) WHERE type='null' AND key IN"
            " ('schedule_timezone','retry_policy','labels','next_run_at'))),due FROM projected");
}
