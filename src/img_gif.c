#include <gif_lib.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

enum {
    IMG_GIF_MAX_BYTES = 25 * 1024 * 1024,
    IMG_GIF_MAX_EDGE = 8192,
    IMG_GIF_MAX_PIXELS = 16 * 1024 * 1024,
    IMG_GIF_MAX_ANIMATION_PIXELS = 64 * 1024 * 1024,
    IMG_GIF_MIN_FRAMES = 2,
    IMG_GIF_MAX_FRAMES = 16,
};

struct img_gif_reader {
    const uint8_t *next;
    size_t remaining;
};

static int img_gif_read(GifFileType *gif, GifByteType *dst, int count)
{
    struct img_gif_reader *reader = gif->UserData;
    if (count <= 0 || (size_t)count > reader->remaining)
        return 0;
    memcpy(dst, reader->next, (size_t)count);
    reader->next += count;
    reader->remaining -= (size_t)count;
    return count;
}

static int img_gif_decode_frame(GifFileType *gif)
{
    // Read the descriptor without retaining a copy of each frame's palette.
    if (DGifGetImageHeader(gif) != GIF_OK)
        return 0;
    const GifImageDesc *frame = &gif->Image;
    if (frame->Width <= 0 || frame->Height <= 0 ||
        frame->Left < 0 || frame->Top < 0 ||
        frame->Width > gif->SWidth - frame->Left ||
        frame->Height > gif->SHeight - frame->Top)
        return 0;
    const ColorMapObject *palette = frame->ColorMap ? frame->ColorMap : gif->SColorMap;
    if (!palette)
        return 0;

    // Decode even interlaced frames one scanline at a time: row order has no
    // bearing on validation, and skipping LZW data would miss corrupt frames.
    GifPixelType row[IMG_GIF_MAX_EDGE];
    for (int y = 0; y < frame->Height; ++y) {
        if (DGifGetLine(gif, row, frame->Width) != GIF_OK)
            return 0;
        for (int x = 0; x < frame->Width; ++x) {
            if (row[x] >= palette->ColorCount)
                return 0;
        }
    }
    return 1;
}

uint64_t term_img_gif(const uint8_t *data, size_t n, uint64_t requested)
{
    if (!data || n < 13 || n > IMG_GIF_MAX_BYTES ||
        (requested != 0 && (requested < IMG_GIF_MIN_FRAMES || requested > IMG_GIF_MAX_FRAMES)) ||
        (memcmp(data, "GIF87a", 6) != 0 && memcmp(data, "GIF89a", 6) != 0))
        return 0;

    struct img_gif_reader reader = {data, n};
    GifFileType *gif = DGifOpen(&reader, img_gif_read, NULL);
    if (!gif)
        return 0;

    uint64_t result = 0;
    const int width = gif->SWidth, height = gif->SHeight;
    const uint64_t pixels = (uint64_t)width * (uint64_t)height;
    if (width <= 0 || height <= 0 || width > IMG_GIF_MAX_EDGE ||
        height > IMG_GIF_MAX_EDGE || pixels > IMG_GIF_MAX_PIXELS)
        goto done;

    uint64_t frames = 0;
    GifRecordType record;
    while (DGifGetRecordType(gif, &record) == GIF_OK) {
        if (record == IMAGE_DESC_RECORD_TYPE) {
            ++frames;
            // Budget full canvases, not merely their changed rectangles.
            if (frames > IMG_GIF_MAX_FRAMES || (requested && frames > requested) ||
                frames * pixels > IMG_GIF_MAX_ANIMATION_PIXELS || !img_gif_decode_frame(gif))
                break;
        } else if (record == EXTENSION_RECORD_TYPE) {
            int code;
            GifByteType *block;
            if (DGifGetExtension(gif, &code, &block) != GIF_OK)
                goto done;
            while (block) {
                if (DGifGetExtensionNext(gif, &block) != GIF_OK)
                    goto done;
            }
        } else if (record == TERMINATE_RECORD_TYPE) {
            if (frames >= IMG_GIF_MIN_FRAMES && (!requested || frames == requested) &&
                reader.remaining == 0)
                result = ((uint64_t)width << 32) | (uint64_t)height;
            break;
        } else {
            break;
        }
    }

done:
    if (DGifCloseFile(gif, NULL) != GIF_OK)
        return 0;
    return result;
}
