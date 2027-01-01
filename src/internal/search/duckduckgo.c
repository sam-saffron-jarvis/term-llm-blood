#define _GNU_SOURCE
#include "internal/search/search.h"
#include <ctype.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>

static void entity(FILE *out, const char **at, const char *end) {
    const char *p = *at;
    const char *semi = memchr(p,';', (size_t)(end-p) < 12 ? (size_t)(end-p) : 12);
    if (semi) {
        static const struct { const char *key, *value; } entities[] = {
            {"amp","&"},{"lt","<"},{"gt",">"},{"quot","\""},{"apos","'"},{"#39","'"},{"nbsp","\xc2\xa0"},
        };
        for (size_t i = 0; i < sizeof(entities)/sizeof(entities[0]); ++i) {
            if ((size_t)(semi-p) == strlen(entities[i].key) && !memcmp(p,entities[i].key,(size_t)(semi-p))) {
                fputs(entities[i].value,out);
                *at = semi+1;
                return;
            }
        }
    }
    fputc('&',out);
}

static char *decode(const char *p, const char *end, bool strip_tags) {
    char *text = NULL;
    size_t len = 0;
    FILE *out = open_memstream(&text,&len);
    if (!out) return NULL;
    while (p < end) {
        unsigned char c = *p++;
        if (c == '&') entity(out,&p,end);
        else if (c == '<' && strip_tags) {
            const char *next = memchr(p,'>',(size_t)(end-p));
            if (next) p = next+1;
            else fputc(c,out);
        } else fputc(c,out);
    }
    if (fclose(out) != 0) { free(text); return NULL; }
    return strip_tags ? search_trim(text) : text;
}

static char *attribute(const char *p, const char *end, const char *key) {
    size_t keylen = strlen(key);
    while (p < end) {
        while (p < end && isspace((unsigned char)*p)) ++p;
        const char *name = p;
        while (p < end && !isspace((unsigned char)*p) && *p != '=') ++p;
        bool match = (size_t)(p-name) == keylen && !strncasecmp(name,key,keylen);
        while (p < end && isspace((unsigned char)*p)) ++p;
        if (p == end || *p != '=') continue;
        ++p;
        while (p < end && isspace((unsigned char)*p)) ++p;
        if (p == end) break;
        char quote = *p == '\'' || *p == '"' ? *p++ : 0;
        const char *value = p;
        while (p < end && (quote ? *p != quote : !isspace((unsigned char)*p))) ++p;
        if (match) return decode(value,p,false);
        if (quote && p < end) ++p;
    }
    return NULL;
}

static char *normalized_url(char *href) {
    if (!href || (strncmp(href,"https://duckduckgo.com/l/",24) && strncmp(href,"http://duckduckgo.com/l/",23))) return href;
    const char *query = strchr(href,'?');
    for (const char *p = query; p; p = strchr(p,'&')) {
        ++p;
        if (strncmp(p,"uddg=",5)) continue;
        p += 5;
        size_t len = strcspn(p,"&#");
        if (!len) break;
        int first_len = 0, second_len = 0;
        char *first = curl_easy_unescape(NULL,p,(int)len,&first_len);
        char *second = first && first_len ? curl_easy_unescape(NULL,first,first_len,&second_len) : NULL;
        char *result = second && (size_t)second_len == strlen(second) ? strdup(second) : NULL;
        curl_free(first);
        curl_free(second);
        if (!result) break;
        free(href);
        return result;
    }
    return href;
}

static void emit(FILE *out, char **title, char **url, char **snippet, bool *printed) {
    if (*title && *url && **title && **url) {
        fprintf(out,"%s- [%s](%s)",*printed ? "\n" : "",*title,*url);
        if (*snippet && **snippet) fprintf(out," - %s",*snippet);
        *printed = true;
    }
    free(*title); free(*url); free(*snippet);
    *title = *url = *snippet = NULL;
}

char *search_duckduckgo(char *html, long long max) {
    char *title = NULL, *url = NULL, *snippet = NULL, *result = NULL;
    bool printed = false;
    size_t len = 0;
    FILE *out = open_memstream(&result,&len);
    if (!out) return NULL;
    for (const char *p = html; p && (p = strchr(p,'<')); ++p) {
        const char *tag = p+1;
        bool link = (tag[0] == 'a' || tag[0] == 'A') && isspace((unsigned char)tag[1]);
        bool span = !strncasecmp(tag,"span",4) && isspace((unsigned char)tag[4]);
        if (!link && !span) continue;
        const char *closing = strchr(tag,'>');
        if (!closing) break;
        char *class = attribute(tag+(link ? 1 : 4),closing,"class");
        bool match = class && strstr(class,link ? "result-link" : "result-snippet");
        free(class);
        if (!match) continue;
        const char *end = strcasestr(closing+1,link ? "</a>" : "</span>");
        if (!end) continue;
        if (link) {
            char *next_title = decode(closing+1,end,true);
            char *next_url = normalized_url(attribute(tag+1,closing,"href"));
            if (next_title && *next_title && next_url && *next_url && max > 0) {
                emit(out,&title,&url,&snippet,&printed);
                title = next_title;
                url = next_url;
                --max;
            } else {
                free(next_title); free(next_url);
                if (!max) break;
            }
        } else if (title && !snippet) snippet = decode(closing+1,end,true);
        p = end;
    }
    emit(out,&title,&url,&snippet,&printed);
    if (!printed) fputs("No results found.",out);
    if (fclose(out) != 0) { free(result); result = NULL; }
    return result;
}
