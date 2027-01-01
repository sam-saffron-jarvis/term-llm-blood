#ifndef _GNU_SOURCE
#define _GNU_SOURCE
#endif
#include "internal/llm/factory/provider.h"
#include <errno.h>
#include <fcntl.h>
#include <sys/stat.h>
#include <unistd.h>

static const char agent_definition[] = "---\n"
                                       "name: term-llm\n"
                                       "description: term-llm user interface and tools\n"
                                       "mainAgent: true\n"
                                       "subagent: false\n"
                                       "tools: []\n"
                                       "excludeDefaultComponents: false\n"
                                       "inheritCustomizations: false\n"
                                       "---\n";

static const int dir_flags = O_RDONLY | O_DIRECTORY | O_NOFOLLOW | O_CLOEXEC;

static int create_dir(int parent, const char *name) {
    if (mkdirat(parent, name, 0700) < 0)
        return -1;
    int fd = openat(parent, name, dir_flags);
    if (fd >= 0 && fchmod(fd, 0700) < 0) {
        close(fd);
        return -1;
    }
    return fd;
}

static int write_private(int dir, const char *name, const char *data, size_t len) {
    int fd = openat(dir, name, O_WRONLY | O_CREAT | O_EXCL | O_NOFOLLOW | O_CLOEXEC, 0600);
    if (fd < 0)
        return 0;
    int ok = fchmod(fd, 0600) == 0;
    while (ok && len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR)
            continue;
        if (n <= 0) {
            ok = 0;
            break;
        }
        data += n;
        len -= (size_t)n;
    }
    if (close(fd) < 0)
        ok = 0;
    return ok;
}

static json_t *mcp_config(const char *url, const char *bearer) {
    if (!url || !*url)
        return json_pack("{s:{}}", "mcpServers");
    if (!bearer || !*bearer)
        return NULL;
    json_t *authorization = json_sprintf("Bearer %s", bearer);
    if (!authorization)
        return NULL;
    json_t *config = json_pack("{s:{s:{s:s,s:{s:O},s:i}}}", "mcpServers", "term-llm", "serverUrl", url,
                               "headers", "Authorization", authorization, "timeoutSeconds", 86400);
    json_decref(authorization);
    return config;
}

/* Root is freshly created by the caller, who removes it even on failure. */
int acp_profile(const char *root, const char *url, const char *bearer) {
    if (!root || !*root)
        return 0;
    int base = open(root, dir_flags);
    if (base < 0)
        return 0;
    struct stat info;
    int profile = -1, config = -1, agents = -1, ok = 0;
    char *data = NULL;
    if (fstat(base, &info) < 0 || info.st_uid != geteuid() || (info.st_mode & 07777) != 0700)
        goto done;
    json_t *mcp = mcp_config(url, bearer);
    if (!mcp)
        goto done;
    data = json_dumps(mcp, JSON_COMPACT);
    json_decref(mcp);
    if (!data || (profile = create_dir(base, "profile")) < 0 ||
        (config = create_dir(profile, "config")) < 0 || (agents = create_dir(config, "agents")) < 0)
        goto done;
    ok = write_private(agents, "term-llm.md", agent_definition, sizeof(agent_definition) - 1) &&
         write_private(config, "mcp_config.json", data, strlen(data));
done:
    if (agents >= 0)
        close(agents);
    if (config >= 0)
        close(config);
    if (profile >= 0)
        close(profile);
    close(base);
    free(data);
    return ok;
}
