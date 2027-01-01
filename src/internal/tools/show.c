#define _GNU_SOURCE
#include "internal/tools/local_tools.h"
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <unistd.h>

enum { SHOW_COLS = 64, SHOW_ROWS = 16, SHOW_TEXT_BYTES = 4 << 20, SHOW_IMAGE_BYTES = 25 << 20 };

// The existing PNG decoder verifies complete input and bounds the decoded image.
uint64_t term_img_pixels(const uint8_t *data, size_t n, uint64_t width,
                         uint64_t height, uint8_t *out, size_t cap);

static uint32_t show_be32(const unsigned char *p) {
    return (uint32_t)p[0] << 24 | (uint32_t)p[1] << 16 | (uint32_t)p[2] << 8 | p[3];
}

// Input was already validated as UTF-8. Never pass terminal controls (including
// encoded C1 controls), bidi overrides, or untrusted line breaks in captions.
static void show_text(const char *text, size_t n, unsigned cols, unsigned rows, bool caption) {
    unsigned col = 0;
    bool clipped = false;
    size_t i = 0;
    for (; i < n && rows; ) {
        const unsigned char *p = (const unsigned char *)text + i;
        uint32_t cp = p[0];
        unsigned bytes = cp < 0x80 ? 1 : cp < 0xe0 ? 2 : cp < 0xf0 ? 3 : 4;
        if (bytes > 1) {
            cp &= 0x7f >> bytes;
            for (unsigned j = 1; j < bytes; ++j) cp = (cp << 6) | (p[j] & 0x3f);
        }
        i += bytes;
        if (!caption && cp == '\r' && i < n && text[i] == '\n') continue;
        if (!caption && cp == '\n') {
            fputs("\r\n", stderr);
            col = 0;
            --rows;
            continue;
        }
        bool replace = cp < 0x20 || (cp >= 0x7f && cp <= 0x9f) ||
                       cp == 0x061c || cp == 0x200e || cp == 0x200f ||
                       (cp >= 0x2028 && cp <= 0x202e) || (cp >= 0x2066 && cp <= 0x206f);
        unsigned cells = replace || bytes == 1 ? 1 : 2;
        if (col + cells > cols) {
            clipped = true;
            col = cols;
            continue;
        }
        col += cells;
        if (replace) fputc(cp == '\t' || cp == '\r' || cp == '\n' ? ' ' : '?', stderr);
        else fwrite(p, 1, bytes, stderr);
    }
    if (col || caption || !n) fputs("\r\n", stderr);
    if (!caption && (clipped || i < n)) fputs("[Preview truncated]\r\n", stderr);
}

static void show_pixels(const uint8_t *pixels, unsigned width, unsigned height, bool color) {
    static const char shades[] = ".:-=+*#%@";
    for (unsigned y = 0; y < height; y += 2) {
        for (unsigned x = 0; x < width; ++x) {
            const uint8_t *top = pixels + ((size_t)y * width + x) * 3;
            const uint8_t *bottom = y + 1 < height ? top + width * 3 : top;
            if (color) {
                fprintf(stderr, "\x1b[38;2;%u;%u;%um\x1b[48;2;%u;%u;%um▀",
                        (unsigned)top[0], (unsigned)top[1], (unsigned)top[2],
                        (unsigned)bottom[0], (unsigned)bottom[1], (unsigned)bottom[2]);
            } else {
                unsigned level = (top[0] + bottom[0]) * 3 + (top[1] + bottom[1]) * 6 + top[2] + bottom[2];
                fputc(shades[level * (sizeof shades - 2) / 5100], stderr);
            }
        }
        if (color) fputs("\x1b[0m", stderr);
        fputs("\r\n", stderr);
    }
}

LT_TOOL(show_media) {
    json_t *path_arg = json_object_get(args, "path"), *caption_arg = json_object_get(args, "caption");
    const char *path = json_string_value(path_arg), *caption = json_string_value(caption_arg);
    size_t caption_len = json_string_length(caption_arg);
    if (!path || !*path || strlen(path) != json_string_length(path_arg)) {
        *err = "show_media requires a non-empty file path";
        return NULL;
    }
    if (caption_arg && (!caption || caption_len > 1024 || strlen(caption) != caption_len)) {
        *err = "show_media caption must be a string of at most 1024 bytes";
        return NULL;
    }
    char *resolved = lt_path(path, false, false, err);
    if (!resolved) return NULL;
    size_t n = 0;
    char *data = lt_load(resolved, SHOW_IMAGE_BYTES, &n, err);
    free(resolved);
    if (!data) return NULL;

    bool tty = isatty(STDERR_FILENO);
    unsigned cols = SHOW_COLS, rows = SHOW_ROWS;
    struct winsize ws = {0};
    if (tty && ioctl(STDERR_FILENO, TIOCGWINSZ, &ws) == 0) {
        if (ws.ws_col > 1 && ws.ws_col <= cols) cols = ws.ws_col - 1;
        if (ws.ws_row > 2 && ws.ws_row - 2u < rows) rows = ws.ws_row - 2u;
    }
    bool png = n >= 8 && !memcmp(data, "\x89PNG\r\n\x1a\n", 8);
    uint8_t pixels[SHOW_COLS * SHOW_ROWS * 2 * 3];
    unsigned width = 0, height = 0;
    if (png) {
        const unsigned char *p = (const unsigned char *)data;
        if (n >= 33 && show_be32(p + 8) == 13 && !memcmp(p + 12, "IHDR", 4)) {
            width = show_be32(p + 16);
            height = show_be32(p + 20);
        }
        if (!width || !height || width > 8192 || height > 8192 ||
            (uint64_t)width * height > 16777216) {
            *err = "invalid PNG dimensions or image too large";
            goto fail;
        }
        if (width > cols) {
            height = (height * cols + width / 2) / width;
            width = cols;
        }
        if (height > rows * 2) {
            width = (width * rows * 2 + height / 2) / height;
            height = rows * 2;
        }
        if (!width) width = 1;
        if (!height) height = 1;
        if (!term_img_pixels(p, n, width, height, pixels, sizeof pixels)) {
            *err = "could not decode PNG preview";
            goto fail;
        }
    } else {
        if (n > SHOW_TEXT_BYTES || memchr(data, 0, n)) {
            *err = "show_media supports bounded PNG and UTF-8 text previews only";
            goto fail;
        }
        json_t *utf8 = json_stringn(data, n);
        if (!utf8) {
            *err = "show_media supports bounded PNG and UTF-8 text previews only";
            goto fail;
        }
        json_decref(utf8);
    }

    if (tty) {
        flockfile(stderr);
        fputs("\r\n[Media preview]\r\n", stderr);
        if (caption_len) show_text(caption, caption_len, cols, 1, true);
        if (png) {
            const char *term = getenv("TERM");
            show_pixels(pixels, width, height, term && *term && strcmp(term, "dumb") && !getenv("NO_COLOR"));
        } else {
            show_text(data, n, cols, rows, false);
        }
        bool failed = fflush(stderr) != 0 || ferror(stderr);
        funlockfile(stderr);
        if (failed) {
            *err = "could not write terminal preview";
            goto fail;
        }
    }
    free(data);
    char *receipt = strdup(!tty ? "Preview not displayed: stderr is not a terminal." :
                           png ? "Displayed a PNG preview on the local terminal." :
                                 "Displayed a text preview on the local terminal.");
    if (!receipt) *err = "could not allocate preview receipt";
    return receipt;

fail:
    free(data);
    return NULL;
}
