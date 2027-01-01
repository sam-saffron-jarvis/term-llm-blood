#include "internal/sqliteutil/store.h"

static int time_digits(const char **p, int n, int *value) {
    int v = 0;
    while (n--) {
        char c = **p;
        if (c < '0' || c > '9')
            return 0;
        v = 10 * v + c - '0';
        ++*p;
    }
    *value = v;
    return 1;
}

static int time_month_days(int year, int month) {
    static const int days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    return days[month - 1] + (month == 2 && year % 4 == 0 && (year % 100 != 0 || year % 400 == 0));
}

static void time_sql(sqlite3_context *ctx, int argc, sqlite3_value **argv) {
    (void)argc;
    if (sqlite3_value_type(argv[0]) != SQLITE_TEXT)
        return;
    const char *p = (const char *)sqlite3_value_text(argv[0]);
    if (!p) {
        sqlite3_result_error_nomem(ctx);
        return;
    }
    if (memchr(p, '\0', (size_t)sqlite3_value_bytes(argv[0])))
        return;

    int year, month, day, hour = 0, minute = 0, second = 0, offset = 0;
    const char *fraction = "";
    int digits = 0;
    if (!time_digits(&p, 4, &year) || *p++ != '-' || !time_digits(&p, 2, &month) || *p++ != '-' ||
        !time_digits(&p, 2, &day) || month < 1 || month > 12 || day < 1 ||
        day > time_month_days(year, month))
        return;

    if (*p) {
        if (*p == 'T' || *p == 't') {
            if (!*++p)
                return;
        } else if (*p == ' ') {
            while (*p == ' ')
                ++p;
        } else {
            return;
        }
        if (*p) {
            if (!time_digits(&p, 2, &hour) || *p++ != ':' || !time_digits(&p, 2, &minute) || hour > 23 ||
                minute > 59)
                return;
            if (*p == ':') {
                ++p;
                if (!time_digits(&p, 2, &second) || second > 59)
                    return;
                if (*p == '.') {
                    fraction = ++p;
                    p += strspn(p, "0123456789");
                    digits = (int)(p - fraction);
                    if (!digits)
                        return;
                }
            }
            int spaced = *p == ' ';
            while (*p == ' ')
                ++p;
            if (*p == 'Z' || *p == 'z') {
                ++p;
            } else if (*p == '+' || *p == '-') {
                int sign = *p++ == '+' ? 1 : -1;
                int hours, minutes;
                if (!time_digits(&p, 2, &hours))
                    return;
                int colon = *p == ':';
                if (colon)
                    ++p;
                if (!time_digits(&p, 2, &minutes) || hours > 23 || minutes > 59)
                    return;
                offset = sign * (hours * 60 + minutes);
                // Go may append a zone name; the numeric offset is authoritative.
                if (spaced && !colon && *p == ' ') {
                    while (*p == ' ')
                        ++p;
                    p += strspn(p, "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+-");
                    if (!strncmp(p, " m=", 3) && (p[3] == '+' || p[3] == '-')) {
                        p += 4;
                        p += strspn(p, "0123456789.");
                    }
                }
            }
            while (*p == ' ')
                ++p;
            if (*p)
                return;
        }
    }

    // Offsets are under 24 hours, so at most one calendar day changes.
    int utc_minute = hour * 60 + minute - offset;
    if (utc_minute < 0) {
        utc_minute += 1440;
        if (--day == 0) {
            if (--month == 0) {
                month = 12;
                --year;
            }
            day = time_month_days(year, month);
        }
    } else if (utc_minute >= 1440) {
        utc_minute -= 1440;
        if (++day > time_month_days(year, month)) {
            day = 1;
            if (++month == 13) {
                month = 1;
                ++year;
            }
        }
    }
    if (year < 0 || year > 9999)
        return;

    char *out =
        sqlite3_mprintf("%04d-%02d-%02dT%02d:%02d:%02d%s%.*sZ", year, month, day, utc_minute / 60,
                        utc_minute % 60, second, digits ? "." : "", digits, fraction);
    if (!out)
        sqlite3_result_error_nomem(ctx);
    else
        sqlite3_result_text(ctx, out, -1, sqlite3_free);
}

int db_register_timestamp(sqlite3 *db) {
    int rc = sqlite3_create_function_v2(db, "db_timestamp", 1,
                                        SQLITE_UTF8 | SQLITE_DETERMINISTIC | SQLITE_INNOCUOUS, NULL,
                                        time_sql, NULL, NULL, NULL);
    return rc == SQLITE_OK ? 0 : -1;
}
