#include "internal/app/proxy/shard/shard.h"

#include <stdio.h>
#include <stdlib.h>
#include <string.h>

void proxy_shard_report(Proxy *parts, int count) {
    const char *bench = getenv("TERM_PROXY_BENCH");
    if (bench == NULL || strcmp(bench, "1") != 0)
        return;

    fputs("P29:[", stderr);
    for (int i = 0; i < count; ++i)
        fprintf(stderr, "%s%llu", i == 0 ? "" : ",", parts[i].served);
    fputs("]\n", stderr);
}
