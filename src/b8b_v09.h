#pragma once

#include <sqlite3.h>

/* Run on the private copy inside the dispatcher's migration transaction. */
int b8b_proxy_v09(sqlite3 *db);
int b8b_proxy_v11(sqlite3 *db);
