#pragma once

#include <jansson.h>
#include <stdbool.h>
#include <stddef.h>

/* Strict project-relative proper subdirectory. On success the caller owns
 * the O_PATH fd and absolute name; both describe the consent-time identity. */
int workspace_pin(const char *relative, char **absolute, const char **err);
/* Borrow original absolute name of a live descriptor from workspace_read_open only. */
const char *workspace_read_root(int fd);
/* The launch context supplies an immutable original root; only these three
 * tools are implemented. A caller must enforce its own per-worker ceiling. */
json_t *workspace_tool_definition(const char *name);
char *workspace_tool(int fd, const char *name, json_t *args, const char **err);

/* Reused by a native builder bound to its own trusted workspace identity. */
bool workspace_relative(const char *path, bool dot);
bool workspace_tool_validate(const char *name, json_t *args, const char **err);
char *workspace_tool_at(int fd, const char *root, const char *name, json_t *args, const char **err);

/* Shared native loading and formatting. The caller owns fd and returned text. */
char *workspace_read_fd(int fd, size_t limit, size_t *len, const char **err);
char *workspace_read_lines(int fd, json_t *args, const char **err);
char *workspace_read_text(const char *bytes, size_t len, const char **err);
