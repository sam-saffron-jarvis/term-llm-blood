#ifndef TERM_SWARM_NATIVE_H
#define TERM_SWARM_NATIVE_H

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

size_t sw_packet(bool ok, const void *data, size_t len, uint8_t *out, size_t cap);
size_t sw_error(const char *error, uint8_t *out, size_t cap);
size_t sw_manifest(const uint8_t *path, size_t len, uint8_t *out, size_t cap);
int sw_board_create(void);
size_t sw_board_post(int fd, uint64_t author, const uint8_t *message, size_t len,
                     uint8_t *out, size_t cap);
size_t sw_board_read(int fd, uint64_t after, uint8_t *out, size_t cap);
size_t sw_proc_begin(const char *root, int workspace, uint8_t *out, size_t cap);
size_t sw_proc_begin_build(const char *root, int workspace, const char *test, uint8_t *out, size_t cap);
size_t sw_proc_patch_build(unsigned slot, uint8_t *out, size_t cap);
size_t sw_proc_spawn(unsigned slot, const uint8_t *job, size_t len, int board_fd,
                     uint8_t *out, size_t cap);
size_t sw_proc_poll(unsigned slot, uint8_t *out, size_t cap);
void sw_proc_reap(void);
size_t sw_proc_stop(uint8_t *out, size_t cap);
bool sw_proc_child_check(bool *board_enabled);
const char *sw_proc_workspace_root(void);
bool sw_proc_root_match(const char *root);

#endif
