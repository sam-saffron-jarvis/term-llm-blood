#define _GNU_SOURCE
#include "macos/compat.h"
#include "internal/tools/local_tools.h"

#include <errno.h>
#include <fcntl.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <strings.h>
#include <sys/stat.h>
#include <unistd.h>

// A caller-supplied destination is a plain filename in cwd, not a path or
// a terminal control sequence. Accept the equivalent ./filename spelling.
static bool image_filename(const char *name) {
    size_t len = strlen(name);
    if (!len || len > 128 || name[0] == '.' || name[0] == '-') return false;
    for (size_t i = 0; i < len; i++) {
        unsigned char c = name[i];
        if (!((c >= 'a' && c <= 'z') || (c >= 'A' && c <= 'Z') ||
              (c >= '0' && c <= '9') || c == '_' || c == '-' || c == '.')) return false;
    }
    return len < 4 || strcasecmp(name + len - 4, ".gif") != 0;
}

static const char *image_arg(json_t *value, size_t limit) {
    if (!json_is_string(value)) return NULL;
    const char *text = json_string_value(value);
    size_t len = json_string_length(value);
    return len && len <= limit && !memchr(text, '\0', len) ? text : NULL;
}

TOOL_HANDLER(image_generate) {
    json_t *prompt_arg = json_object_get(args, "prompt");
    const char *prompt = image_arg(prompt_arg, 65536);
    if (!prompt) {
        *err = json_is_string(prompt_arg) && !json_string_length(prompt_arg) ?
               "Error [INVALID_PARAMS]: prompt is required" :
               "image_generate requires a nonempty prompt of at most 64 KiB";
        return NULL;
    }

    const char *input = NULL, *name = NULL;
    const char *ignored = NULL;
    const char *key;
    json_t *value;
    char *argv[25];
    size_t argc = 0;
    argv[argc++] = "/proc/self/exe";
    if (tool_config && *tool_config) {
        argv[argc++] = "--config";
        argv[argc++] = (char *)tool_config;
    }
    argv[argc++] = "image";
    argv[argc++] = "--no-display";
    argv[argc++] = "--no-clipboard";
    argv[argc++] = "--no-spinner";
    argv[argc++] = "--internal-tool-result";
    argv[argc++] = "--timeout";
    argv[argc++] = "170s";

    json_object_foreach(args, key, value) {
        const char *flag = NULL;
        if (strcmp(key, "prompt") == 0) continue;
        if (strcmp(key, "size") == 0) flag = "--size";
        else if (strcmp(key, "aspect_ratio") == 0) flag = "--aspect-ratio";
        else if (strcmp(key, "quality") == 0) flag = "--quality";
        else if (strcmp(key, "background") == 0) flag = "--background";
        if (flag) {
            const char *text = image_arg(value, 64);
            if (!text) goto invalid;
            argv[argc++] = (char *)flag;
            argv[argc++] = (char *)text;
        } else if (strcmp(key, "show_image") == 0) {
            if (!json_is_boolean(value)) goto invalid;
        } else if (strcmp(key, "output_path") == 0) {
            name = image_arg(value, 130);
            if (name && strncmp(name, "./", 2) == 0) name += 2;
            if (!name || !image_filename(name)) {
                *err = "image output must be a plain non-GIF filename in the working directory";
                return NULL;
            }
        } else if (strcmp(key, "input_image") == 0 || strcmp(key, "input_images") == 0) {
            if (strcmp(key, "input_images") == 0) {
                if (!json_is_array(value) || json_array_size(value) > 1) goto bad_input;
                if (json_array_size(value) == 0) continue;
                value = json_array_get(value, 0);
            }
            if (input) goto bad_input;
            input = image_arg(value, 4096);
            if (!input || strcmp(input, "-") == 0 || strcmp(input, "clipboard") == 0 ||
                strstr(input, "://") || strncasecmp(input, "http:", 5) == 0 ||
                strncasecmp(input, "https:", 6) == 0 || strncasecmp(input, "data:", 5) == 0) goto bad_input;
        } else goto invalid;
    }

    struct stat st;
    if (name && (lstat(name, &st) == 0 || errno != ENOENT)) {
        *err = "image output path is occupied or unavailable";
        return NULL;
    }
    char stage[] = ".term-llm-image-XXXXXX";
    if (!mkdtemp(stage)) {
        *err = "cannot stage image in the working directory";
        return NULL;
    }
    char source[sizeof(stage) + 10], output[sizeof(stage) + 12];
    char default_name[32];
    snprintf(source, sizeof(source), "%s/input", stage);
    snprintf(output, sizeof(output), "%s/output.png", stage);
    if (!name) {
        snprintf(default_name, sizeof(default_name), "image-%s.png", stage + sizeof(stage) - 7);
        name = default_name;
    }
    char *result = NULL, *out = NULL, *errors = NULL;
    char *destination = tool_path(name, true, true, err);
    json_t *report = NULL;
    if (!destination) goto done;
    if (input) {
        size_t len = 0;
        // Copy only vetted scoped bytes; the child must not reopen the
        // model-supplied path or handle stdin, URLs, or clipboard inputs.
        char *bytes = tool_load(input, 20 * 1024 * 1024, &len, &ignored);
        bool saved = bytes && len && tool_save(source, bytes, len, &ignored) == 0;
        free(bytes);
        if (!saved) {
            *err = "cannot stage the scoped local input image";
            goto done;
        }
        argv[argc++] = "--input";
        argv[argc++] = source;
    }
    argv[argc++] = "--output";
    argv[argc++] = output;
    argv[argc++] = "--";
    argv[argc++] = (char *)prompt;
    argv[argc] = NULL;

    int status = -1;
    if (tool_exec(argv, NULL, NULL, NULL, 180, 4096, &out, &errors, &status, &ignored) != 0 || status != 0) {
        *err = "delegated image generation failed";
        goto done;
    }
    if (lstat(output, &st) != 0 || !S_ISREG(st.st_mode) || st.st_size <= 0) {
        *err = "delegated image generation produced no file";
        goto done;
    }
    report = out ? json_loads(out, JSON_REJECT_DUPLICATES, NULL) : NULL;
    const char *mime = json_string_value(json_object_get(report, "mime"));
    const char *provider = json_string_value(json_object_get(report, "provider"));
    long width = tool_int(report, "width", 0), height = tool_int(report, "height", 0);
    char dimensions[64] = "";
    if (width > 0 && height > 0) snprintf(dimensions, sizeof(dimensions), "Dimensions: ~%ldx%ld\n", width, height);
    if (asprintf(&result,
            "Generated image saved to: %s\n"
            "For follow-up edits, use this path as input_image: %s\n"
            "Do not embed or repeat the image path in markdown unless the user explicitly asks for the file location.\n"
            "Prompt: %s\nFormat: %s\nSize: %lld bytes\n%sProvider: %s\n",
            destination, destination, prompt, mime ? mime : "image/png", (long long)st.st_size,
            dimensions, provider ? provider : "ChatGPT") < 0) {
        result = NULL;
        *err = "cannot allocate image result";
        goto done;
    }
    // The child writes only its private staging path. Publish without ever
    // replacing the final destination, even if it appeared during generation.
    if (renameat2(AT_FDCWD, output, AT_FDCWD, name, RENAME_NOREPLACE) != 0) {
        *err = "cannot publish generated image without overwriting a file";
        free(result);
        result = NULL;
    }
done:
    json_decref(report);
    free(destination);
    free(out);
    free(errors);
    if (input) unlink(source);
    unlink(output);
    rmdir(stage);
    return result;
invalid:
    *err = "invalid image_generate options";
    return NULL;
bad_input:
    *err = "image_generate accepts at most one scoped local input image";
    return NULL;
}
