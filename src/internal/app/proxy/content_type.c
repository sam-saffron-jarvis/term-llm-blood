#include "internal/app/proxy/relay.h"

static int media_matches(const char *value, const char *media) {
    while (*media) {
        unsigned char c = *value;
        if (c >= 'A' && c <= 'Z')
            c += 'a' - 'A';
        if (c != (unsigned char)*media)
            return 0;
        ++value;
        ++media;
    }
    while (*value == ' ' || *value == '\t')
        ++value;
    return *value == '\0' || *value == ';';
}

const char *proxy_content_type(const char *ct) {
    static const char fallback[] = "application/octet-stream";
    static const char *const allowed[] = {
        "application/json", "application/x-ndjson", "text/event-stream", "audio/aac",  "audio/aiff",
        "audio/alaw",       "audio/flac",           "audio/l16",         "audio/m4a",  "audio/mp3",
        "audio/mp4",        "audio/mpeg",           "audio/mulaw",       "audio/ogg",  "audio/opus",
        "audio/wav",        "audio/webm",           "audio/x-wav",       "image/avif", "image/bmp",
        "image/gif",        "image/jpeg",           "image/png",         "image/tiff", "image/webp",
    };
    if (!ct)
        return fallback;
    while (*ct == ' ' || *ct == '\t')
        ++ct;
    // Strip parameters and return only canonical literals, never upstream text.
    // Only raster image formats are allowed; SVG and HTML are not forwarded as such.
    for (size_t i = 0; i < sizeof allowed / sizeof allowed[0]; ++i) {
        if (media_matches(ct, allowed[i]))
            return allowed[i];
    }
    return fallback;
}
