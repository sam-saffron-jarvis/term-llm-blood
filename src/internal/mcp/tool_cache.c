#include "internal/mcp/mcp.h"
#include <fcntl.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

// Go's mcp-tools-cache.json, beside mcp.json. Shell completion reads it, so
// that it never has to start a server. Saving is best effort.
void mp_cache_tools(const char *server, json_t *tools) {
    static const char leaf[] = "mcp-tools-cache.json";
    char *config = mp_path(), *slash = config ? strrchr(config, '/') : NULL, *path = NULL, *text = NULL;
    size_t dir = slash ? (size_t)(slash - config) + 1 : 0;
    json_t *cache = NULL, *rows = json_array(), *servers, *tool;
    if (!dir || !rows || !(path = malloc(dir + sizeof leaf))) goto done;
    memcpy(path, config, dir);
    memcpy(path + dir, leaf, sizeof leaf);
    size_t i;
    json_array_foreach(tools, i, tool) {
        json_t *schema = json_object_get(tool, "inputSchema"), *about = json_object_get(tool, "description");
        json_t *row = json_pack("{s:O,s:o,s:o}", "Name", json_object_get(tool, "name"),
                                "Description", json_is_string(about) ? json_incref(about) : json_string(""),
                                "Schema", json_is_object(schema) ? json_incref(schema) : json_null());
        if (!row || json_array_append_new(rows, row)) goto done;
    }
    cache = json_load_file(path, 0, NULL);
    servers = json_object_get(cache, "servers");
    if (!json_is_object(servers)) {
        json_decref(cache);
        cache = json_pack("{s:{}}", "servers");
        servers = json_object_get(cache, "servers");
    }
    if (!servers || json_object_set(servers, server, rows)) goto done;
    text = json_dumps(cache, JSON_COMPACT | JSON_SORT_KEYS);
    int fd = text ? open(path, O_WRONLY | O_CREAT | O_TRUNC | O_CLOEXEC, 0644) : -1;
    if (fd < 0) goto done;
    for (size_t at = 0, size = strlen(text); at < size;) {
        ssize_t n = write(fd, text + at, size - at);
        if (n <= 0) break;
        at += (size_t)n;
    }
    close(fd);
done:
    free(text);
    free(path);
    free(config);
    json_decref(rows);
    json_decref(cache);
}
