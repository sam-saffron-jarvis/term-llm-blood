#include "internal/app/serve/jobs/jobs.h"

static int read_digits(const char **input, int count) {
    int value = 0;
    while (count--) {
        char digit = **input;
        if (digit < '0' || digit > '9')
            return -1;
        value = value * 10 + digit - '0';
        ++*input;
    }
    return value;
}

static int leap_year(int year) { return year % 4 == 0 && (year % 100 != 0 || year % 400 == 0); }

static int days_before_year(int year) {
    /* Count Gregorian leap years in [0, year). */
    return year * 365 + (year + 3) / 4 - (year + 99) / 100 + (year + 399) / 400;
}

int js_once(const char *iso, time_t *result) {
    static const int month_days[] = {31, 28, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31};
    if (!iso || !result)
        return -1;

    int year = read_digits(&iso, 4);
    if (year < 0 || *iso++ != '-')
        return -1;
    int month = read_digits(&iso, 2);
    if (month < 1 || month > 12 || *iso++ != '-')
        return -1;
    int leap = leap_year(year);
    int day = read_digits(&iso, 2);
    if (day < 1 || day > month_days[month - 1] + (month == 2 && leap) || *iso++ != 'T')
        return -1;
    int hour = read_digits(&iso, 2);
    if (hour < 0 || hour > 23 || *iso++ != ':')
        return -1;
    int minute = read_digits(&iso, 2);
    if (minute < 0 || minute > 59 || *iso++ != ':')
        return -1;
    int second = read_digits(&iso, 2);
    if (second < 0 || second > 59)
        return -1;

    if (*iso == '.') {
        ++iso;
        if (*iso < '0' || *iso > '9')
            return -1;
        do {
            ++iso;
        } while (*iso >= '0' && *iso <= '9');
    }

    int offset = 0;
    if (*iso == 'Z') {
        ++iso;
    } else if (*iso == '+' || *iso == '-') {
        int sign = *iso++ == '+' ? 1 : -1;
        int offset_hour = read_digits(&iso, 2);
        if (offset_hour < 0 || offset_hour > 23 || *iso++ != ':')
            return -1;
        int offset_minute = read_digits(&iso, 2);
        if (offset_minute < 0 || offset_minute > 59)
            return -1;
        offset = sign * (offset_hour * 3600 + offset_minute * 60);
    } else {
        return -1;
    }
    if (*iso != '\0')
        return -1;

    int64_t days = days_before_year(year) - days_before_year(1970) + day - 1;
    for (int i = 0; i < month - 1; ++i)
        days += month_days[i] + (i == 1 && leap);
    int64_t utc = days * 86400 + hour * 3600 + minute * 60 + second - offset;
    if ((time_t)-1 > (time_t)0 && utc < 0)
        return -1;
    time_t converted = (time_t)utc;
    if ((int64_t)converted != utc)
        return -1;
    *result = converted;
    return 0;
}
