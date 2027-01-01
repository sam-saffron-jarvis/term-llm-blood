#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"
#include "internal/tools/media.h"

#include <errno.h>
#include <fcntl.h>
#include <math.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/mman.h>
#include <sys/resource.h>
#include <sys/stat.h>
#include <sys/syscall.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

#define IMAGE_LIMIT (5 * 1024 * 1024)
#define DIMENSION_LIMIT 8000

// The bounded native decoder already verifies the complete PNG for previews.
uint64_t term_img_pixels(const uint8_t *data, size_t n, uint64_t width,
                         uint64_t height, uint8_t *out, size_t cap);

static const struct {
    const char *mime, *demuxer;
} formats[] = {
    {"image/png", "png_pipe"}, {"image/jpeg", "jpeg_pipe"},
    {"image/gif", "gif"}, {"image/webp", "webp_pipe"},
};

static int image_format(const char *data, size_t len) {
    if (len >= 8 && !memcmp(data, "\211PNG\r\n\032\n", 8)) return 0;
    if (len >= 3 && !memcmp(data, "\377\330\377", 3)) return 1;
    if (len >= 6 && (!memcmp(data, "GIF87a", 6) || !memcmp(data, "GIF89a", 6))) return 2;
    if (len >= 12 && !memcmp(data, "RIFF", 4) && !memcmp(data + 8, "WEBP", 4)) return 3;
    return -1;
}

static bool write_image(int fd, const char *data, size_t len) {
    while (len) {
        ssize_t n = write(fd, data, len);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) return false;
        data += n;
        len -= (size_t)n;
    }
    return true;
}

static bool wait_for_image(pid_t pid) {
    struct timespec start, now, pause = {0, 10000000};
    if (clock_gettime(CLOCK_MONOTONIC, &start) == 0) {
        do {
            int status;
            pid_t result = waitpid(pid, &status, WNOHANG);
            if (result == pid) return WIFEXITED(status) && WEXITSTATUS(status) == 0;
            if (result < 0 && errno != EINTR) return false;
            nanosleep(&pause, NULL);
        } while (clock_gettime(CLOCK_MONOTONIC, &now) == 0 &&
                 (now.tv_sec - start.tv_sec) * 1000000000LL + now.tv_nsec - start.tv_nsec < 5000000000LL);
    }
    kill(pid, SIGKILL);
    while (waitpid(pid, NULL, 0) < 0 && errno == EINTR) {}
    return false;
}

// Only fixed image demuxers and pipe URLs are allowed. The binary input already
// passed scoped tool_load; FFmpeg never opens the model-supplied path.
static char *decode_image(int input, int format, char *filter, size_t *len) {
    const size_t limit = filter ? IMAGE_LIMIT : 4096;
    struct rlimit file_limit = {limit, limit};
    int output = memfd_create("view-output", MFD_CLOEXEC);
    int quiet = open("/dev/null", O_WRONLY | O_CLOEXEC);
    char *data = NULL;
    if (input < 3 || output < 3 || quiet < 3 || lseek(input, 0, SEEK_SET) < 0) goto done;
    char *argv[48] = {
        "/usr/bin/ffmpeg", "-nostdin", "-hide_banner", "-loglevel", "error",
        "-xerror", "-abort_on", "empty_output", "-max_alloc", "134217728",
        "-filter_threads", "1", "-threads", "1", "-max_pixels", "64000000",
        "-err_detect", "explode", "-protocol_whitelist", "pipe", "-f",
        (char *)formats[format].demuxer, "-noautorotate", "-i", "pipe:0",
        "-map", "0:v:0", "-frames:v", "1", "-threads", "1",
    };
    size_t argc = 0;
    while (argv[argc]) argc++;
    if (filter) {
        argv[argc++] = "-vf";
        argv[argc++] = filter;
        argv[argc++] = "-c:v";
        argv[argc++] = "png";
        argv[argc++] = "-f";
        argv[argc++] = "image2pipe";
    } else {
        argv[argc++] = "-c:v";
        argv[argc++] = "wrapped_avframe";
        argv[argc++] = "-f";
        argv[argc++] = "framecrc";
    }
    argv[argc] = "pipe:1";
    char *const env[] = {NULL};
    pid_t child = fork();
    if (child == 0) {
        if (dup2(input, STDIN_FILENO) < 0 || dup2(output, STDOUT_FILENO) < 0 ||
            dup2(quiet, STDERR_FILENO) < 0 || syscall(SYS_close_range, 3U, ~0U, 0) < 0 ||
            setrlimit(RLIMIT_FSIZE, &file_limit) < 0) _exit(126);
        execve(argv[0], argv, env);
        _exit(127);
    }
    if (child < 0 || !wait_for_image(child)) goto done;
    struct stat st;
    if (fstat(output, &st) < 0 || st.st_size <= 0 || (size_t)st.st_size > limit) goto done;
    size_t size = (size_t)st.st_size;
    data = malloc(size + 1);
    if (!data) goto done;
    size_t offset = 0;
    while (offset < size) {
        ssize_t n = pread(output, data + offset, size - offset, (off_t)offset);
        if (n < 0 && errno == EINTR) continue;
        if (n <= 0) { free(data); data = NULL; goto done; }
        offset += (size_t)n;
    }
    data[size] = '\0';
    *len = size;
done:
    if (output >= 0) close(output);
    if (quiet >= 0) close(quiet);
    return data;
}

