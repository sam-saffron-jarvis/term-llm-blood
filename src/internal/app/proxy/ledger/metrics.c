#include "internal/app/proxy/ledger/writer.h"

#include <inttypes.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

/* Called once at shutdown, after the writer has stopped. */
void proxy_writer_report(ProxyWriterStats *s) {
    const char *bench = getenv("TERM_PROXY_BENCH");
    if (bench == NULL || strcmp(bench, "1") != 0)
        return;

    fprintf(stderr,
            "P28:{\"ops\":%" PRIu64 ",\"tx\":%" PRIu64 ",\"max_batch\":%" PRIu64
            ",\"batches\":%" PRIu64 ",\"failed\":%" PRIu64 ",\"peak\":%" PRIu64 "}\n",
            s->ops, s->tx, s->max_batch, s->batches, s->failed, s->peak);
}
