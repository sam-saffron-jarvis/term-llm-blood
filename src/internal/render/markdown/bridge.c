// Copy one preorder traversal from cmark into Blood-owned storage. There are
// no borrowed strings, pointers or callbacks across the lifetime boundary.
#include "vendor/cmark/cmark.h"
#include "vendor/cmark/houdini.h"
#include "vendor/cmark/cmark_ctype.h"
#include <stdint.h>
#include <string.h>

static void put32(uint8_t *at, uint32_t x) {
    at[0] = x; at[1] = x >> 8; at[2] = x >> 16; at[3] = x >> 24;
}

size_t term_md_nodes(const uint8_t *text, size_t len, uint8_t *out, size_t cap) {
    cmark_node *doc = cmark_parse_document((const char *)text, len, CMARK_OPT_VALIDATE_UTF8 | CMARK_OPT_SOURCEPOS);
    if (!doc) return 0;
    cmark_iter *iter = cmark_iter_new(doc);
    cmark_event_type ev;
    size_t used = 0;
    uint32_t depth = 0, count = 0;
    while ((ev = cmark_iter_next(iter)) != CMARK_EVENT_DONE) {
        if (ev == CMARK_EVENT_EXIT) { if (depth) --depth; continue; }
        cmark_node *n = cmark_iter_get_node(iter);
        cmark_node_type type = cmark_node_get_type(n);
        // Bound AST expansion; the caller retains the entire literal input.
        if (++count > 131072 || depth > 128) { used = 0; break; }
        const char *s = cmark_node_get_literal(n), *meta = NULL;
        uint32_t number = 0, tight = 0;
        switch (type) {
        case CMARK_NODE_LINK: case CMARK_NODE_IMAGE: meta = cmark_node_get_url(n); break;
        case CMARK_NODE_CODE_BLOCK: meta = cmark_node_get_fence_info(n); break;
        case CMARK_NODE_HEADING: number = cmark_node_get_heading_level(n); break;
        case CMARK_NODE_LIST:
            number = cmark_node_get_list_start(n); tight = cmark_node_get_list_tight(n);
            meta = cmark_node_get_list_type(n) == CMARK_ORDERED_LIST ? "ordered" : "bullet";
            break;
        default: break;
        }
        size_t a = s ? strlen(s) : 0, b = meta ? strlen(meta) : 0;
        size_t next = used + 32 + a + b;
        if (next > (16u << 20)) { used = 0; break; }
        if (next <= cap) {
            uint8_t *p = out + used;
            p[0] = type; p[1] = depth; p[2] = tight; p[3] = 0;
            put32(p+4, number); put32(p+8, cmark_node_get_start_line(n));
            put32(p+12, cmark_node_get_end_line(n)); put32(p+16, a); put32(p+20, b);
            put32(p+24, cmark_node_get_start_column(n));
            put32(p+28, cmark_node_get_end_column(n));
            if (a) memcpy(p+32, s, a);
            if (b) memcpy(p+32+a, meta, b);
        }
        used = next;
        switch (type) {
        case CMARK_NODE_DOCUMENT: case CMARK_NODE_BLOCK_QUOTE: case CMARK_NODE_LIST:
        case CMARK_NODE_ITEM: case CMARK_NODE_PARAGRAPH: case CMARK_NODE_HEADING:
        case CMARK_NODE_EMPH: case CMARK_NODE_STRONG: case CMARK_NODE_LINK:
        case CMARK_NODE_IMAGE: ++depth; break;
        default: break;
        }
    }
    cmark_iter_free(iter);
    cmark_node_free(doc);
    return used;
}

// Replay cmark's literal escape rules to validate source coordinates before
// reusing a text leaf. Match entities once, so &amp;copy; stays literal.
size_t term_md_unescape(const uint8_t *s, size_t n, uint8_t *out, size_t cap) {
    if (n > (2u << 20)) return 0;
    cmark_strbuf b = CMARK_BUF_INIT(cmark_get_default_mem_allocator());
    for (size_t i = 0; i < n; ++i) {
        if (s[i] == '\\' && i + 1 < n && cmark_ispunct((char)s[i+1])) {
            ++i;
        } else if (s[i] == '&' && i + 1 < n) {
            int used = houdini_unescape_ent(&b, s+i+1, (bufsize_t)(n-i-1));
            if (used > 0) { i += used; continue; }
        }
        cmark_strbuf_putc(&b, s[i]);
    }
    size_t len = b.size;
    if (len && len <= cap) memcpy(out, b.ptr, len);
    cmark_strbuf_free(&b);
    return len;
}
