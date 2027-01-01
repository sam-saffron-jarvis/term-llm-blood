#pragma once
#include "internal/app/proxy/proxy.h"
#include <ctype.h>
#include <curl/curl.h>
#include <limits.h>
int lv_sdp(const char *s);
int lv_valid(const char *s);
json_t *lv_settings(json_t *live);
json_t *lv_offer(json_t *body);
json_t *lv_payload(json_t *cfg, const char *sdp);
char *lv_answer(json_t *response);
int lv_mime(CURL *handle, curl_mime **out, json_t *cfg, const char *sdp);
char *lv_post(json_t *cfg, const char *sdp);
int lv_acquire(const char *session_id, char id[40]);
int lv_release(const char *id);
int lv_count(void);
json_t *lv_start(json_t *cfg, json_t *offer, int *code);
int lv_page_enabled(void);
void lv_load(const char *file);
void lv_http(struct evhttp_request *r, const char *path, int cmd);
