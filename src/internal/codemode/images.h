#pragma once

#include "internal/codemode/code.h"

#define CM_IMAGE_BYTES (16u * 1024u * 1024u)
#define CM_IMAGE_WIRE (4u * ((CM_IMAGE_BYTES + 2u) / 3u) + 1024u)
#define CM_IMAGE_FRAME (32u * 1024u)
#define CM_IMAGE_COUNT 16u
#define CM_PROVIDER_CALL_ID 256u

struct cm_images {
    json_t *artifacts;
    char *wire;
    size_t size, capacity, artifact_bytes, emitted_bytes;
    size_t offsets[CM_IMAGE_COUNT];
    json_t *emitted[CM_IMAGE_COUNT];
    unsigned count, read, omitted;
};

// Handle authority is scoped to this live worker. Only queued emissions are
// retained after it exits, and only the current observation publishes them.
void cm_images_close(struct cm_images *images);
void cm_images_clear(struct cm_images *images);
const char *cm_images_frame(struct cm_images *images, const char *wire, size_t length, size_t text_offset);
const char *cm_images_project(struct cm_images *images, json_t *reply, const char *native_call_id);
void cm_images_observe(struct cm_images *images, json_t *receipt, size_t offset, const char *call_id);
