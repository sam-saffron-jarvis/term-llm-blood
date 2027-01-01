#include <png.h>
#include <stddef.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>

static int img_pixels_complete(const uint8_t *data, size_t n) {
    static const uint8_t iend[] = {0, 0, 0, 0, 'I', 'E', 'N', 'D', 0xae, 0x42, 0x60, 0x82};
    if (!data || n < 8 || png_sig_cmp(data, 0, 8)) return 0;

    // The simplified decoder can succeed even when IEND is truncated.
    size_t offset = 8;
    while (n - offset >= 12) {
        const uint8_t *chunk = data + offset;
        const uint32_t length = ((uint32_t)chunk[0] << 24) | ((uint32_t)chunk[1] << 16) |
                                ((uint32_t)chunk[2] << 8) | chunk[3];
        if (!memcmp(chunk + 4, iend + 4, 4)) {
            return n - offset == sizeof iend && !memcmp(chunk, iend, sizeof iend);
        }
        if (length > n - offset - 12) return 0;
        offset += (size_t)length + 12;
    }
    return 0;
}

uint64_t term_img_pixels(const uint8_t *data, size_t n, uint64_t width,
                         uint64_t height, uint8_t *out, size_t cap) {
    const int render = width || height;
    if (render && (!width || !height || width > 768 || height > 640 ||
                   !out || cap < width * height * 3)) return 0;
    if (!img_pixels_complete(data, n)) return 0;

    png_image image = {0};
    image.version = PNG_IMAGE_VERSION;
    const png_color background = {32, 32, 32};
    uint8_t *pixels = NULL;
    uint64_t result = 0;
    if (!png_image_begin_read_from_memory(&image, data, n)) goto done;
    if (!image.width || !image.height || image.width > 8192 || image.height > 8192 ||
        (uint64_t)image.width * image.height > 16777216) goto done;

    image.format = PNG_FORMAT_RGB;
    pixels = malloc(PNG_IMAGE_SIZE(image));
    if (!pixels || !png_image_finish_read(&image, &background, pixels, 0, NULL) ||
        image.warning_or_error) goto done;

    if (render) {
        // The web shell can show only two samples per character cell. Box
        // filtering keeps line art legible instead of picking isolated pixels.
        for (size_t y = 0; y < height; ++y) {
            size_t top = y * image.height / height;
            size_t bottom = (y+1) * image.height / height;
            if (bottom == top) ++bottom;
            for (size_t x = 0; x < width; ++x) {
                size_t left = x * image.width / width;
                size_t right = (x+1) * image.width / width;
                if (right == left) ++right;
                size_t count = (bottom-top) * (right-left);
                uint64_t sum[3] = {0};
                for (size_t yy=top; yy<bottom; ++yy) {
                    const uint8_t *pixel = pixels + (yy*image.width + left)*3;
                    for (size_t xx=left; xx<right; ++xx, pixel+=3)
                        for (int c=0; c<3; ++c) sum[c] += pixel[c];
                }
                for (int c=0; c<3; ++c) *out++ = (sum[c]+count/2)/count;
            }
        }
    }
    result = ((uint64_t)image.width << 32) | image.height;

done:
    free(pixels);
    png_image_free(&image);
    return result;
}
