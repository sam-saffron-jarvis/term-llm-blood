#include "internal/app/proxy/shard/shard.h"

#include <stdlib.h>

int proxy_shard_count(void) {
    const char *value = getenv("TERM_PROXY_SHARDS");
    if (!value)
        return 1;
    if (!value[0] || value[1])
        return 0;

    switch (value[0]) {
    case '1':
    case '2':
    case '4':
    case '8':
        return value[0] - '0';
    default:
        return 0;
    }
}
