#include "internal/live/voice.h"

json_t *lv_start(json_t *cfg, json_t *offer, int *code) {
    const char *session_id = js_text(offer, "session_id");
    char generated[40], live_id[40];
    if (!*session_id) {
        if (js_id("ses_", generated)) {
            *code = 500;
            return NULL;
        }
        session_id = generated;
    }

    if (!lv_acquire(session_id, live_id)) {
        *code = 503;
        return NULL;
    }
    char *answer = lv_post(cfg, js_text(offer, "sdp"));
    if (!answer) {
        lv_release(live_id);
        *code = 502;
        return NULL;
    }

    json_t *result = json_pack("{s:s,s:s,s:s,s:s}", "sdp", answer, "session_id", session_id,
                               "live_id", live_id, "transport", "webrtc");
    free(answer);
    if (!result) {
        lv_release(live_id);
        *code = 500;
        return NULL;
    }
    *code = 200;
    return result;
}
