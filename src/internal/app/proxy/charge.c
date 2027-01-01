#ifndef _POSIX_C_SOURCE
#define _POSIX_C_SOURCE 200809L
#endif
#include "internal/app/proxy/ledger/writer.h"

#include <stdio.h>
#include <time.h>

char *proxy_charge_record(json_t *meta) {
    json_t *started = json_object_get(meta, "started");
    json_t *money = json_object_get(meta, "money");
    const char *caller = json_string_value(json_object_get(meta, "caller_id"));
    const char *name = json_string_value(json_object_get(meta, "caller_name"));
    const char *route = json_string_value(json_object_get(meta, "route"));
    if (!json_is_integer(started) || !caller || !money)
        return NULL;

    json_int_t ms = json_integer_value(started);
    if (ms < 0 || ms > 253402300799999LL)
        return NULL;
    time_t sec = (time_t)(ms / 1000);
    struct tm utc;
    char date[25];
    if ((json_int_t)sec != ms / 1000 || !gmtime_r(&sec, &utc) ||
        strftime(date, sizeof date, "%Y-%m-%dT%H:%M:%S", &utc) != 19 ||
        snprintf(date + 19, sizeof date - 19, ".%03dZ", (int)(ms % 1000)) != 5)
        return NULL;

    json_t *row = json_pack("{s:s,s:s,s:s,s:s,s:s,s:b,s:O}", "Started", date, "DeviceID", caller,
                            "Device", name ? name : "", "App", "", "Provider", route ? route : "",
                            "Paused", 0, "Money", money);
    if (!row)
        return NULL;
    json_t *usage = json_object_get(meta, "usage");
    char *wire = NULL;
    if (!usage || json_object_set(row, "usage", usage) == 0)
        wire = json_dumps(row, JSON_COMPACT);
    json_decref(row);
    return wire;
}
