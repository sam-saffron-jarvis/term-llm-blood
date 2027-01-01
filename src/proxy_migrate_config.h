#pragma once

#include <sqlite3.h>

/* Run on the private copy inside the dispatcher's migration transaction. */
int proxy_migrate_config_v9(sqlite3 *db);
int proxy_migrate_config_v11(sqlite3 *db);
