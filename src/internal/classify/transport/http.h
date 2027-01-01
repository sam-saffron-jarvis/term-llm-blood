#pragma once
#include <jansson.h>

// Retain the parsed configuration that later requests take credentials from.
void classify_snapshot(json_t *root);
