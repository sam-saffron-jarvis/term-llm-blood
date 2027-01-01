#include "internal/live/voice.h"
#include <string.h>

#define LV_SDP_MAX (64u * 1024u)

typedef struct {
    const char *s;
    size_t n;
} Span;

static int sdp_space(char c) { return c == ' ' || c == '\t'; }

static Span sdp_word(Span *rest) {
    while (rest->n && sdp_space(*rest->s)) {
        rest->s++;
        rest->n--;
    }
    Span word = {rest->s, 0};
    while (rest->n && !sdp_space(*rest->s)) {
        word.n++;
        rest->s++;
        rest->n--;
    }
    return word;
}

static int sdp_eq(Span word, const char *s) {
    size_t n = strlen(s);
    return word.n == n && memcmp(word.s, s, n) == 0;
}

/* max < 0 means check decimal syntax without converting the number. */
static int sdp_decimal(Span word, int max) {
    if (!word.n)
        return -1;
    int value = 0;
    for (size_t i = 0; i < word.n; i++) {
        if (word.s[i] < '0' || word.s[i] > '9')
            return -1;
        if (max >= 0) {
            value = 10 * value + (word.s[i] - '0');
            if (value > max)
                return -1;
        }
    }
    return value;
}

static int sdp_origin(Span rest) {
    if (!sdp_word(&rest).n || sdp_decimal(sdp_word(&rest), -1) < 0 ||
        sdp_decimal(sdp_word(&rest), -1) < 0 || !sdp_eq(sdp_word(&rest), "IN"))
        return 0;
    Span family = sdp_word(&rest);
    return (sdp_eq(family, "IP4") || sdp_eq(family, "IP6")) && sdp_word(&rest).n &&
           !sdp_word(&rest).n;
}

static int sdp_media(Span rest, int *audio) {
    Span type = sdp_word(&rest);
    int port = sdp_decimal(sdp_word(&rest), 65535);
    Span protocol = sdp_word(&rest);
    Span format = sdp_word(&rest);
    if (port < 0 || !format.n)
        return 0;

    if (sdp_eq(type, "audio")) {
        if (!sdp_eq(protocol, "UDP/TLS/RTP/SAVPF") && !sdp_eq(protocol, "TCP/TLS/RTP/SAVPF"))
            return 0;
        do {
            if (sdp_decimal(format, 127) < 0)
                return 0;
            format = sdp_word(&rest);
        } while (format.n);
        if (port)
            *audio = 1;
        return 1;
    }
    if (!sdp_eq(type, "application") || sdp_word(&rest).n)
        return 0;
    if (sdp_eq(protocol, "DTLS/SCTP"))
        return sdp_decimal(format, 65535) > 0;
    return (sdp_eq(protocol, "UDP/DTLS/SCTP") || sdp_eq(protocol, "TCP/DTLS/SCTP")) &&
           sdp_eq(format, "webrtc-datachannel");
}

int lv_sdp(const char *s) {
    if (!s)
        return 0;
    unsigned session = 0;
    int timed = 0, media = 0, audio = 0;
    size_t offset = 0;

    while (s[offset]) {
        size_t start = offset;
        while (offset < LV_SDP_MAX && s[offset] && s[offset] != '\n' && s[offset] != '\r') {
            unsigned char c = (unsigned char)s[offset++];
            if ((c < ' ' && c != '\t') || c == 127)
                return 0;
        }
        size_t n = offset - start;
        if (n < 3 || s[start + 1] != '=')
            return 0;
        Span value = {s + start + 2, n - 2};
        if (s[offset] == '\r') {
            if (offset == LV_SDP_MAX || s[++offset] != '\n')
                return 0;
        }
        if (s[offset]) {
            if (offset == LV_SDP_MAX || s[offset++] != '\n')
                return 0;
        }

        char field = s[start];
        if (session < 3) {
            if (field != "vos"[session++])
                return 0;
            if (field == 'v' && !sdp_eq(value, "0"))
                return 0;
            if (field == 'o' && (sdp_space(*value.s) || !sdp_origin(value)))
                return 0;
            continue;
        }
        switch (field) {
        case 't':
            if (media || sdp_space(*value.s) || sdp_decimal(sdp_word(&value), -1) < 0 ||
                sdp_decimal(sdp_word(&value), -1) < 0 || sdp_word(&value).n)
                return 0;
            timed = 1;
            break;
        case 'm':
            if (!timed || sdp_space(*value.s) || !sdp_media(value, &audio))
                return 0;
            media = 1;
            break;
        case 'a': {
            /* Attributes are allowed at either level; leave their values opaque. */
            size_t i = 0;
            while (i < value.n && value.s[i] != ':') {
                if (sdp_space(value.s[i]))
                    return 0;
                i++;
            }
            if (!i)
                return 0;
            break;
        }
        case 'i':
        case 'c':
        case 'b':
        case 'k':
            break;
        case 'u':
        case 'e':
        case 'p':
            if (media)
                return 0;
            break;
        case 'r':
        case 'z':
            if (!timed || media)
                return 0;
            break;
        default:
            return 0;
        }
    }
    return audio;
}
