#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"

#include <errno.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <termios.h>
#include <time.h>
#include <unistd.h>

enum { ASK_OPTIONS = 8, ASK_LINE = 4096, ASK_LABEL = 256 };
enum { ASK_IO = -1, ASK_CANCEL = -2, ASK_TIMEOUT = -3, ASK_END = -4 };

static bool text_ok(json_t *v, size_t limit) {
    const char *s = json_string_value(v);
    size_t n = json_string_length(v);
    return s && n && n <= limit && strlen(s) == n;
}

static json_t *questions_for(json_t *args) {
    json_t *input = json_object_get(args, "questions");
    size_t n = json_array_size(input);
    if (!n || n > 4) return NULL;
    json_t *questions = json_array();
    if (!questions) return NULL;
    for (size_t i = 0; i < n; ++i) {
        json_t *q = json_array_get(input, i);
        json_t *h = json_object_get(q, "header"), *text = json_object_get(q, "question");
        json_t *opts = json_object_get(q, "options"), *multi = json_object_get(q, "multi_select");
        size_t m = json_array_size(opts);
        if (!text_ok(h, 12) || !text_ok(text, ASK_LINE) || m < 2 || m > ASK_OPTIONS ||
            (multi && !json_is_boolean(multi))) goto bad;
        json_t *options = json_array();
        if (!options) goto bad;
        json_t *question = json_pack("{s:O,s:O,s:O,s:b}", "header", h, "question", text,
                                     "options", options, "multi_select", json_is_true(multi));
        json_decref(options);
        if (!question || json_array_append_new(questions, question)) goto bad;
        for (size_t j = 0; j < m; ++j) {
            json_t *o = json_array_get(opts, j);
            json_t *label = json_object_get(o, "label"), *desc = json_object_get(o, "description");
            if (!text_ok(label, ASK_LABEL) || !text_ok(desc, 2048)) goto bad;
            for (size_t k = 0; k < j; ++k)
                if (json_equal(label, json_object_get(json_array_get(options, k), "label"))) goto bad;
            json_t *option = json_pack("{s:O,s:O}", "label", label, "description", desc);
            if (!option || json_array_append_new(options, option)) goto bad;
        }
    }
    return questions;
bad:
    json_decref(questions);
    return NULL;
}

// An ASCII JSON string literal preserves the text without emitting terminal
// controls, bidi overrides, or invisible formatting from model arguments.
static int show_text(json_t *v) {
    char *encoded = json_dumps(v, JSON_ENCODE_ANY | JSON_ENSURE_ASCII);
    if (!encoded) return -1;
    for (const unsigned char *p = (const unsigned char *)encoded; *p; ++p) {
        if (*p >= 0x20 && *p <= 0x7e) fputc(*p, stderr);
        else fprintf(stderr, "\\u%04x", (unsigned)*p);
    }
    free(encoded);
    return ferror(stderr) ? -1 : 0;
}

static int64_t now_ms(void) {
    struct timespec t;
    if (clock_gettime(CLOCK_MONOTONIC, &t)) return -1;
    return (int64_t)t.tv_sec * 1000 + t.tv_nsec / 1000000;
}

static int input_byte(int64_t deadline) {
    struct pollfd p = { .fd = STDIN_FILENO, .events = POLLIN };
    for (;;) {
        int64_t now = now_ms();
        if (now < 0) return ASK_IO;
        if (now >= deadline) return ASK_TIMEOUT;
        int rc = poll(&p, 1, (int)(deadline - now));
        if (rc == 0) return ASK_TIMEOUT;
        if (rc < 0) {
            if (errno == EINTR) continue;
            return ASK_IO;
        }
        if (!(p.revents & POLLIN)) return p.revents & POLLHUP ? ASK_END : ASK_IO;
        unsigned char b;
        ssize_t len = read(STDIN_FILENO, &b, 1);
        if (len == 1) return b;
        if (!len || errno == EIO) return ASK_END;
        if (errno != EINTR && errno != EAGAIN) return ASK_IO;
    }
}

