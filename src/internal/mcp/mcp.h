#pragma once
#include <stdint.h>
#include <stdbool.h>
#include <stddef.h>
#include <sys/types.h>
#include <jansson.h>
#define MP_CAP (1024u*1024u)
#define MP_MAX 8
// Owned by host, initially zero with fds -1. config and listing {server,init,tools} retain references until close.
typedef struct {char name[65]; json_t *config, *listing; pid_t pid; int rd,wr; char *pending; size_t used; char *session; unsigned seq; bool http; char version[32];} Mp;
// All returned JSON/string pointers NEW refs or malloc; arguments borrowed. Errors static, safe messages via *err. int returns 0 success/-1 failure. Absolute monotonic deadlines in milliseconds.
uint64_t mp_now(void);
bool mp_alnum(unsigned char c);
bool mp_name_ok(const char *name); // NULL is not ok
char *mp_path(void);
json_t *mp_config(json_t *sources, bool strict, const char **err); // array strings path/inline, merged servers object
int mp_policy(const char *yaml_path, const char *name, const char **err); // empty path default YAML XDG fallback
int mp_stdio_start(Mp *s, const char **err);
void mp_stdio_close(Mp *s);
int mp_write(Mp *s,const char *line,uint64_t end,const char **err); // add LF
char *mp_read(Mp *s,uint64_t end,const char **err); // single JSON line
json_t *mp_http(Mp *s,json_t *request,uint64_t end,const char **err); // object, notification success json_null()
json_t *mp_http_decode(const char *data,size_t len,json_t *id,const char **err); // JSON or SSE, matching id
json_t *mp_rpc(Mp *s,const char *method,json_t *params,bool notify,uint64_t end,const char **err); // result or json_null() on notification
int mp_init(Mp *s,uint64_t end,const char **err);
json_t *mp_tools(Mp *s,uint64_t end,const char **err); // raw tools/list merged array
void mp_cache_tools(const char *server,json_t *tools); // save a raw tools/list for shell completion
json_t *mp_catalog(const char *server,json_t *tools,const char **err); // OpenAI tools array server__tool
char *mp_result(json_t *result,bool *failed,const char **err); // plain textual output, structured fallback
json_t *mp_parse_run(json_t *args,const char **err); // [tool, key=value,...] -> [{name,arguments},...]
char *mp_expand(const char *value,const char **err); // malloc only simple env interpolation, reject deferred syntax
// Borrowed from the foreground watcher only for the current native call.
extern int mp_cancel_fd;
bool mp_cancelled(void);
uint64_t term_mcp(const uint8_t *op,size_t olen,const uint8_t *payload,size_t plen,uint8_t *out,size_t cap,int32_t cancel_fd);
uint64_t term_mcp_close(void);
