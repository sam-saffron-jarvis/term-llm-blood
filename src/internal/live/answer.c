#include "internal/live/voice.h"
#include <stdlib.h>
#include <string.h>

char *lv_answer(json_t *response) {
    /* Accept only the upstream envelope, not a mixture with a flat answer. */
    if (!json_is_object(response) || json_object_get(response, "error") ||
        json_object_get(response, "sdp") || json_object_get(response, "session_id"))
        return NULL;

    json_t *session = json_object_get(response, "session");
    json_t *transport = json_object_get(response, "transport");
    if (!json_is_object(session) || !json_is_object(transport))
        return NULL;

    json_t *id_value = json_object_get(session, "id");
    const char *id = json_string_value(id_value);
    size_t id_len = json_string_length(id_value);
    if (!id || strlen(id) != id_len || strspn(id, " \t\r\n\v\f") == id_len)
        return NULL;

    json_t *type_value = json_object_get(transport, "type");
    const char *type = json_string_value(type_value);
    if (!type || json_string_length(type_value) != sizeof("webrtc") - 1 ||
        memcmp(type, "webrtc", sizeof("webrtc") - 1) != 0)
        return NULL;

    json_t *sdp_value = json_object_get(transport, "sdp");
    const char *sdp = json_string_value(sdp_value);
    size_t len = json_string_length(sdp_value);
    if (!sdp || strlen(sdp) != len || !lv_sdp(sdp))
        return NULL;

    char *answer = malloc(len + 1);
    if (answer)
        memcpy(answer, sdp, len + 1);
    return answer;
}