// Echo only safe ASCII. Display each non-ASCII character as '?' while keeping
// its original bytes for the answer, which is validated as UTF-8 by Jansson.
static void echo_byte(int c) {
    if (c < 0x80) fputc(c, stderr);
    else if ((c & 0xc0) != 0x80) fputc('?', stderr);
}

static int answer_line(char *line, int64_t deadline) {
    size_t n = 0;
    bool invalid = false, paste = false;
    for (;;) {
        if (fflush(stderr) == EOF) return ASK_IO;
        int c = input_byte(deadline);
        if (c < 0) return c;
        if (c == '\t') c = ' ';
        if (c == 0x1b) {
            // Chat enables bracketed paste. A pasted Enter must not submit.
            const char *suffix = paste ? "[201~" : "[200~";
            int64_t now = now_ms();
            if (now < 0) return ASK_IO;
            int64_t until = now + 100 < deadline ? now + 100 : deadline;
            for (; *suffix; ++suffix) {
                int b = input_byte(until);
                if (b == ASK_IO || b == ASK_END) return b;
                if (b != (unsigned char)*suffix) return ASK_CANCEL;
            }
            paste = !paste;
        } else if (!paste && (c == '\r' || c == '\n')) {
            fputs("\r\n", stderr);
            line[n] = '\0';
            return invalid ? 1 : 0;
        } else if (!paste && (c == 3 || c == 4)) {
            return c == 3 ? ASK_CANCEL : ASK_END;
        } else if (!paste && (c == 8 || c == 127)) {
            if (n) {
                do { --n; } while (n && ((unsigned char)line[n] & 0xc0) == 0x80);
                fputs("\b \b", stderr);
            }
        } else if (c >= 0x20 && c != 127 && n < ASK_LINE) {
            line[n++] = (char)c;
            echo_byte(c);
        } else {
            invalid = true;
        }
    }
}

static char *skip_space(char *p) {
    while (*p == ' ' || *p == '\t') ++p;
    return p;
}

// Option indices are single digits. Accept whitespace or commas between picks.
static unsigned selections(char *line, size_t max, bool multi) {
    char *p = skip_space(line);
    unsigned mask = 0;
    while (*p) {
        if (*p < '1' || (size_t)(*p - '0') > max) return 0;
        unsigned bit = 1u << (*p++ - '1');
        if (mask & bit) return 0;
        mask |= bit;
        if (!*p) return mask;
        char *next = skip_space(p);
        if (!*next) return mask;
        if (!multi) return 0;
        if (*next == ',') {
            next = skip_space(next + 1);
            if (!*next) return 0;
        } else if (next == p) return 0;
        p = next;
    }
    return mask;
}

