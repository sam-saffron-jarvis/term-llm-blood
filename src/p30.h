#pragma once
#include "db22.h"
#include "p29.h"
json_t *p30_admin(Proxy *, const char *, const char *, json_t *, int *);
json_t *p31_history(Proxy *, const char *, int *);
json_t *p31_update(Proxy *, json_t *, int *);
json_t *p31_explicit(json_t *, json_t *);
