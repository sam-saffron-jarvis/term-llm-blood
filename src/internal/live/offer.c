#include "internal/live/voice.h"
#include <string.h>

static const char *offer_text(json_t *body, const char *key, int optional) {
    json_t *value = json_object_get(body, key);
    if (!value && optional)
        return "";
    const char *text = json_string_value(value);
    if (!text || strlen(text) != json_string_length(value))
        return NULL;
    return text;
}

json_t *lv_offer(json_t *body) {
    if (!proxy_keys(body, "sdp session_id audio_transport"))
        return NULL;

    const char *sdp = offer_text(body, "sdp", 0);
    const char *session_id = offer_text(body, "session_id", 1);
    const char *transport = offer_text(body, "audio_transport", 1);
    if (!sdp || !session_id || (*session_id && !lv_valid(session_id)) || !transport ||
        (*transport && strcmp(transport, "webrtc")) || !lv_sdp(sdp))
        return NULL;

    return json_pack("{s:s,s:s}", "sdp", sdp, "session_id", session_id);
}