TOOL_HANDLER(view_image) {
    const char *path = tool_str(args, "file_path");
    if (!path || !*path || strlen(path) != json_string_length(json_object_get(args, "file_path"))) {
        *err = "file_path must be a nonempty path";
        return NULL;
    }
    const char *const regions[] = {"full", "left_half", "right_half", "top_half", "bottom_half"};
    const char *const details[] = {"auto", "low", "high"};
    json_t *region_arg = json_object_get(args, "region");
    json_t *detail_arg = json_object_get(args, "detail");
    json_t *scale_arg = json_object_get(args, "scale");
    const char *region = region_arg ? json_string_value(region_arg) : regions[0];
    const char *detail = detail_arg ? json_string_value(detail_arg) : details[0];
    size_t r = 0, d = 0;
    while (r < 5 && (!region || strcmp(region, regions[r]))) r++;
    while (d < 3 && (!detail || strcmp(detail, details[d]))) d++;
    double scale = scale_arg ? json_number_value(scale_arg) : 1;
    if (r == 5 || d == 3 || (region_arg && json_string_length(region_arg) != strlen(regions[r])) ||
        (detail_arg && json_string_length(detail_arg) != strlen(details[d])) ||
        !isfinite(scale) || scale < 1 || scale > 4) {
        *err = "invalid image region, detail, or scale (1–4)";
        return NULL;
    }

    size_t len, probe_len;
    char *data = tool_load(path, IMAGE_LIMIT, &len, err);
    if (!data) return NULL;
    char *result = NULL;
    int input = -1;
    int format = image_format(data, len);
    if (format < 0) {
        *err = "unsupported image format (expected PNG, JPEG, GIF, or WebP)";
        goto done;
    }
    int w = 0, h = 0;
    bool valid;
    if (format == 0 && !r && scale == 1) {
        uint64_t dimensions = term_img_pixels((const uint8_t *)data, len, 0, 0, NULL, 0);
        w = (int)(dimensions >> 32);
        h = (int)(uint32_t)dimensions;
        valid = w > 0 && h > 0 && w <= DIMENSION_LIMIT && h <= DIMENSION_LIMIT;
    } else {
        input = memfd_create("view-input", MFD_CLOEXEC);
        if (input < 0 || !write_image(input, data, len)) {
            *err = "could not stage image for decoding";
            goto done;
        }
        char *probe = decode_image(input, format, NULL, &probe_len);
        const char *dimensions = probe ? strstr(probe, "#dimensions 0: ") : NULL;
        valid = dimensions && sscanf(dimensions, "#dimensions 0: %dx%d", &w, &h) == 2 &&
                w > 0 && h > 0 && w <= DIMENSION_LIMIT && h <= DIMENSION_LIMIT;
        free(probe);
    }
    if (!valid) {
        *err = "image could not be decoded or exceeds 8000 pixels on one side (requires /usr/bin/ffmpeg)";
        goto done;
    }
    if (r || scale != 1) {
        int x = r == 2 ? w / 2 : 0, y = r == 4 ? h / 2 : 0;
        w = r == 1 ? w / 2 : w - x;
        h = r == 3 ? h / 2 : h - y;
        int sw = (int)(w * scale), sh = (int)(h * scale);
        if (sw < 1 || sh < 1 || sw > DIMENSION_LIMIT || sh > DIMENSION_LIMIT) {
            *err = "transformed image must be between 1 and 8000 pixels on each side";
            goto done;
        }
        char filter[128];
        snprintf(filter, sizeof(filter), "format=rgba,crop=%d:%d:%d:%d,scale=%d:%d:flags=bicubic",
                 w, h, x, y, sw, sh);
        char *converted = decode_image(input, format, filter, &len);
        if (!converted) {
            *err = "could not transform image within the size and time limits";
            goto done;
        }
        free(data);
        data = converted;
        format = 0;
        w = sw;
        h = sh;
    }
    char transform[92] = "";
    if (r) snprintf(transform, sizeof(transform), "; region %s", regions[r]);
    if (scale != 1) {
        size_t n = strlen(transform);
        snprintf(transform + n, sizeof(transform) - n, "%s; scaled %.2gx", r ? "" : "; ", scale);
    }
    if (asprintf(&result, "Image loaded: %s\nFormat: %s\nSize: %zu bytes%s\nDetail: %s",
                 path, formats[format].mime, len, transform, details[d]) < 0) {
        result = NULL;
        *err = "could not allocate image result";
    } else if (tool_attach_detail(formats[format].mime, (const unsigned char *)data, len, details[d], (uint64_t)w * h, err) != 0) {
        free(result);
        result = NULL;
    }
done:
    if (input >= 0) close(input);
    free(data);
    return result;
}
