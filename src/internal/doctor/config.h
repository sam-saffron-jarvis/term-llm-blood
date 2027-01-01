#ifndef TERM_DOCTOR_CONFIG_H
#define TERM_DOCTOR_CONFIG_H
#include "internal/config/scalar.h"
#include <yaml.h>
#include <string.h>
#include <stdlib.h>
// Wire is UTF-8: OK\n + records [-]depth<TAB>line<TAB>key<LF> (depth starts at 0).
// A leading '-' (including -0) marks a plain null or a mapping with no retained values.
// Errors are one of MISSING\n, READ\n, INVALID\n, YAML\t<line>\n; never emit values.
typedef struct { uint8_t *data; size_t cap, used; } doctor_buf;
bool doctor_keys(yaml_document_t *doc, yaml_node_t *map, size_t depth, doctor_buf *out);
uint64_t term_doctor_scan(const uint8_t *path, size_t len, uint8_t *out, size_t cap);
#endif
