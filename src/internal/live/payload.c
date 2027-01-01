#include "internal/live/voice.h"

json_t *lv_payload(json_t *cfg, const char *sdp) {
    if (!json_is_object(cfg) || !sdp || !*sdp)
        return NULL;

    const char *model = js_text(cfg, "model");
    const char *voice = js_text(cfg, "voice");
    const char *instructions = js_text(cfg, "instructions");
    if (!*model)
        model = "gpt-live-1";
    if (!*voice)
        voice = "marin";
    if (!*instructions)
        instructions = "You are a helpful voice assistant. Keep answers brief and conversational.";

    return json_pack("{s:{s:s,s:s++,s:{s:{s:s}}},s:{s:s,s:s}}", "session", "model", model,
                     "instructions", instructions, "\n\n",
                     "You can only respond in conversation. You cannot use tools, delegate work, "
                     "or perform external actions. Do not claim that you have done so.",
                     "audio", "output", "voice", voice, "transport", "type", "webrtc", "sdp", sdp);
}