static int ask_one(json_t *q, size_t i, size_t total, int64_t deadline, json_t *answers) {
    json_t *opts = json_object_get(q, "options");
    size_t n = json_array_size(opts);
    bool multi = json_is_true(json_object_get(q, "multi_select"));
    fprintf(stderr, "\r\nQuestion %zu/%zu ", i + 1, total);
    if (show_text(json_object_get(q, "header"))) return ASK_IO;
    fputs(": ", stderr);
    if (show_text(json_object_get(q, "question"))) return ASK_IO;
    fputs("\r\n", stderr);
    for (size_t j = 0; j < n; ++j) {
        json_t *opt = json_array_get(opts, j);
        fprintf(stderr, "  %zu) ", j + 1);
        if (show_text(json_object_get(opt, "label"))) return ASK_IO;
        fputs(" - ", stderr);
        if (show_text(json_object_get(opt, "description"))) return ASK_IO;
        fputs("\r\n", stderr);
    }
    if (!multi) fprintf(stderr, "  %zu) Other (custom response)\r\n", n + 1);
    char line[ASK_LINE + 1];
    unsigned picks = 0;
    while (!picks) {
        fputs(multi ? "Select option numbers (comma or space separated, Esc cancels): " :
                      "Select an option number (Esc cancels): ", stderr);
        int rc = answer_line(line, deadline);
        if (rc < 0) return rc;
        if (!rc) picks = selections(line, multi ? n : n + 1, multi);
        if (!picks) fputs("Invalid selection.\r\n", stderr);
    }
    bool custom = !multi && picks == (1u << n);
    json_t *answer = json_pack("{s:i,s:O,s:b}", "question_index", (int)i,
                               "header", json_object_get(q, "header"), "is_custom", custom);
    if (!answer) return ASK_IO;
    int result = ASK_IO;
    if (custom) {
        for (;;) {
            fputs("Custom response: ", stderr);
            int rc = answer_line(line, deadline);
            if (rc < 0) { result = rc; goto done; }
            char *s = skip_space(line);
            size_t len = strlen(s);
            while (len && s[len - 1] == ' ') --len;
            json_t *value = !rc && len ? json_stringn(s, len) : NULL;
            if (value) {
                if (json_object_set_new(answer, "selected", value)) goto done;
                break;
            }
            fputs("Enter a nonempty, valid UTF-8 response.\r\n", stderr);
        }
    } else {
        char joined[ASK_OPTIONS * (ASK_LABEL + 2) + 1] = "";
        size_t used = 0;
        json_t *list = multi ? json_array() : NULL;
        if (multi && (!list || json_object_set_new(answer, "selected_list", list) ||
                      json_object_set_new(answer, "is_multi_select", json_true()))) goto done;
        for (size_t j = 0; j < n; ++j) {
            if (!(picks & (1u << j))) continue;
            json_t *label = json_object_get(json_array_get(opts, j), "label");
            if (multi && json_array_append(list, label)) goto done;
            if (used) { memcpy(joined + used, ", ", 2); used += 2; }
            size_t len = json_string_length(label);
            memcpy(joined + used, json_string_value(label), len);
            used += len;
        }
        if (json_object_set_new(answer, "selected", json_stringn(joined, used))) goto done;
    }
    if (!json_array_append(answers, answer)) result = 0;
done:
    json_decref(answer);
    return result;
}

TOOL_HANDLER(ask_user) {
    json_t *questions = questions_for(args);
    if (!questions) { *err = "Invalid ask_user questions or options"; return NULL; }
    json_t *answers = json_array(), *response = NULL;
    char *result = NULL;
    *err = "ask_user requires interactive stdin and stderr terminals";
    struct termios saved;
    if (!isatty(STDERR_FILENO) || tcgetattr(STDIN_FILENO, &saved)) goto done;
    *err = "ask_user could not start terminal input";
    int64_t start = now_ms();
    struct termios raw = saved;
    cfmakeraw(&raw);
    if (!answers || start < 0 || tcsetattr(STDIN_FILENO, TCSANOW, &raw)) goto done;

    int rc = 0;
    size_t total = json_array_size(questions);
    for (size_t i = 0; i < total && !rc; ++i)
        rc = ask_one(json_array_get(questions, i), i, total, start + 300000, answers);
    if (rc) fputs("\r\n", stderr);
    if (fflush(stderr) == EOF && !rc) rc = ASK_IO;
    // Discard unread answer keystrokes instead of feeding them to the chat editor.
    int restored;
    do { restored = tcsetattr(STDIN_FILENO, TCSAFLUSH, &saved); } while (restored && errno == EINTR);
    if (restored && rc != ASK_END) { *err = "ask_user could not restore terminal input"; goto done; }

    if (!rc) response = json_pack("{s:O,s:O}", "questions", questions, "answers", answers);
    else if (rc == ASK_CANCEL)
        response = json_pack("{s:O,s:s,s:s}", "questions", questions,
                             "error", "User dismissed the question dialog", "type", "USER_CANCELLED");
    else if (rc == ASK_END) { *err = "ask_user reached end of terminal input"; goto done; }
    else if (rc == ASK_TIMEOUT) { *err = "ask_user timed out"; goto done; }
    else { *err = "ask_user terminal or answer processing failed"; goto done; }
    *err = "ask_user could not encode response";
    if (response) result = json_dumps(response, JSON_COMPACT | JSON_ENSURE_ASCII);
    if (result) *err = NULL;
done:
    json_decref(response);
    json_decref(answers);
    json_decref(questions);
    return result;
}
