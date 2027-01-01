#include "internal/live/voice.h"

static int lv_mime_field(curl_mime *mime, const char *name, const char *value) {
    curl_mimepart *part = curl_mime_addpart(mime);
    return part && curl_mime_name(part, name) == CURLE_OK &&
           curl_mime_data(part, value, CURL_ZERO_TERMINATED) == CURLE_OK;
}

int lv_mime(CURL *handle, curl_mime **out, json_t *cfg, const char *sdp) {
    if (!out)
        return 0;
    *out = NULL;
    if (!handle || !json_is_object(cfg) || !sdp)
        return 0;

    const char *model = js_text(cfg, "model"), *voice = js_text(cfg, "voice");
    if (!*model || !*voice)
        return 0;
    json_t *session =
        json_pack("{s:s,s:s,s:[s],s:{s:{s:{s:s}},s:{s:s}}}", "type", "realtime", "model", model,
                  "output_modalities", "audio", "audio", "input", "transcription", "model",
                  "gpt-4o-mini-transcribe", "output", "voice", voice);
    if (!session)
        return 0;

    json_t *instructions = json_object_get(cfg, "instructions");
    if (json_string_length(instructions) &&
        json_object_set(session, "instructions", instructions) != 0) {
        json_decref(session);
        return 0;
    }
    char *encoded = json_dumps(session, JSON_COMPACT);
    json_decref(session);
    if (!encoded)
        return 0;

    curl_mime *mime = curl_mime_init(handle);
    int ok = mime && lv_mime_field(mime, "sdp", sdp) && lv_mime_field(mime, "session", encoded);
    free(encoded);
    if (!ok) {
        curl_mime_free(mime);
        return 0;
    }
    *out = mime;
    return 1;
}
